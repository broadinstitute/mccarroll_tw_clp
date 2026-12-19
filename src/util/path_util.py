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
"""Helpers for files that may live on the local filesystem or in a gs:// bucket.

Paths are passed in and returned as strings.  Error messages always quote the caller's original path
string, so a gs:// path is reported with its gs:// prefix.
"""
import csv
import io
import json
import os
from enum import StrEnum
from typing import Any, Dict, Iterable, List, Mapping, Optional

# Quiet gRPC fork() messages:
# - https://github.com/grpc/grpc/issues/37642#issuecomment-2401167865
os.environ.setdefault("GRPC_VERBOSITY", "NONE")

import yaml
from upath import UPath

from util.errors import LaunchSnRnaError


class StorageBackend(StrEnum):
    LOCAL = "local"
    GCS = "gcs"

    @property
    def label(self) -> str:
        return {
            StorageBackend.LOCAL: "local/cluster file path (e.g. /broad/...)",
            StorageBackend.GCS: "Google Cloud Storage URI (gs://...)",
        }[self]


def storage_backend(path: str) -> StorageBackend:
    """Return the storage backend of a path, e.g. StorageBackend.GCS for a gs:// path."""
    match UPath(path).protocol:
        case "" | "file" | "local":
            return StorageBackend.LOCAL
        case "gs" | "gcs":
            return StorageBackend.GCS
        case _:
            raise ValueError(f"Unsupported path '{path}'")


def storage_backends(paths: Iterable[str]) -> List[StorageBackend]:
    """Return a sorted list of unique storage backends for the given paths."""
    return sorted(set(storage_backend(path) for path in paths))


def describe_backend_defaults(defaults: Mapping[StorageBackend, str]) -> str:
    """Describe, for --help, a default path that depends on the storage backend of the inputs."""
    return (f"Default: {defaults[StorageBackend.GCS]} for gs:// inputs, "
            f"or {defaults[StorageBackend.LOCAL]} for local inputs.")


def absolute(path: str) -> str:
    """Return a relative local path as an absolute path.  Other paths are returned unchanged."""
    if storage_backend(path) == StorageBackend.LOCAL:
        return str(UPath(path).absolute())
    return path


def is_file(path: str) -> bool:
    """Return True if path exists as a file."""
    return UPath(path).is_file()


def is_dir(path: str) -> bool:
    """Return True if path exists as a directory (for gs://, a prefix with at least one object under it)."""
    return UPath(path).is_dir()


def exists(path: str) -> bool:
    """Return True if path exists as a file or as a directory."""
    return UPath(path).exists()


def require_file(path: str) -> None:
    """Raise an exception if path does not exist as a file."""
    if not is_file(path):
        raise Exception(f"file not found: '{path}'")


def require_dir(path: str) -> None:
    """Raise an exception if path does not exist as a directory."""
    if not is_dir(path):
        raise Exception(f"directory not found: '{path}'")


def read_text(path: str) -> str:
    """Read the full contents of a file as text."""
    try:
        return UPath(path).read_text()
    except FileNotFoundError:
        # The underlying exception's message omits the gs:// prefix, so report the caller's path instead.
        raise Exception(f"file not found: '{path}'") from None


def load_yaml(path: str) -> Dict[str, Any]:
    """Read a YAML file and parse it into a dict."""
    try:
        loaded = yaml.safe_load(read_text(path))
    except yaml.YAMLError as e:
        raise LaunchSnRnaError(f"could not parse yaml at '{path}': {e}") from None
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise LaunchSnRnaError(
            f"expected a yaml mapping at '{path}', found {type(loaded).__name__}")
    return loaded


def load_json(path: str) -> Dict[str, Any]:
    """Read a JSON file and parse it into a dict."""
    try:
        loaded = json.loads(read_text(path))
    except json.JSONDecodeError as e:
        raise LaunchSnRnaError(f"could not parse json at '{path}': {e}") from None
    if not isinstance(loaded, dict):
        raise LaunchSnRnaError(
            f"expected a json object at '{path}', found {type(loaded).__name__}")
    return loaded


def load_csv_rows(path: str, required_columns: Optional[Iterable[str]] = None) -> List[Dict[str, str]]:
    """Load a local or gs:// csv file into a list of dicts, one per row, keyed by column header.

    :param path: CSV file path, which may be local or gs://.
    :param required_columns: if given, raise an exception if any of these columns is missing from the header.
    """
    reader = csv.DictReader(io.StringIO(read_text(path), newline=""))
    if required_columns is not None:
        missing = [column for column in required_columns if column not in (reader.fieldnames or [])]
        if missing:
            raise Exception(f"csv file '{path}' is missing required column(s): {', '.join(missing)}")
    return list(reader)


def parent_dir(path: str) -> str:
    """Return the parent directory of path.  The parent of gs://bucket/x is gs://bucket."""
    parent = str(UPath(path).parent)
    if parent != "/":
        parent = parent.rstrip("/")
    return parent


def basename(path: str) -> str:
    """Return the basename of path, e.g. /a/b/c.txt -> c.txt, gs://bucket/dir/file -> file."""
    return str(UPath(path).name)


def join(base_path: str, *parts: str) -> str:
    """Join relative path segments onto a base path.  A leading '/' on a segment is ignored rather than
    treated as an absolute path."""
    return str(UPath(base_path).joinpath(*(part.lstrip("/") for part in parts)))


def copy_file(src_path: str, dest_path: str) -> None:
    """Copy a src_path to dest_path, which may be local or gs://."""
    src = UPath(src_path)
    dest = UPath(dest_path)
    # mkdir(parents=True) on non-local paths might try to create a missing bucket.
    if storage_backend(dest_path) == StorageBackend.LOCAL:
        dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(src.read_bytes())


def glob(dir_path: str, pattern: str) -> List[str]:
    """List the paths of all files matching a pattern in a directory."""
    directory = UPath(dir_path.rstrip("/") + "/")
    return [str(found) for found in directory.glob(pattern)]


def is_parent_child(parent: str, child: str) -> bool:
    """Return True if child is a subdirectory or file under parent, e.g. /a/b/c is a child of /a/b.
    gs://bucket/dir/file is a child of gs://bucket/dir and gs://bucket/ but not of gs://bucket2/dir
    """
    if storage_backend(parent) != storage_backend(child):
        return False
    parent_path = parent.rstrip("/") + "/"
    child_path = child.rstrip("/") + "/"
    return child_path.startswith(parent_path)


def resolve(path: str) -> str:
    """Resolve a path to its canonical form, e.g. /a/b/../c -> /a/c."""
    return str(UPath(path).resolve())


def is_absolute(path: str) -> bool:
    """Return True if path is absolute, e.g. /a/b or gs://bucket/dir/file."""
    return UPath(path).is_absolute()


def relpath(path: str, start: str) -> str:
    """Return a relative path from start to path, e.g. relpath('/a/b/c', '/a') -> 'b/c'."""
    path_storage_backend = storage_backend(path)
    start_storage_backend = storage_backend(start)
    if path_storage_backend != start_storage_backend:
        raise ValueError(
            f"Cannot compute relative path from '{start}' ({start_storage_backend}) to '{path}' ({path_storage_backend})")
    if path_storage_backend == StorageBackend.LOCAL:
        return os.path.relpath(path, start=start)
    return str(UPath(path).relative_to(start))


def normpath(path: str) -> str:
    """Collapse redundant separators and up-level references so that A//B, A/B/, A/./B and A/foo/../B all become A/B.
    Only applicable to local paths."""
    if storage_backend(path) != StorageBackend.LOCAL:
        return path
    return os.path.normpath(path)
