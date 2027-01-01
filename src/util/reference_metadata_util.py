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
from typing import Dict

from util import path_util
from util.errors import ClpUserError
from util.path_util import StorageBackend

REFERENCE_PARENTS = {
    StorageBackend.GCS:
        [
            'gs://mccarroll_scrnaseq_standard/metadata/reference',
        ],
    StorageBackend.LOCAL:
        [
            '/broad/mccarroll/software/metadata/individual_reference',
        ]
}

_reference_maps_by_backend: Dict[StorageBackend, Dict[str, str]] = {}


def _build_reference_map(storage_backend: StorageBackend) -> Dict[str, str]:
    """Scan REFERENCE_PARENTS for files of the form <referenceParent>/<referenceName>/*.fasta.gz,
    and build a map from referenceName to its path."""
    reference_map: Dict[str, str] = {}
    for parent in REFERENCE_PARENTS[storage_backend]:
        parent_prefix = parent.rstrip('/') + '/'
        for path in path_util.glob(parent_prefix, '*/*.fasta.gz'):
            relative = path[len(parent_prefix):]
            parts = relative.split('/')
            reference_map.setdefault(parts[0], path)
    return reference_map


def _get_reference_map(storage_backend: StorageBackend) -> Dict[str, str]:
    if storage_backend not in _reference_maps_by_backend:
        _reference_maps_by_backend[storage_backend] = _build_reference_map(storage_backend)
    return _reference_maps_by_backend[storage_backend]


def validateReference(reference: str, storage_backend: StorageBackend) -> None:
    """
    Resolve a reference name to a path, and validate that the path exists.

    :param reference: The reference name or path.
    :param storage_backend: The storage backend to use for resolving reference names.
    :return: The resolved path.
    :raises ClpUserError: If the reference name is not recognized or the path does not exist.
    """
    if '/' in reference:
        path = reference
    else:
        reference_map = _get_reference_map(storage_backend)
        if reference not in reference_map:
            raise ClpUserError(f"Reference name '{reference}' not recognized.")
        path = reference_map[reference]
    if path_util.storage_backend(path) != storage_backend:
        raise ClpUserError(
            f"Reference '{path}' is not on the same storage backend as the manifest paths ({storage_backend})"
        )
    if not path_util.is_file(path):
        raise ClpUserError(
            f"Reference '{path}' does not exist as a file.")


def getReferenceName(reference: str) -> str:
    """
    Get the reference name from a reference name or path.

    :param reference: The reference name or path.
    :return: The reference name.
    :raises ValueError: If the reference name is not recognized or the path does not exist.
    """
    if '/' in reference:
        # Extract the reference name from the path: the file name minus .fasta.gz
        name = reference.rstrip('/').split('/')[-1]
        return name.removesuffix('.fasta.gz')
    else:
        return reference


def get_reference_parents(storage_backend: StorageBackend) -> list[str]:
    """Return the list of reference parent directories for the given storage backend."""
    return REFERENCE_PARENTS[storage_backend]
