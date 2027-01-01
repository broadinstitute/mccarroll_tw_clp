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
GITHUB_TOKEN when it's set or in the Nextflow secrets store."""
import json
import posixpath
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import NamedTuple, Optional, Self, Set
from urllib.parse import quote, urlparse

from util import secrets_util
from util.errors import ClpUserError

# A full or abbreviated git commit hash
_COMMIT_RE = re.compile(r"[0-9a-f]{7,40}", re.IGNORECASE)
_FULL_COMMIT_LENGTH = 40
# A full commit hash as git writes it, and as GitHubPipeline holds it.
_FULL_COMMIT_RE = re.compile(r"[0-9a-f]{40}")

_SCHEMA_FILE = "nextflow_schema.json"


def _github_fetch(
        url: str,
        what: str,
        method: Optional[str] = None,
        accept: Optional[str] = None,
) -> Optional[str]:
    """Send a request to GitHub and return the response as text, or None if GitHub answers 404.

    GitHub answers 404 for a missing file, ref or repository, and also for a private repository without a
    GITHUB_TOKEN that can read it.  The request is authenticated with GITHUB_TOKEN when it's set or in the Nextflow
    secrets store, so private repositories can be read and the API allows more than 60 requests an hour.

    Any other HTTPError, and any URLError such as a timeout, is raised with a note of what the request was doing.
    The caller decides whether a status is the user's mistake, e.g. 422 for a commit that doesn't exist.

    :param url: the GitHub API URL, e.g. https://api.github.com/repos/org/repo/contents/main.nf?ref=dev
    :param what: what the request does, for the note on an error, e.g. "read main.nf" gives
        "While trying to read main.nf at https://api.github.com/...".
    :param method: the HTTP method, e.g. "HEAD" to check that something exists without downloading it.
        Default: GET.
    :param accept: the media type to ask for, e.g. "application/vnd.github.raw+json" for a file's contents rather
        than JSON with the contents in base64."""
    headers = {"Accept": accept} if accept else {}
    token = secrets_util.get_secret("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        if e.code == 401:
            e.add_note("GitHub rejected GITHUB_TOKEN.")
        elif e.code in (403, 429) and not token:
            e.add_note("If this is GitHub's rate limit, set GITHUB_TOKEN, or run: "
                       "nextflow secrets set GITHUB_TOKEN <token>")
        e.add_note(f"While trying to {what} at {url}")
        raise
    except urllib.error.URLError as e:
        e.add_note(f"While trying to {what} at {url}")
        raise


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
                raise ClpUserError(
                    f"expected a raw GitHub URL such as "
                    f"https://raw.githubusercontent.com/<owner>/<repo>/<ref>/main.nf, found '{url}'")
            # Same parts as a github.com blob/ URL, without the blob/
            segments = segments[:2] + ["blob"] + segments[2:]
        elif netloc != "github.com" or len(segments) < 2:
            raise ClpUserError(f"expected a GitHub URL such as https://github.com/<owner>/<repo>, found '{url}'")
        owner, repo = segments[0], segments[1].removesuffix(".git")
        if len(segments) == 2:
            return cls(owner, repo, None, None)
        kind, rest = segments[2], segments[3:]
        ref_kind = None
        if len(rest) >= 3 and rest[0] == "refs" and rest[1] in ("heads", "tags"):
            ref_kind = rest[1]
            rest = rest[2:]
        if kind not in ("blob", "raw", "tree") or not rest:
            raise ClpUserError(
                f"expected a GitHub URL of a repository, or of a .nf file (blob/ or raw/) or directory (tree/) in it, "
                f"found '{url}'")
        ref, path = rest[0], rest[1:]
        if kind == "tree":
            path = path + ["main.nf"]
        elif not path or not path[-1].endswith(".nf"):
            raise ClpUserError(f"expected the GitHub URL to end in a .nf file, found '{url}'")
        main_script = "/".join(path)
        return cls(owner, repo, ref, None if main_script == "main.nf" else main_script, ref_kind)


def _branch_or_tag_exists(owner: str, repo: str, ref: str, verbose: int) -> bool:
    """Return True if the repository has a branch or tag named ref."""
    for ref_kind, description in (("heads", "branch"), ("tags", "tag")):
        ref_url = f"https://api.github.com/repos/{owner}/{repo}/git/ref/{ref_kind}/{quote(ref, safe='')}"
        if _github_fetch(ref_url, f"check for {description} '{ref}'", method="HEAD") is None:
            continue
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
    try:
        full_commit = _github_fetch(
            commit_url,
            f"look up commit '{ref}'",
            # This media type returns just the hash, as text
            accept="application/vnd.github.sha",
        )
    except urllib.error.HTTPError as e:
        if e.code == 422:
            raise ClpUserError(f"no commit '{ref}' found in {repo_url}") from e
        raise
    if full_commit is None:
        raise ClpUserError(
            f"repository {repo_url} not found: it must exist, and be public unless GITHUB_TOKEN can read it")
    full_commit = full_commit.strip()
    if not _FULL_COMMIT_RE.fullmatch(full_commit):
        raise ValueError(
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
    def schema_path(self) -> str:
        """Path in the repository of the nextflow_schema.json."""
        return posixpath.join(posixpath.dirname(self.main_script or ""), _SCHEMA_FILE)

    @property
    def schema_name(self) -> Optional[str]:
        """The `tw launch --schema-name` of the nextflow_schema.json next to a custom main script, or None for main.nf
        at the root of the repository, because Seqera defaults to the nextflow_schema.json at the root."""
        return self.schema_path if self.main_script else None

    def _contents_url(self, path: str, ref: Optional[str]) -> str:
        """GitHub API URL of a file in the repository, at the ref or else the default branch.

        Read with the GitHub API rather than raw.githubusercontent.com, which answers a rejected GITHUB_TOKEN with
        404, the same as a missing file."""
        url = f"https://api.github.com/repos/{self.owner}/{self.repo}/contents/{quote(path)}"
        return f"{url}?ref={quote(ref, safe='')}" if ref else url

    def read_file(self, path: str, ref: Optional[str], verbose: int) -> Optional[str]:
        """Return the text of a file in the repository at the ref or else the default branch, or None if GitHub has
        no such file."""
        url = self._contents_url(path, ref)
        # This media type returns the file itself, rather than JSON with the file in base64
        text = _github_fetch(url, f"read {path}", accept="application/vnd.github.raw+json")
        if verbose:
            print(f"No {path} at {url}" if text is None else f"Read {url}")
        return text

    def schema_params(self, ref: Optional[str], verbose: int) -> Optional[Set[str]]:
        """Return the names of the params in the pipeline's nextflow_schema.json at the ref or else the default branch,
        or None if there is no nextflow_schema.json.

        :param ref: the branch, tag or commit that will be launched, which may be from --revision or --commit-id
            rather than from the URL."""
        schema_path = self.schema_path
        text = self.read_file(schema_path, ref, verbose)
        if text is None:
            return None
        schema = json.loads(text)
        # nf-schema 2 groups params under $defs, and nf-core's older draft-07 schemas under definitions.
        # Either may also list some at the top level.
        groups = [schema] + list(schema.get("$defs", schema.get("definitions", {})).values())
        names = {name for group in groups for name in group.get("properties", {})}
        if verbose:
            if not names:
                print(f"No params in {schema_path}")
            else:
                print(f"Params in {schema_path}:\n  - {'\n  - '.join(sorted(names))}")
        return names
