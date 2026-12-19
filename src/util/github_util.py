#!/usr/bin/env python3
# MIT License
#
# Copyright 2026 Broad Institute
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Parsing GitHub URLs of Nextflow pipelines, and looking up what `tw launch` needs from GitHub.

GitHubUrl.parse() only reads the URL.  GitHubPipeline.from_url() also calls the GitHub API, authenticated with
GITHUB_TOKEN when it's set."""
import os
import posixpath
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Dict, NamedTuple, Optional, Self
from urllib.parse import quote, urlparse

from util.errors import LaunchSnRnaError

# A full or abbreviated git commit hash
_COMMIT_RE = re.compile(r"[0-9a-f]{7,40}", re.IGNORECASE)
_FULL_COMMIT_LENGTH = 40
# A full commit hash as git writes it, and as GitHubPipeline holds it.
_FULL_COMMIT_RE = re.compile(r"[0-9a-f]{40}")

_SCHEMA_FILE = "nextflow_schema.json"


def _github_request(
        url: str,
        method: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
) -> urllib.request.Request:
    """A request to GitHub, authenticated with GITHUB_TOKEN when it's set, so private repositories can be read and
    the API allows more than 60 requests an hour."""
    headers = dict(headers or {})
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers, method=method)


def _github_http_error(e: urllib.error.HTTPError, what: str) -> LaunchSnRnaError:
    """A user-facing error for a GitHub response other than the ones the caller expects."""
    if e.code == 401:
        return LaunchSnRnaError(f"GitHub rejected GITHUB_TOKEN while trying to {what}: {e}")
    if e.code in (403, 429) and not os.environ.get("GITHUB_TOKEN"):
        return LaunchSnRnaError(f"could not {what}: {e}.  If this is GitHub's rate limit, set GITHUB_TOKEN.")
    return LaunchSnRnaError(f"could not {what}: {e}")


def is_commit_hash(value: str) -> bool:
    """Return True if value looks like a full or abbreviated commit hash."""
    return _COMMIT_RE.fullmatch(value) is not None


def _repo_url(owner: str, repo: str) -> str:
    return f"https://github.com/{owner}/{repo}"


class GitHubUrl(NamedTuple):
    """The parts of a GitHub URL, as written: the ref may be an abbreviated commit hash.  Create one with parse()."""
    owner: str
    repo: str
    # Branch, tag or commit in the URL, or None for the repository's default branch.
    ref: Optional[str]
    # Path in the repository of the .nf file to run, or None for main.nf at the root of the repository.
    main_script: Optional[str]
    # "heads" or "tags" if the URL wrote the ref as refs/heads/<branch> or refs/tags/<tag>, else None.
    ref_kind: Optional[str] = None

    @property
    def repo_url(self) -> str:
        return _repo_url(self.owner, self.repo)

    @classmethod
    def parse(cls, url: str) -> Self:
        """Parse a GitHub URL, without contacting GitHub, for example:
        - https://github.com/org/repo
        - https://github.com/org/repo/blob/<ref>/path/to/workflow/main.nf
        - https://github.com/org/repo/blob/<ref>/path/to/workflow.nf
        - https://github.com/org/repo/raw/<ref>/path/to/workflow.nf
        - https://raw.githubusercontent.com/org/repo/<ref>/path/to/workflow.nf
        - https://github.com/org/repo/tree/<ref>/path/to/workflow (runs path/to/workflow/main.nf)

        The ref may also be written refs/heads/<branch> or refs/tags/<tag>, as GitHub's Raw button does.
        Either way the ref is one segment, so a branch with a / in its name can't be given this way.
        Use the repository URL with --revision instead."""
        parsed = urlparse(url if "://" in url else "https://" + url)
        segments = [segment for segment in parsed.path.split("/") if segment]
        netloc = parsed.netloc.lower().removeprefix("www.")
        if netloc == "raw.githubusercontent.com":
            if len(segments) < 4:
                raise LaunchSnRnaError(
                    f"expected a raw GitHub URL such as "
                    f"https://raw.githubusercontent.com/<owner>/<repo>/<ref>/main.nf, found '{url}'")
            # Same parts as a github.com blob/ URL, without the blob/
            segments = segments[:2] + ["blob"] + segments[2:]
        elif netloc != "github.com" or len(segments) < 2:
            raise LaunchSnRnaError(f"expected a GitHub URL such as https://github.com/<owner>/<repo>, found '{url}'")
        owner, repo = segments[0], segments[1].removesuffix(".git")
        if len(segments) == 2:
            return cls(owner, repo, None, None)
        kind, rest = segments[2], segments[3:]
        ref_kind = None
        if len(rest) >= 3 and rest[0] == "refs" and rest[1] in ("heads", "tags"):
            ref_kind = rest[1]
            rest = rest[2:]
        if kind not in ("blob", "raw", "tree") or not rest:
            raise LaunchSnRnaError(
                f"expected a GitHub URL of a repository, or of a .nf file (blob/ or raw/) or directory (tree/) in it, "
                f"found '{url}'")
        ref, path = rest[0], rest[1:]
        if kind == "tree":
            path = path + ["main.nf"]
        elif not path or not path[-1].endswith(".nf"):
            raise LaunchSnRnaError(f"expected the GitHub URL to end in a .nf file, found '{url}'")
        main_script = "/".join(path)
        return cls(owner, repo, ref, None if main_script == "main.nf" else main_script, ref_kind)


