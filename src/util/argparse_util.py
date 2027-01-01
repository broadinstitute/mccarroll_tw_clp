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
import argparse
import re
import sys
from datetime import datetime
from typing import List, Optional, Tuple

from util import path_util
from util.errors import ClpUserError


class HiddenArguments:
    """Options hidden from --help, and a --help-full option that shows them.

    An option is hidden by passing help=argparse.SUPPRESS
    (https://docs.python.org/3/library/argparse.html#help); its real help is kept here."""

    def __init__(self) -> None:
        self._hidden: List[Tuple[argparse.Action, str]] = []

    def add_argument(self, container, *flags: str, help: str, **kwargs) -> argparse.Action:
        """Like container.add_argument(), but hidden from --help.  container is a parser or argument group."""
        action = container.add_argument(*flags, help=argparse.SUPPRESS, **kwargs)
        self._hidden.append((action, help))
        return action

    def add_help_full_argument(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--help-full", action=_ShowFullHelpAction, hidden=self._hidden,
                            help="show this help message, including hidden options, and exit")


class _ShowFullHelpAction(argparse.Action):
    """Like the built-in --help, but first restores the help of options hidden with help=argparse.SUPPRESS."""

    def __init__(self, option_strings: List[str], hidden: List[Tuple[argparse.Action, str]],
                 dest: str = argparse.SUPPRESS, default: str = argparse.SUPPRESS, help: Optional[str] = None) -> None:
        super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0, help=help)
        self.hidden = hidden

    def __call__(self, parser, namespace, values, option_string=None) -> None:
        for action, help_text in self.hidden:
            action.help = help_text
        parser.print_help()
        parser.exit()


def email_type(value: str) -> str:
    if not EMAIL_RE.match(value):
        raise argparse.ArgumentTypeError(f"not a valid email address: '{value}'")
    return value


def optional_email_type(value: str) -> Optional[str]:
    """An email address, or '' or 'null' for none."""
    if value in ("", "null"):
        return None
    return email_type(value)


def path_type(value: str) -> str:
    """A local or gs:// path.  A relative local path is made absolute."""
    try:
        return path_util.absolute(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"unsupported path '{value}'") from None


def file_type(value: str) -> str:
    """An existing file."""
    path = path_type(value)
    if not path_util.is_file(path):
        raise argparse.ArgumentTypeError(f"file not found: '{value}'")
    return path


def datetime_type(value: str) -> datetime:
    """A ISO 8601 date or date and time."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date or date and time in ISO 8601 format: '{value}'")
    return parsed.astimezone()


def add_allow_overwrite_argument(parser: argparse.ArgumentParser) -> None:
    """Add --allow-overwrite, read by check_preexisting_directory()."""
    parser.add_argument("--allow-overwrite", "-f", action="store_true", default=False,
                        help="Allow overwriting existing output directories. Default: %(default)s")


def check_preexisting_directory(allow_overwrite: bool, dir_to_check: str) -> None:
    """If the output directory already exists, raise an error, or with --allow-overwrite print a warning."""
    if path_util.exists(dir_to_check):
        if not allow_overwrite:
            raise ClpUserError(
                f"Output directory '{dir_to_check}' already exists. Use --allow-overwrite to overwrite.")
        else:
            print(f"Warning: Output directory '{dir_to_check}' already exists and will be overwritten.",
                  file=sys.stderr)


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
