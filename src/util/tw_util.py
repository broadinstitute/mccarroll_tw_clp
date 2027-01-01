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
import sys
from typing import Any, List

from util.argparse_util import HiddenArguments
from util.errors import LaunchSnRnaError

TOWER_ACCESS_TOKEN_ENV = "TOWER_ACCESS_TOKEN"
_warned_missing_tower_access_token = False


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
    """Add --dry-run.  Pass its value to tw_command(), so a missing access token is only a warning."""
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


def check_tower_access_token(dry_run: bool) -> None:
    """Require TOWER_ACCESS_TOKEN.  Only warn for a dry run that will not run the command."""
    global _warned_missing_tower_access_token
    if os.environ.get(TOWER_ACCESS_TOKEN_ENV):
        return
    if not dry_run:
        raise LaunchSnRnaError(
            f"{TOWER_ACCESS_TOKEN_ENV} is not set.",
        )
    if not _warned_missing_tower_access_token:
        _warned_missing_tower_access_token = True
        print(f"Warning: {TOWER_ACCESS_TOKEN_ENV} is not set.  `tw` will fail without it.", file=sys.stderr)


def tw_command(args: argparse.Namespace, dry_run: bool = False) -> List[str]:
    """Return the start of a `tw` command line, asking `tw` to log its HTTP requests at -vv and above.

    Pass dry_run=True only if the command will not be run, so a missing access token is a warning."""
    check_tower_access_token(dry_run)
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


def _run(args: argparse.Namespace, command: List[str], stdout: int) -> subprocess.CompletedProcess:
    """Run a command, printing it first at -v and above.  Raises CalledProcessError if it fails."""
    if args.verbose:
        print(" ".join(command))
    return subprocess.run(command, check=True, stdout=stdout, text=True)