def _branch_or_tag_exists(owner: str, repo: str, ref: str, verbose: int) -> bool:
    """Return True if the repository has a branch or tag named ref."""
    for ref_kind, description in (("heads", "branch"), ("tags", "tag")):
        ref_url = f"https://api.github.com/repos/{owner}/{repo}/git/ref/{ref_kind}/{quote(ref, safe='')}"
        request = _github_request(ref_url, method="HEAD")
        try:
            with urllib.request.urlopen(request, timeout=30):
                pass
        except urllib.error.HTTPError as e:
            if e.code == 404:
                # Also what a private repository returns without a GITHUB_TOKEN that can read it
                continue
            raise _github_http_error(e, f"check for {description} '{ref}' at {ref_url}") from e
        except urllib.error.URLError as e:
            raise LaunchSnRnaError(f"could not check for {description} '{ref}' at {ref_url}: {e.reason}") from e
        if verbose:
            print(f"Found {description} '{ref}' at {ref_url}")
        return True
    return False


def _is_commit(url: GitHubUrl, verbose: int) -> bool:
    """Return True if the ref in the URL is a commit, rather than a branch or tag."""
    ref = url.ref
    if ref is None:
        # No ref: the repository's default branch
        return False
    if url.ref_kind is not None:
        # Written as refs/heads/<branch> or refs/tags/<tag>
        return False
    if not is_commit_hash(ref):
        return False
    if len(ref) == _FULL_COMMIT_LENGTH:
        # Git takes a full hash as a commit, even if a branch or tag has the same name
        return True
    # Git prefers a branch or tag to an abbreviated hash of the same name
    return not _branch_or_tag_exists(url.owner, url.repo, ref, verbose)


