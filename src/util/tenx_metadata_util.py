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
from enum import StrEnum
from typing import Any, Optional, Self

from util import path_util
from util.errors import ClpUserError
from util.path_util import StorageBackend

TENX_METADATA_DEFAULTS = {
    StorageBackend.GCS: "gs://mccarroll_scrnaseq_standard/metadata/10X/10X_version_metadata.yaml",
    StorageBackend.LOCAL: "/broad/mccarroll/software/metadata/10X/10X_version_metadata.yaml",
}


class TenxMetadataKeys(StrEnum):
    """Keys used in the 10X metadata YAML file."""
    VERSIONS = 'versions'
    VERSION_10X = 'version10X'


class TenxMetadata:
    def __init__(self, versions: dict[str, Any], path: str) -> None:
        self.versions: dict[str, Any] = versions
        self.path: str = path

    @classmethod
    def from_yaml(cls, path: Optional[str], storage_backend: StorageBackend) -> Self:
        """Load 10X metadata from a YAML file."""
        if path is None:
            path = TENX_METADATA_DEFAULTS[storage_backend]
        if path_util.storage_backend(path) != storage_backend:
            raise ClpUserError(
                f"10X metadata path '{path}' is not on the same storage backend as the manifest paths ({storage_backend})")
        tenx_metadata = path_util.load_yaml(path)
        versions_list = tenx_metadata[TenxMetadataKeys.VERSIONS]
        by_version = {dct_version[TenxMetadataKeys.VERSION_10X]: dct_version for dct_version in versions_list}
        return cls(by_version, path)

    def get_tenx_metadata(self, tenx_version: str) -> dict[str, Any]:
        """Find 10X version in tenx_metadata dictionary, and return that chemistry information."""
        if tenx_version not in self.versions:
            raise ClpUserError(
                f"10X chemistry version(s) not found in 10X metadata '{self.path}': {tenx_version}")
        return self.versions[tenx_version]
