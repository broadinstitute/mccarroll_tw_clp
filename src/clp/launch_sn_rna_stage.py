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
"""
Launch the single-nucleus RNA-seq (snRNA) workflow on an existing library, starting at the stage specified by the user.
This is useful for re-running a workflow from a particular stage, for running a workflow on a library that has already
been processed up to a certain point, or running a stage with different parameters.

Note that downstream stages will also be run if enabled in the manifest.
"""
import argparse
import sys
from typing import Any, Dict, List, Optional

from clp.launch_sn_rna import LaunchSnRna
from manifest.enums import Stage, enum_names
from manifest.manifest_keys import dctStageSchemaElements, dctStartAtManifestKeys
from manifest.util.documenter import TextYamlManifestDocumenter
from util import path_util
from util.argparse_util import LaunchSnRnaError, path_type

_MODULE_DOC = __doc__


def getNextStage(stage: str) -> Optional[str]:
    """Return the next stage after the given stage, or None if there is no next stage."""
    stages = list(enum_names(Stage))
    try:
        index = stages.index(stage)
    except ValueError:
        raise ValueError(f"Invalid stage: {stage}")
    if index + 1 < len(stages):
        return stages[index + 1]
    raise LaunchSnRnaError(f"Stage has no downstream stage: {stage}")


# number of directory levels to go up from the properties.yaml file to find the upstream properties.yaml file for each stage
dctUpstreamStageLevels = {
    Stage.mmc.name: 2,
    Stage.dropulation.name: 2,
    Stage.standard_analysis.name: 1,
    Stage.cell_selection.name: 2,
    Stage.cbrb.name: 2,
    Stage.alignment.name: 1,
}

# number of directory levels to go up from the properties.yaml file to find the library directory
dctLevelsToRoot = {
    Stage.mmc.name: 8,
    Stage.dropulation.name: 8,
    Stage.standard_analysis.name: 6,
    Stage.cell_selection.name: 5,
    Stage.cbrb.name: 3,
    Stage.alignment.name: 1,
    'beginning': 0,
}


def getUpstreamPropertiesPath(properties_path: str, levels: int) -> str:
    upstream_properties_dir = path_util.parent_dir(properties_path)
    for _ in range(levels):
        upstream_properties_dir = path_util.parent_dir(upstream_properties_dir)
    upstream_properties_path = path_util.join(upstream_properties_dir, "properties.yaml")
    if not path_util.exists(upstream_properties_path):
        raise LaunchSnRnaError(f"Upstream properties file not found: {upstream_properties_path}")
    return upstream_properties_path


def getLibraryDirectoryFromPropertiesPath(properties_path: str, stage: str) -> str:
    """Return the library directory for the given properties.yaml file and upstream stage."""
    levels_to_root = dctLevelsToRoot.get(stage)
    if levels_to_root is None:
        raise LaunchSnRnaError(f"Upstream stage '{stage}' is not recognized.")
    library_dir = path_util.parent_dir(properties_path)
    for _ in range(levels_to_root):
        library_dir = path_util.parent_dir(library_dir)
    return library_dir


def loadAllUpstreamProperties(properties_path: str) -> Dict[str, Any]:
    """Load all properties from the given properties.yaml file and all upstream properties.yaml files."""
    dctProperties = path_util.load_yaml(properties_path)
    upstream_stage = dctProperties.get('stage')
    if upstream_stage is None:
        raise LaunchSnRnaError(f"Properties file '{properties_path}' does not contain a 'stage' key.")
    while upstream_stage in dctUpstreamStageLevels.keys():
        properties_path = getUpstreamPropertiesPath(properties_path, dctUpstreamStageLevels[upstream_stage])
        upstream_properties = path_util.load_yaml(properties_path)
        upstream_stage = upstream_properties.get('stage')
        # There shouldn't be key collisions between upstream and downstream properties, but if there are, the downstream properties should take precedence.
        upstream_properties.update(dctProperties)
        dctProperties = upstream_properties
    return dctProperties


class LaunchSnRnaStage(LaunchSnRna):
    prog_description = _MODULE_DOC

    def print_manifest_keys(self, out) -> None:
        print(
            "\nManifest keys by stage.  Manifest keys should be at top level.  They are grouped below by stage for clarity.  "
            "Note that downstream manifest keys are allowed:", file=out)
        documenter = TextYamlManifestDocumenter(out=out)
        for stage in enum_names(Stage):
            # Can't start at beginning with this command
            if stage != Stage.beginning.name:
                print(f"\nStage: {stage}", file=out)
                for element in dctStageSchemaElements.get(stage, []):
                    documenter.document_element_recursive(element, 0)

    def build_parser(self) -> argparse.ArgumentParser:
        parser = super().build_parser()
        project_action = parser._option_string_actions["--project"]
        project_action.required = False
        project_action.help = f"{project_action.help or ''} Default: Inferred from the location of the properties file.".strip()
        parser.add_argument(
            "--properties", type=path_type, metavar="PATH", required=True,
            help="Path to properties.yaml that is upstream of the stage to be started.")
        return parser

    def get_project(self, args: argparse.Namespace) -> str:
        if args.project is None:
            # scan through project dictionaries in self.project_metadata and return the matching project name
            if not self.project_metadata:
                raise RuntimeError("Project metadata was not loaded.")
            args.project = self.project_metadata.get_project(args.properties)
            if args.project is None:
                raise LaunchSnRnaError(
                    f"Could not infer project name from properties file '{args.properties}'.  "
                    f"use --project to specify the project name explicitly.")
        return args.project

    def load_launch_state(self, args: argparse.Namespace) -> None:
        super().load_launch_state(args)
        dctProperties = path_util.load_yaml(args.properties)
        upstreamStage = dctProperties['stage']
        if args.output_dir is None:
            args.output_dir = getLibraryDirectoryFromPropertiesPath(args.properties, upstreamStage)
        self.start_stage = getNextStage(upstreamStage)
        errors = dctStartAtManifestKeys[self.start_stage].validate_manifest(self.manifest)
        if errors:
            raise LaunchSnRnaError("Errors parsing manifest:\n" + "\n".join(errors))
        manifest = loadAllUpstreamProperties(args.properties)
        # Output directory labels are recomputed in launch_manifest(), so don't need to be removed here.
        # mmcModel is the old name for mmc_label, which may appear in older properties files.
        lstKeysToRemove = ['stage', 'submitter', 'mmcModel']
        for key in lstKeysToRemove:
            manifest.pop(key, None)
        # There shouldn't be key collisions between upstream properties and current manifest, but if there are, the manifest should take precedence.
        manifest.update(self.manifest)
        manifest['start_at'] = self.start_stage
        self.manifest = manifest
        self.manifests = [self.manifest]

    def getRunName(self, manifest: Dict[str, Any]) -> str:
        run_name = super().getRunName(manifest)
        if self.start_stage == Stage.dropulation.name and 'dropulation_label' not in manifest:
            return f"{Stage.mmc.name}_{run_name}"
        if self.start_stage == Stage.cbrb.name and manifest.get('skipCbrb', False):
            return f"skip_cbrb_{run_name}"
        return f"{self.start_stage}_{run_name}"

    def main(self, argv: Optional[List[str]] = None) -> int:
        args = self.parse_args(argv)
        self.load_launch_state(args)
        self.validate_manifest_storage_backends()
        self.load_metadata(args)
        for manifest in self.get_manifests():
            self.launch_manifest(manifest, args)
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    try:
        return LaunchSnRnaStage().main(argv)
    except LaunchSnRnaError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