def _full_commit(owner: str, repo: str, ref: str, verbose: int) -> str:
    """Return the commit as the full lowercase hash, which Nextflow needs: it can't check out an abbreviated one.
    An abbreviated hash is looked up with the GitHub API."""
    if not is_commit_hash(ref):
        raise ValueError(f"expected a commit hash of 7 to 40 hex digits, found '{ref}'")
    if len(ref) == _FULL_COMMIT_LENGTH:
        return ref.lower()
    repo_url = _repo_url(owner, repo)
    commit_url = f"https://api.github.com/repos/{owner}/{repo}/commits/{ref}"
    # This media type returns just the hash, as text
    request = _github_request(commit_url, headers={"Accept": "application/vnd.github.sha"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            full_commit = response.read().decode().strip()
    except urllib.error.HTTPError as e:
        if e.code == 422:
            raise LaunchSnRnaError(f"no commit '{ref}' found in {repo_url}") from e
        if e.code == 404:
            raise LaunchSnRnaError(
                f"repository {repo_url} not found: it must exist, and be public unless GITHUB_TOKEN "
                f"can read it") from e
        raise _github_http_error(e, f"look up commit '{ref}' at {commit_url}") from e
    except urllib.error.URLError as e:
        raise LaunchSnRnaError(f"could not look up commit '{ref}' at {commit_url}: {e.reason}") from e
    if not _FULL_COMMIT_RE.fullmatch(full_commit):
        raise LaunchSnRnaError(
            f"expected a commit hash for '{ref}' from {commit_url}, found '{full_commit[:100]}'")
    if verbose:
        print(f"Resolved commit {ref} to {full_commit}")
    return full_commit


@dataclass(frozen=True)
class GitHubPipeline:
    """A pipeline on GitHub, ready to launch with a full commit hash.  Create one with from_url()."""
    owner: str
    repo: str
    # Branch or tag, for `tw launch --revision`.
    revision: Optional[str]
    # Full lowercase commit hash, for `tw launch --commit-id`.
    commit_id: Optional[str]
    # Path in the repository of the .nf file to run, or None for main.nf at the root of the repository.
    main_script: Optional[str]

    def __post_init__(self) -> None:
        if self.revision and self.commit_id:
            raise ValueError(f"expected a revision or a commit, not both: {self.revision}, {self.commit_id}")
        if self.commit_id and not _FULL_COMMIT_RE.fullmatch(self.commit_id):
            raise ValueError(f"expected a full lowercase commit hash, found '{self.commit_id}'")

    @classmethod
    def from_url(cls, url: str, verbose: int) -> Self:
        """Parse a GitHub URL, see GitHubUrl.parse(), and look up the full hash of an abbreviated commit in it.
        A ref named like an abbreviated hash is a commit only if the repository has no branch or tag of that name."""
        parsed = GitHubUrl.parse(url)
        ref = parsed.ref or ""
        is_commit = _is_commit(parsed, verbose)
        return cls(
            owner=parsed.owner,
            repo=parsed.repo,
            revision=None if is_commit else parsed.ref,
            commit_id=_full_commit(parsed.owner, parsed.repo, ref, verbose) if is_commit else None,
            main_script=parsed.main_script,
        )

    def full_commit(self, commit: str, verbose: int) -> str:
        """Return a full or abbreviated commit in this repository as the full lowercase hash."""
        return _full_commit(self.owner, self.repo, commit, verbose)

    @property
    def repo_url(self) -> str:
        return _repo_url(self.owner, self.repo)

    @property
    def ref(self) -> Optional[str]:
        """The branch, tag or commit, or None for the repository's default branch."""
        return self.commit_id or self.revision

    @property
    def name(self) -> str:
        """Returns either:
        - The directory of a main.nf
        - The name of any other .nf file without the .nf
        - The repository name"""
        if not self.main_script:
            return self.repo
        directory, filename = posixpath.split(self.main_script)
        if filename == "main.nf":
            name = posixpath.basename(directory)
        else:
            name = filename.removesuffix(".nf")
        return name or self.repo

    @property
    def schema_path(self) -> Optional[str]:
        """Path in the repository of the nextflow_schema.json next to a custom main script, if any."""
        if not self.main_script:
            return None
        return posixpath.join(posixpath.dirname(self.main_script), _SCHEMA_FILE)

    def find_schema_name(self, verbose: int) -> Optional[str]:
        """Return the path of the nextflow_schema.json next to a custom main script, if it exists on GitHub.

        Checked with the GitHub API rather than raw.githubusercontent.com, which answers a rejected GITHUB_TOKEN with
        404, the same as a missing file."""
        schema_path = self.schema_path
        ref = self.ref
        if not schema_path or not ref:
            return None
        schema_url = (f"https://api.github.com/repos/{self.owner}/{self.repo}/contents/"
                      f"{quote(schema_path)}?ref={quote(ref, safe='')}")
        request = _github_request(schema_url, method="HEAD")
        try:
            with urllib.request.urlopen(request, timeout=30):
                pass
        except urllib.error.HTTPError as e:
            if e.code == 404:
                # Also what a private repository returns without a GITHUB_TOKEN that can read it
                if verbose:
                    print(f"No {_SCHEMA_FILE} at {schema_url}")
                return None
            raise _github_http_error(e, f"check for {schema_url}") from e
        except urllib.error.URLError as e:
            raise LaunchSnRnaError(f"could not check for {schema_url}: {e.reason}") from e
        if verbose:
            print(f"Found {schema_url}")
        return schema_path
