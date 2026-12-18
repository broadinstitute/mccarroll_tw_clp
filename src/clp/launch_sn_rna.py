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
"""Launch the single-nucleus RNA-seq (snRNA) workflow cascade for a library in Seqera.
"""
import argparse
import getpass
import os
import sys
import tempfile
from typing import Any, Dict, List, Optional

import yaml

import util.path_util as path_util
from manifest.constants import FASTQ_READ1, FASTQ_READ2
from manifest.enums import Stage, enum_names
from manifest.manifest_keys import SnRnaManifestKey
from manifest.util.documenter import TextYamlManifestDocumenter
from manifest.util.manifest_util import YamlManifestUtil
from manifest.util.path_collector import collect_paths
from util import misc_util, output_label_util
from util.argparse_util import HiddenArguments, LaunchSnRnaError, email_type, manifest_path_type, path_type
from util.path_util import StorageBackend
from util.project_metadata_util import PROJECT_METADATA_DEFAULTS, ProjectMetadata
from util.reference_metadata_util import validateReference, getReferenceName, get_reference_parents
from util.tenx_metadata_util import TENX_METADATA_DEFAULTS, TenxMetadata
from util.tw_launch_util import add_tw_launch_arguments, build_tw_launch_command, run_tw_launch

_MODULE_DOC = __doc__


