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
"""Tools for managing relative and absolute paths."""
from typing import Optional

from util import path_util


class RelativePathUtil:

    @staticmethod
    def maybe_relativize(f: str,
                         possible_ancestor_directory: str,
                         relative_to_directory: str,
                         strict: bool = True
                         ) -> str:
        """If f is under possible_ancestor_directory, return f relative to relative_to_directory;
        otherwise return f as absolute."""
        if strict:
            if not path_util.is_dir(relative_to_directory):
                raise NotADirectoryError(f"relativeTo path {relative_to_directory} is not a directory.")
            if not path_util.is_dir(possible_ancestor_directory):
                raise NotADirectoryError(f"possibleAncestor path {possible_ancestor_directory} is not a directory.")
        f_path = path_util.resolve(f)
        ancestor_path = path_util.resolve(possible_ancestor_directory)
        if path_util.is_parent_child(ancestor_path, f_path) or f_path == ancestor_path:
            return path_util.relpath(f_path, path_util.resolve(relative_to_directory))
        return f_path

    @staticmethod
    def maybe_absolutize(f: str, relative_to_directory: Optional[str], strict: bool = True) -> str:
        """Convert a possibly-relative File to an absolute File, resolved against relative_to_directory."""
        if relative_to_directory is None:
            relative_to_directory = "."
        if strict and not path_util.is_dir(relative_to_directory):
            raise NotADirectoryError(f"relativeTo path {relative_to_directory} is not a directory.")
        if path_util.is_absolute(f):
            return path_util.normpath(f)
        return path_util.normpath(path_util.join(relative_to_directory, f))

    @staticmethod
    def normalize_file(f: str) -> str:
        """Eliminate /../ where possible."""
        return path_util.normpath(f)
