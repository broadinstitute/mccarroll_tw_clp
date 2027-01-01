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
from typing import Any, List, Optional, Self

from util import path_util
from util.errors import ClpUserError
from util.path_util import StorageBackend

PROJECT_METADATA_DEFAULTS = {
    StorageBackend.GCS: "gs://mccarroll_scrnaseq_standard/metadata/project/project_metadata.yaml",
    StorageBackend.LOCAL: "/broad/mccarroll/software/metadata/projects/project_metadata.yaml",
}


def add_project_argument(parser: argparse.ArgumentParser, default_help: Optional[str] = None) -> None:
    """Add --project, the name passed to the lookups on ProjectMetadata.
    With no default_help, --project is required."""
    arg_help = "Project name, used to look up project resources in the project metadata file."
    if default_help:
        arg_help = f"Optional. {arg_help}  Default: {default_help}"
    parser.add_argument("--project", required=not default_help, help=arg_help)


def add_project_metadata_argument(parser: argparse.ArgumentParser, default: Optional[str] = None) -> None:
    """Add --project-metadata, read by ProjectMetadata.from_yaml().
    With no default, ProjectMetadata.from_yaml() chooses one for the storage backend."""
    default_help = "Default: %(default)s" if default else path_util.describe_backend_defaults(PROJECT_METADATA_DEFAULTS)
    parser.add_argument(
        "--project-metadata", metavar="PATH", default=default,
        help="Optional. Override path to a yaml file containing project resources, keyed by project name.  "
             + default_help)


class ProjectMetadata:

    def __init__(self, projects: dict[str, dict[str, Any]], path: str) -> None:
        self.projects: dict[str, dict[str, Any]] = projects
        self.path: str = path

    @classmethod
    def from_yaml(cls, path: Optional[str], storage_backend: StorageBackend) -> Self:
        """Load project metadata from a YAML file."""
        if path is None:
            path = PROJECT_METADATA_DEFAULTS[storage_backend]
        project_metadata = path_util.load_yaml(path)
        projects_list = project_metadata['projects']
        projects = {resources['name']: resources for resources in projects_list}
        return cls(projects, path)

    def get_project(self, path: str) -> Optional[str]:
        """Return the project name for a given path, or return None if it cannot be determined."""
        for resources in self.projects.values():
            name = resources['name']
            ca_path = resources.get('ca_path')
            ce_path = resources.get('ce_path')
            standard_bucket = resources.get('standard_bucket')
            temp_bucket = resources.get('temp_bucket')
            if ca_path and path_util.is_parent_child(ca_path, path):
                return name
            if ce_path and path_util.is_parent_child(ce_path, path):
                return name
            if standard_bucket and path_util.is_parent_child(f"gs://{standard_bucket}", path):
                return name
            if temp_bucket and path_util.is_parent_child(f"gs://{temp_bucket}", path):
                return name
        return None

    def analysis_dir(self, project: str, storage_backend: StorageBackend) -> str:
        """Return the analysis directory for a given project and storage backend, or raise if the project is not found."""
        resources = self.get_resources(project)
        match storage_backend:
            case StorageBackend.LOCAL:
                ca_path = resources.get('ca_path')
                if not ca_path:
                    raise ClpUserError(
                        f"Project '{project}' does not have a 'ca_path' defined in the project metadata '{self.path}'")
                return str(ca_path)
            case StorageBackend.GCS:
                standard_bucket = resources.get('standard_bucket')
                name = resources.get('name')
                if not standard_bucket:
                    raise ClpUserError(
                        f"Project '{project}' does not have a 'standard_bucket' defined in the project metadata "
                        f"'{self.path}'")
                return f"gs://{standard_bucket}/{name}"
            case _:
                raise ValueError(f"Unsupported storage backend '{storage_backend}'")

    def tower_workspace(self, project: str) -> str:
        """Return the Tower workspace for a given project, or raise if the project is not found."""
        resources = self.get_resources(project)
        tower_workspace = resources.get('tower_workspace')
        if not tower_workspace:
            raise ClpUserError(
                f"Project '{project}' does not have a 'tower_workspace' defined in the project metadata '{self.path}'")
        return tower_workspace

    def tower_workspaces(self) -> List[str]:
        """Return the distinct Tower workspaces of all projects, in the order first listed.
        Projects without a 'tower_workspace' are left out."""
        tower_workspaces = (resources.get('tower_workspace') for resources in self.projects.values())
        return list(dict.fromkeys(tower_workspace for tower_workspace in tower_workspaces if tower_workspace))

    def get_resources(self, project: str) -> dict[str, Any]:
        """Return the resources for a given project, or raise if the project is not found."""
        if project not in self.projects:
            raise ClpUserError(f"Project '{project}' not found in the project metadata '{self.path}'")
        resources = self.projects[project]
        if not isinstance(resources, dict):
            raise ClpUserError(
                f"expected a yaml mapping for project '{project}' in the project metadata '{self.path}', "
                f"found {type(resources).__name__}")
        return resources
