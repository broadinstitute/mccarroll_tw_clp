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
"""Shared command-line options and command construction for any `tw` command."""
import argparse
import json
import os
import subprocess
from typing import Any, Callable, Dict, Iterator, List

from util import secrets_util
from util.argparse_util import HiddenArguments

TOWER_ACCESS_TOKEN_ENV = "TOWER_ACCESS_TOKEN"

_PAGE_SIZE = 100


def add_verbose_argument(parser: argparse.ArgumentParser) -> None:
    """Add --verbose, read by tw_command() and run_tw_json()."""
    parser.add_argument(
        "--verbose",
        "-v",
        action="count",
        default=0,
        help="Print more details.  Repeat for even more, e.g. -vv.",
    )


def add_dry_run_argument(parser: argparse.ArgumentParser, help: str) -> None:
    """Add --dry-run.  A dry run never launches, changes or writes anything except temp files."""
    parser.add_argument("--dry-run", action="store_true", default=False, help=help)


def add_tw_executable_argument(hidden: HiddenArguments, container) -> None:
    """Add --tw, hidden from --help, read by tw_command() and run_tw_json().  container is a parser or argument
    group."""
    hidden.add_argument(
        container,
        "--tw",
        default="tw",
        help="Path to the TW executable. Use this if (annoyingly) PyCharm uv doesn't respect PATH changes.  "
             "Default: %(default)s",
    )


def tw_env() -> Dict[str, str]:
    """Return the environment to run `tw` in: this process's, with TOWER_ACCESS_TOKEN from the environment or else
    from the Nextflow secrets store.  `tw` needs it, even for a dry run that only reads."""
    return {**os.environ, TOWER_ACCESS_TOKEN_ENV: secrets_util.require_secret(TOWER_ACCESS_TOKEN_ENV)}


def tw_command(args: argparse.Namespace) -> List[str]:
    """Return the start of a `tw` command line, asking `tw` to log its HTTP requests at -vv and above."""
    command = [args.tw]
    if args.verbose >= 2:
        command.append("--verbose")
    return command


def run_tw(args: argparse.Namespace, tw_args: List[str]) -> None:
    """Run `tw <tw_args>`, discarding its output.  Raises CalledProcessError if `tw` fails."""
    _run(args, tw_command(args) + tw_args, stdout=subprocess.DEVNULL)


def run_tw_json(args: argparse.Namespace, tw_args: List[str]) -> Any:
    """Run `tw --output=json <tw_args>` and return its parsed output.  Raises CalledProcessError if `tw` fails."""
    result = _run(args, tw_command(args) + ["--output=json"] + tw_args, stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def read_pages(args: argparse.Namespace, tw_args: List[str], items: Callable[[Any], List[Any]]) -> Iterator[Any]:
    """Run a `tw` command that takes --max and --offset for every page, and yield the items of each page.  items
    returns the items in the parsed output of one page."""
    offset = 0
    while True:
        page = items(run_tw_json(args, tw_args + [f"--max={_PAGE_SIZE}", f"--offset={offset}"]))
        yield from page
        if len(page) < _PAGE_SIZE:
            return
        offset += _PAGE_SIZE


def _run(args: argparse.Namespace, command: List[str], stdout: int) -> subprocess.CompletedProcess:
    """Run a command, printing it first at -v and above.  Raises CalledProcessError if it fails."""
    if args.verbose:
        print(" ".join(command))
    return subprocess.run(command, check=True, stdout=stdout, text=True, env=tw_env())
