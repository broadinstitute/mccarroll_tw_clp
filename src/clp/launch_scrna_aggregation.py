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
Launch the scRNA aggregation workflow in Seqera cloud.  The workflow merges the DGEs of several
single-library scRNA-seq runs into one merged sparse matrix, merged cell metadata, library metrics,
and donor / cell type reports and metacells.  What to aggregate comes from a YAML manifest with a
'dges' list (one entry per library) and an optional 'dgeDefaults'.
"""
import argparse
import os
import sys
import tempfile
from typing import Any, Dict, List, Optional

import yaml

import util.path_util as path_util
from util.argparse_util import HiddenArguments, LaunchSnRnaError, manifest_path_type, path_type
from util.path_util import StorageBackend
from util.project_metadata_util import PROJECT_METADATA_DEFAULTS, ProjectMetadata
from util.tw_launch_util import add_tw_launch_arguments, build_tw_launch_command, run_tw_launch

_MODULE_DOC = __doc__


class LaunchScrnaAggregation:
    """Launches the scRNA aggregation workflow in Seqera cloud."""

    default_pipeline = "https://github.com/broadinstitute/mccarroll-scrna-aggregation"
    default_revision = "prod"
    # must satisfy nextflowVersion in the workflow's nextflow.config
    default_nextflow_version = "26.10.4"
    # Seqera launches from a GitHub URL with the v1 parser unless told otherwise, and the workflow needs v2
    default_syntax_parser = "v2"
    prog_description = _MODULE_DOC

    def build_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description=self.prog_description)
        hidden = HiddenArguments()
        hidden.add_help_full_argument(parser)
        parser.add_argument(
            "manifest", type=manifest_path_type,
            help="YAML aggregation manifest, either a local file or a gs:// path.  "
                 "Copied if necessary to the output directory.")
        parser.add_argument(
            "--analysis-id", required=True,
            help="Label of this aggregation: prefix of the merged output files.  Also used as the run name.  "
                 "Must differ from every library id.")
        parser.add_argument(
            "--mmc-model", metavar="MODEL",
            help="Optional. MapMyCells model to use instead of the first model of each library.")
        parser.add_argument(
            "--mmc-level", metavar="LEVEL",
            help="Optional. MapMyCells taxonomy level for the cell type column.  Default: the top level of the taxonomy.")
        parser.add_argument(
            "--run-qc", action="store_true", default=False,
            help="Run the optional aggregation QC step, which writes PDFs of library, donor and cell type QC and "
                 "donor_qc.txt to qc_plots/ under the output directory.  The other --qc-* options require this.")
        parser.add_argument(
            "--qc-conditions-file", type=path_type, metavar="PATH",
            help="Optional. Path to a TSV with a header and two columns (library, condition).  Every library "
                 "must be in it.  Adds plots that compare library metrics, donor nuclei counts and cell type "
                 "counts, median UMIs and proportions across conditions.  Not with --qc-condition-column.  "
                 "Copied if necessary to the output directory.")
        parser.add_argument(
            "--qc-condition-column", metavar="COLUMN",
            help="Optional. Name of a cell metadata column (for example one added by a manifest join) with one value "
                 "per library, used as the condition as --qc-conditions-file would be.  Not with "
                 "--qc-conditions-file.")
        parser.add_argument(
            "--qc-core-cell-types", type=path_type, metavar="PATH",
            help="Optional. Path to a file with one core cell type per line (no header).  Labels must belong "
                 "to the chosen MapMyCells model and level.  "
                 "Copied if necessary to the output directory.")
        parser.add_argument(
            "--project", required=True,
            help="Project name, used to look up project resources in the project metadata file.")
        parser.add_argument(
            "--project-metadata", metavar="PATH",
            help="Optional. Override path to a yaml file containing project resources, keyed by project name.  "
                 + path_util.describe_backend_defaults(PROJECT_METADATA_DEFAULTS))
        parser.add_argument(
            "--output-dir", type=path_type, metavar="PATH",
            help="Path under which workflow outputs will be written. "
                 "Default: <project analysis dir>/aggregation/<analysis-id>")
        add_tw_launch_arguments(
            parser,
            hidden,
            self.default_pipeline,
            self.default_revision,
            self.default_nextflow_version,
            self.default_syntax_parser,
        )
        parser.add_argument("--verbose", "-v", action="store_true", default=False)
        parser.add_argument("--dry-run", action="store_true", default=False, help="Don't actually run the workflow")
        return parser

    def parse_args(self, argv: Optional[List[str]] = None) -> argparse.Namespace:
        parser = self.build_parser()
        args = parser.parse_args(argv)
        if args.qc_conditions_file and args.qc_condition_column:
            parser.error("--qc-conditions-file and --qc-condition-column are mutually exclusive")
        if not args.run_qc and (args.qc_conditions_file or args.qc_condition_column or args.qc_core_cell_types):
            parser.error("--qc-conditions-file, --qc-condition-column and --qc-core-cell-types require --run-qc")
        if not args.nextflow_version:
            args.nextflow_version = self.default_nextflow_version
        if not args.syntax_parser:
            args.syntax_parser = self.default_syntax_parser
        return args

    @staticmethod
    def validate_dge_storage_backend(manifest_path: str) -> StorageBackend:
        """Return the storage backend of the dges in a local manifest, and raise an exception if they mix local and
        gs:// paths.  Non local manifests are not read.  Their manifests are assumed to be on the same storage backend."""
        manifest_storage_backend = path_util.storage_backend(manifest_path)
        if manifest_storage_backend != StorageBackend.LOCAL:
            return manifest_storage_backend
        manifest = path_util.load_yaml(manifest_path)
        dges = manifest.get('dges', [])
        paths = [dge.get('dge') for dge in dges if dge.get('dge')]
        storage_backends = path_util.storage_backends(paths)
        if not storage_backends:
            raise LaunchSnRnaError(f"manifest '{manifest_path}' contains no dges")
        if len(storage_backends) > 1:
            storage_backends_list = '\n'.join(f"  - {sb.label}" for sb in storage_backends)
            raise LaunchSnRnaError(
                f"manifest '{manifest_path}' contains an unsupported mix of path types:\n{storage_backends_list}")
        return storage_backends[0]

    @staticmethod
    def copy_to_outdir(src_path: str, outdir: str, dry_run: bool, verbose: bool,
                       dest_name: Optional[str] = None) -> str:
        """Copy src_path to outdir and return the path to the copy."""
        if dest_name is None:
            dest_name = path_util.basename(src_path)
        dest_path = path_util.join(outdir, dest_name)
        if verbose or dry_run:
            print(f"Copy {src_path} to {dest_path}")
        if not dry_run:
            path_util.copy_file(src_path, dest_path)
        return dest_path

    def main(self, argv: Optional[List[str]] = None) -> int:
        args = self.parse_args(argv)

        manifest = args.manifest
        qc_conditions_file = args.qc_conditions_file
        qc_core_cell_types = args.qc_core_cell_types

        dge_storage_backend = self.validate_dge_storage_backend(manifest)

        project_metadata = ProjectMetadata.from_yaml(args.project_metadata, dge_storage_backend)
        tower_workspace = project_metadata.tower_workspace(args.project)

        if args.output_dir:
            outdir = args.output_dir
        else:
            outdir = f"{project_metadata.analysis_dir(args.project, dge_storage_backend)}/aggregation/{args.analysis_id}"

        if path_util.storage_backend(outdir) != dge_storage_backend:
            raise LaunchSnRnaError(
                f"--output-dir '{outdir}' must be a {dge_storage_backend.label} to match the manifest's dges")

        if path_util.storage_backend(manifest) != dge_storage_backend:
            manifest = self.copy_to_outdir(
                manifest,
                outdir,
                args.dry_run,
                args.verbose,
                f"{args.analysis_id}.manifest.yaml",
            )

        if qc_conditions_file and path_util.storage_backend(qc_conditions_file) != dge_storage_backend:
            qc_conditions_file = self.copy_to_outdir(qc_conditions_file, outdir, args.dry_run, args.verbose)

        if qc_core_cell_types and path_util.storage_backend(qc_core_cell_types) != dge_storage_backend:
            qc_core_cell_types = self.copy_to_outdir(qc_core_cell_types, outdir, args.dry_run, args.verbose)

        params: Dict[str, Any] = {
            'manifest': manifest,
            'analysis_id': args.analysis_id,
            'outdir': outdir,
        }
        if args.mmc_model:
            params['mmc_model'] = args.mmc_model
        if args.mmc_level:
            params['mmc_level'] = args.mmc_level
        if args.run_qc:
            params['run_qc'] = True
        if qc_conditions_file:
            params['qc_conditions_file'] = qc_conditions_file
        if args.qc_condition_column:
            params['qc_condition_column'] = args.qc_condition_column
        if qc_core_cell_types:
            params['qc_core_cell_types'] = qc_core_cell_types

        params_yaml = tempfile.mkstemp(suffix=".yaml", prefix=args.analysis_id + '.', text=True)
        with os.fdopen(params_yaml[0], "w") as f:
            yaml.safe_dump(params, f, default_flow_style=False, sort_keys=False)
        if args.verbose:
            print("Wrote params to " + params_yaml[1])

        runName = args.analysis_id
        if runName[0].isdigit():
            runName = 'x' + runName
        lstCommandLine = build_tw_launch_command(
            args, tower_workspace, params_yaml[1], runName, outdir)
        run_tw_launch(lstCommandLine, args)
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    try:
        return LaunchScrnaAggregation().main(argv)
    except LaunchSnRnaError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