class LaunchSnRna:
    """Launches the snRNA workflow cascade for a library in Seqera cloud.

    Base class holding all the shared launch logic. Subclasses customize behavior by overriding
    `manifest_key_class` (used to validate the manifest and document its keys) and, if needed,
    `default_pipeline`, `default_revision` or `prog_description`.
    """

    manifest_key_class = SnRnaManifestKey
    default_pipeline = "https://github.com/broadinstitute/mccarroll_nextflow"
    default_revision = "prod"
    prog_description = _MODULE_DOC

    def __init__(self) -> None:
        self.manifest: Dict[str, Any] = {}
        self.manifests: List[Dict[str, Any]] = []
        self.storage_backend: Optional[StorageBackend] = None
        self.project_metadata: Optional[ProjectMetadata] = None
        self.tower_workspace: Optional[str] = None
        self.tenx_metadata: Optional[TenxMetadata] = None
        self.stages: List[str] = enum_names(Stage)

    def stage_index(self, stage: str) -> int:
        """Return the index of the given stage in the stages list."""
        if stage not in self.stages:
            raise LaunchSnRnaError(f"Invalid stage: {stage}")
        return self.stages.index(stage)

    def print_manifest_keys(self, out) -> None:
        print("\nManifest keys:", file=out)
        documenter = TextYamlManifestDocumenter(out=out)
        for element in self.manifest_key_class.get_documentation_recursive_roots():
            documenter.document_element_recursive(element, 0)
        for element in self.manifest_key_class.get_documentation_non_recursive_roots():
            documenter.document_element_non_recursive(element, 0)

    class _ArgumentParser(argparse.ArgumentParser):
        def __init__(self, launcher, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._launcher = launcher

        def print_help(self, file=None) -> None:
            super().print_help(file)
            out = file if file is not None else sys.stdout
            self._launcher.print_manifest_keys(out)

    def build_parser(self) -> argparse.ArgumentParser:
        parser = self._ArgumentParser(self, description=self.prog_description)
        hidden = HiddenArguments()
        hidden.add_help_full_argument(parser)
        parser.add_argument(
            "manifest", type=manifest_path_type, nargs="*",
            help="Yaml manifest file describing the libraries to process.  If more than one manifest file "
                 "is provided, they will be combined with earlier manifest files taking precedence if key collisions.")
        parser.add_argument(
            "--yaml", "-y", action="append", default=[], metavar="YAML",
            help="Yaml string (e.g. --yaml 'cbrbArgs: foo') applied on top of the manifest(s).  May be specified "
                 "more than once.  Yaml strings take precedence over the manifest(s), and later --yaml strings "
                 "take precedence over earlier ones.")
        parser.add_argument(
            "--project", required=True,
            help="Project name, used to look up project resources in the project metadata file.")
        parser.add_argument(
            "--project-metadata", metavar="PATH",
            help="Optional. Override path to a yaml file containing project resources, keyed by project name.  "
                 + path_util.describe_backend_defaults(PROJECT_METADATA_DEFAULTS))
        parser.add_argument(
            "--tenx-metadata", metavar="PATH",
            help="Optional. Override path to a yaml file containing 10X chemistry version metadata.  "
                 + path_util.describe_backend_defaults(TENX_METADATA_DEFAULTS))
        parser.add_argument(
            "--email", type=email_type, metavar="EMAIL",
            default=f"{getpass.getuser()}@broadinstitute.org",
            help="Email address of the user launching this workflow. Default: %(default)s)")
        parser.add_argument(
            "--output-dir", type=path_type, metavar="PATH",
            help="Path under which workflow outputs will be written. Default: determined based on project and library")
        parser.add_argument(
            "--stop-at", choices=enum_names(Stage), metavar="STAGE",
            help="Optional. Stop the pipeline(s) after this stage. Must be one of: %(choices)s.")
        add_tw_launch_arguments(parser, hidden, self.default_pipeline, self.default_revision)
        parser.add_argument("--allow-overwrite", "-f", action="store_true", default=False,
                            help="Allow overwriting existing output directories. Default: %(default)s")
        parser.add_argument("--verbose", "-v", action="store_true", default=False)
        parser.add_argument("--dry-run", action="store_true", default=False, help="Don't actually run the workflow")
        return parser

    def parse_args(self, argv: Optional[List[str]] = None) -> argparse.Namespace:
        return self.build_parser().parse_args(argv)

    @staticmethod
    def parse_yaml_string(yaml_string: str) -> Dict[str, Any]:
        try:
            loaded = yaml.safe_load(yaml_string)
        except yaml.YAMLError as e:
            raise LaunchSnRnaError(f"could not parse --yaml string '{yaml_string}': {e}")
        if loaded is None:
            return {}
        if not isinstance(loaded, dict):
            raise LaunchSnRnaError(
                f"expected a yaml mapping in --yaml string '{yaml_string}', found {type(loaded).__name__}")
        return loaded

    def load_and_combine_manifests(self, manifest_paths: List[str], yaml_strings: Optional[List[str]] = None
                                   ) -> Dict[str, Any]:
        """Load each yaml manifest in order and merge them into one, with the earlier manifest taking precedence
        in the event of collisions.  Then apply each yaml string in order, with each taking precedence over the
        manifests and over any earlier yaml strings."""
        combined: Dict[str, Any] = {}
        for manifest_path in manifest_paths:
            manifest = path_util.load_yaml(manifest_path)
            combined = YamlManifestUtil.project_defaults(combined, manifest)
        for yaml_string in yaml_strings or []:
            combined = YamlManifestUtil.project_defaults(self.parse_yaml_string(yaml_string), combined)
        # note that it might be the case that the manifest is empty, e.g. if starting at standard_analysis stage,
        # which often has no parameters.
        return combined

    def load_metadata(self, args: argparse.Namespace) -> None:
        if not self.storage_backend:
            raise RuntimeError("storage_backend must be set before calling load_metadata()")
        self.project_metadata = ProjectMetadata.from_yaml(args.project_metadata, self.storage_backend)
        self.tenx_metadata = TenxMetadata.from_yaml(args.tenx_metadata, self.storage_backend)

    def load_launch_state(self, args: argparse.Namespace) -> None:
        self.manifest = self.load_and_combine_manifests(args.manifest, args.yaml)
        self.manifests = [self.manifest]

    def get_manifests(self) -> List[Dict[str, Any]]:
        return self.manifests

    def get_project(self, args: argparse.Namespace) -> str:
        return args.project

    def get_tower_workspace(self, args: argparse.Namespace) -> str:
        project = self.get_project(args)
        if not self.project_metadata:
            raise RuntimeError("Project metadata must be loaded before getting the tower workspace.")
        tower_workspace = self.tower_workspace or self.project_metadata.tower_workspace(project)
        self.tower_workspace = tower_workspace
        return tower_workspace

    def getRunName(self, manifest: Dict[str, Any]) -> str:
        """Return a run name based on the experiment date and library name."""
        runName = manifest['experimentDate'] + '_' + manifest['library']
        return runName

    def force_lists(self, manifest: Dict[str, Any]) -> None:
        """Force list_allowed manifest keys to be lists, even if the manifest has a single value.
        Note that this is done using SnRnaManifestKey rather than the manifest_key_class,
        because the dragen manifest has been converted into multiple SnRnaManifestKey manifests at this point,
        so SnRnaManifestKey defines the requirements."""
        for key in SnRnaManifestKey.root_elements_no_downstream():
            elementName = key.name
            if key.list_allowed and elementName in manifest:
                manifest[elementName] = misc_util.force_list(manifest[elementName])

    def get_output_subdirectory(self, manifest: Dict[str, Any]) -> str:
        """Return the output subdirectory for the given manifest, based on the start_at stage and any labels."""
        outputSubDir = manifest['outdir']
        start_at = manifest.get('start_at', Stage.beginning.name)
        startAtIndex = self.stage_index(start_at)
        if startAtIndex >= self.stage_index(Stage.alignment.name):
            outputSubDir = outputSubDir + "/" + getReferenceName(manifest['reference'])
        if startAtIndex >= self.stage_index(Stage.cbrb.name):
            outputSubDir = outputSubDir + "/cbrb/" + manifest['cbrb_label']
        if startAtIndex >= self.stage_index(Stage.cell_selection.name):
            outputSubDir = outputSubDir + "/cell_selection/" + manifest['cell_selection_label']
        if startAtIndex >= self.stage_index(Stage.standard_analysis.name):
            outputSubDir = outputSubDir + "/standard_analysis"
        if startAtIndex == self.stage_index(Stage.dropulation.name):
            if 'dropulation_label' in manifest:
                outputSubDir = outputSubDir + "/village/" + manifest['dropulation_label']
            elif 'mmc_label' in manifest:
                outputSubDir = outputSubDir + "/mmc/" + manifest['mmc_label']
        elif startAtIndex == self.stage_index(Stage.mmc.name):
            if 'mmc_label' not in manifest:
                raise LaunchSnRnaError("Unpossible! mmc_label not in manifest when starting at mmc stage")
            outputSubDir = outputSubDir + "/mmc/" + manifest['mmc_label']
        return outputSubDir

    def check_preexisting(self, manifest: Dict[str, Any], allow_overwrite: bool, outputSubDir: str) -> None:
        """Check if the output directory already exists. If it does and --allow-overwrite is not set, raise an error."""
        self.check_preexisting_directory(allow_overwrite, outputSubDir)
        start_at = manifest.get('start_at', Stage.beginning.name)
        startAtIndex = self.stage_index(start_at)
        if startAtIndex == self.stage_index(Stage.dropulation.name) and 'mmc_label' in manifest:
            # mmc and dropulation are unusual in that one is not nested in the other, so go up 2 levels from outputSubDir to check for the mmc directory
            dirToCheck = path_util.parent_dir(path_util.parent_dir(outputSubDir))
            self.check_preexisting_directory(allow_overwrite, dirToCheck + "/mmc/" + manifest['mmc_label'])

    def check_preexisting_directory(self, allow_overwrite: bool, dirToCheck):
        if path_util.exists(dirToCheck):
            if not allow_overwrite:
                raise LaunchSnRnaError(
                    f"Output directory '{dirToCheck}' already exists. Use --allow-overwrite to overwrite.")
            else:
                print(f"Warning: Output directory '{dirToCheck}' already exists and will be overwritten.",
                      file=sys.stderr)

    def launch_manifest(self, manifest: Dict[str, Any], args: argparse.Namespace) -> None:
        self.force_lists(manifest)
        if not self.project_metadata:
            raise RuntimeError("Project metadata must be loaded before launching a manifest.")
        if not self.storage_backend:
            raise RuntimeError("Storage backend must be set before launching a manifest.")
        if not self.tenx_metadata:
            raise RuntimeError("10X metadata must be loaded before launching a manifest.")
        manifest.update(self.tenx_metadata.get_tenx_metadata(manifest['version10X']))
        output_label_util.add_output_labels(manifest)
        runName = self.getRunName(manifest)
        if args.output_dir:
            outdir = args.output_dir
            if path_util.storage_backend(outdir) != self.storage_backend:
                raise LaunchSnRnaError(
                    f"Output directory '{outdir}' is not on the same storage backend as the manifest paths ({self.storage_backend})"
                )
        else:
            project = self.get_project(args)
            outdir = f"{self.project_metadata.analysis_dir(project, self.storage_backend)}/{runName}"
        manifest['outdir'] = outdir
        manifest['email'] = args.email
        start_at = manifest.get('start_at', Stage.beginning.name)
        if start_at == Stage.dropulation.name and 'dropulation_label' not in manifest:
            # If starting at dropulation stage and dropulation is not present, we need to start at the mmc stage instead.
            manifest['start_at'] = Stage.mmc.name
            start_at = Stage.mmc.name
        if start_at == Stage.mmc.name and 'mmc_label' not in manifest:
            raise LaunchSnRnaError("Cannot start at mmc stage without specifying mmcQueryMarkers in the manifest")
        if args.stop_at:
            if self.stage_index(args.stop_at) < self.stage_index(start_at):
                raise LaunchSnRnaError(
                    f"Cannot stop at stage '{args.stop_at}' which is before the start_at stage '{start_at}'")
            manifest['stop_at'] = args.stop_at
        for fastq in manifest[FASTQ_READ1] + manifest[FASTQ_READ2]:
            path_util.require_file(fastq)
        if 'reference' in manifest:
            validateReference(manifest['reference'], self.storage_backend)
        manifest['referenceParents'] = get_reference_parents(self.storage_backend)
        outputSubDir = self.get_output_subdirectory(manifest)
        self.check_preexisting(manifest, args.allow_overwrite, outputSubDir)
        params_yaml = tempfile.mkstemp(suffix=".yaml", prefix=manifest['library'] + '.', text=True)
        with os.fdopen(params_yaml[0], "w") as f:
            yaml.safe_dump(manifest, f, default_flow_style=False, sort_keys=False)
        if args.verbose:
            print("Wrote manifest to " + params_yaml[1])
        if runName[0].isdigit():
            runName = 'x' + runName
        lstCommandLine = build_tw_launch_command(
            args, self.get_tower_workspace(args), params_yaml[1], runName, outdir)
        run_tw_launch(lstCommandLine, args)

    def get_manifest_label(self, manifest: Dict[str, Any]) -> str:
        """Short label for telling this manifest apart from the others in messages.  Empty when there is
        nothing to distinguish, as when only one manifest is launched.  Subclasses that launch several
        manifests override this."""
        return ""

    def validate_manifest_storage_backends(self) -> None:
        """Raise if the paths in the manifests to be launched mix storage backends, e.g. gs:// and local.
        The manifests are expected to be already combined into self.manifests with the SnRnaManifestKey root elements.
        Sets the storage backend if there is one."""
        by_storage_backend: Dict[StorageBackend, List[str]] = {}
        for manifest in self.get_manifests():
            label = self.get_manifest_label(manifest)
            prefix = f"{label}: " if label else ""
            for location, path in collect_paths(manifest, SnRnaManifestKey.root_elements()):
                paths = by_storage_backend.setdefault(path_util.storage_backend(path), [])
                paths.append(f"{prefix}{location}={path}")
        if len(by_storage_backend) == 0:
            raise LaunchSnRnaError("Expected at least one path in the manifest, but found none.")
        if len(by_storage_backend) > 1:
            details = []
            for storage_backend, paths in by_storage_backend.items():
                path_details = "\n  - ".join(paths)
                storage_backend_details = f"{storage_backend.label}:\n  - {path_details}"
                details.append(storage_backend_details)
            detail = "\n".join(details)
            raise LaunchSnRnaError(f"manifest paths must all be the same type, but found a mix:\n{detail}")
        self.storage_backend = next(iter(by_storage_backend.keys()))

    def main(self, argv: Optional[List[str]] = None) -> int:
        args = self.parse_args(argv)
        self.load_launch_state(args)
        errors = self.manifest_key_class.validate_manifest(self.manifest)
        if errors:
            print("Errors parsing manifest:\n" + "\n".join(errors), file=sys.stderr)
            return 1
        self.validate_manifest_storage_backends()
        self.load_metadata(args)
        for manifest in self.get_manifests():
            self.launch_manifest(manifest, args)
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    try:
        return LaunchSnRna().main(argv)
    except LaunchSnRnaError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
