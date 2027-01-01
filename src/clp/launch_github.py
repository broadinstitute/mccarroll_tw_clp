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
"""Launch any Nextflow pipeline on GitHub in Seqera cloud, in the workspace and compute environment of a project.
"""
import argparse
import getpass
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

import util.path_util as path_util
from util import argparse_util, project_metadata_util, tw_launch_util
from util.argparse_util import (
    HiddenArguments,
    check_preexisting_directory,
    file_type,
    optional_email_type,
    path_type,
)
from util.errors import ClpUserError, run_main
from util.github_util import GitHubPipeline, GitHubUrl, is_commit_hash
from util.project_metadata_util import ProjectMetadata
from util.tw_launch_util import build_tw_launch_command, run_tw_launch, tw_run_name, tw_run_name_type, write_params_yaml

_MODULE_DOC = __doc__


class LaunchGitHub:
    """Launches a Nextflow pipeline on GitHub in Seqera cloud."""

    prog_description = _MODULE_DOC

    def build_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description=self.prog_description)
        hidden = HiddenArguments()
        hidden.add_help_full_argument(parser)
        parser.add_argument(
            "pipeline", metavar="URL",
            help="GitHub URL of the pipeline to launch: the repository, or a link to a .nf file in it.  "
                 "A link runs that file at that branch, tag or commit, with the nextflow_schema.json next to it if "
                 "there is one.")
        parser.add_argument(
            "--params", "-p", type=file_type, metavar="PATH",
            help="Optional. YAML or JSON file of pipeline parameters, either a local file or a gs:// path.  "
                 "Default: the pipeline's default params.")
        parser.add_argument(
            "--email", type=optional_email_type, metavar="EMAIL",
            default=f"{getpass.getuser()}@broadinstitute.org",
            help="Email address of the user launching this workflow, passed to the pipeline as the 'email' parameter.  "
                 "Not passed if the params already set an email, if the nextflow_schema.json doesn't list "
                 "email, or with --email '' or --email null.  "
                 "Default: %(default)s")
        project_metadata_util.add_project_argument(parser)
        project_metadata_util.add_project_metadata_argument(parser)
        parser.add_argument(
            "--output-dir", type=path_type, metavar="PATH",
            help="Path under which workflow outputs will be written.  "
                 "A gs:// path runs in Google Batch and a local path runs in UGER.  "
                 "Overrides any outdir in the params, or else is passed as outdir if the nextflow_schema.json "
                 "lists outdir.  "
                 "Default: the outdir in the params.")
        parser.add_argument(
            "--name", type=tw_run_name_type, metavar="NAME",
            help="Optional. Name of the run.  Default: from the workflow name in the URL.")
        tw_launch_util.add_tw_launch_arguments(parser, hidden, default_pipeline=None, default_revision=None)
        argparse_util.add_allow_overwrite_argument(parser)
        return parser

    def parse_args(self, argv: Optional[List[str]] = None) -> argparse.Namespace:
        return self.build_parser().parse_args(argv)

    @staticmethod
    def check_ref_conflict(args: argparse.Namespace) -> None:
        """Raise if the URL names a branch, tag or commit and so do --revision or --commit-id.
        Only parses the URL, so this fails before any call to GitHub."""
        url = GitHubUrl.parse(args.pipeline)
        if url.ref and (args.revision or args.commit_id):
            raise ClpUserError(
                f"The URL already names '{url.ref}'.  Don't also use --revision or --commit-id, "
                f"or use the repository URL {url.repo_url} instead.")

    @staticmethod
    def resolve_ref(pipeline: GitHubPipeline, args: argparse.Namespace) -> Tuple[Optional[str], Optional[str]]:
        """Return the revision and commit ID to launch.
        They come from the branch, tag or commit in the URL, if any, or else from --revision and --commit-id.
        A short --commit-id is expanded to the full commit ID.
        Call check_ref_conflict() first."""
        if pipeline.ref:
            return pipeline.revision, pipeline.commit_id
        if not args.commit_id:
            return args.revision, None
        if not is_commit_hash(args.commit_id):
            raise ClpUserError(
                f"--commit-id must be a commit hash of 7 to 40 hex digits, found '{args.commit_id}'.  "
                f"Use --revision for a branch or tag.")
        return args.revision, pipeline.full_commit(args.commit_id, args.verbose)

    @staticmethod
    def load_params(params_path: str) -> Dict[str, Any]:
        """Load a .json params file as JSON, and any other as YAML.  YAML is not an exact superset of JSON."""
        if params_path.lower().endswith(".json"):
            return path_util.load_json(params_path)
        return path_util.load_yaml(params_path)

    @staticmethod
    def resolve_output_dir(output_dir: Optional[str], params: Dict[str, Any]) -> str:
        """Return --output-dir or the params outdir."""
        if output_dir:
            return output_dir
        outdir = params.get('outdir')
        if not outdir:
            raise ClpUserError("Set the output directory with --output-dir or with outdir in --params.")
        return path_util.absolute(outdir)

    @staticmethod
    def write_params(
            params: Dict[str, Any],
            schema_params: Set[str],
            email: Optional[str],
            output_dir: str,
            run_name: str,
            verbose: int,
    ) -> str:
        """Write the params to a local temp file with common parameters set if appropriate.
        Return the temp file's path.
        The output directory still reaches Nextflow as outputDir, from `tw launch --output-dir`."""

        def accepts(name: str) -> bool:
            if name in schema_params:
                return True
            if verbose:
                print(f"Not setting the undeclared '{name}' param")
            return False

        if email and 'email' not in params and accepts('email'):
            params['email'] = email
        # An outdir already in the params must be declared, or the run fails either way
        if 'outdir' in params or accepts('outdir'):
            params['outdir'] = output_dir
        return write_params_yaml(params, run_name, verbose)

    def main(self, argv: Optional[List[str]] = None) -> int:
        args = self.parse_args(argv)
        self.check_ref_conflict(args)
        pipeline = GitHubPipeline.from_url(args.pipeline, args.verbose)
        revision, commit_id = self.resolve_ref(pipeline, args)
        params = self.load_params(args.params) if args.params else {}
        output_dir = self.resolve_output_dir(args.output_dir, params)
        check_preexisting_directory(args.allow_overwrite, output_dir)
        storage_backend = path_util.storage_backend(output_dir)
        project_metadata = ProjectMetadata.from_yaml(args.project_metadata, storage_backend)
        tower_workspace = project_metadata.tower_workspace(args.project)
        run_name = args.name or tw_run_name(pipeline.name)
        schema_params = pipeline.schema_params(commit_id or revision, args.verbose)
        schema_name = pipeline.schema_name if schema_params is not None else None
        params_yaml = self.write_params(
            params,
            schema_params or set(),
            args.email,
            output_dir,
            run_name,
            args.verbose,
        )
        command = build_tw_launch_command(
            args,
            tower_workspace,
            params_yaml,
            run_name,
            output_dir,
            pipeline.repo_url,
            revision,
            commit_id,
            pipeline.main_script,
            schema_name,
        )
        run_tw_launch(command, args)
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    return run_main(lambda: LaunchGitHub().main(argv))


if __name__ == "__main__":
    sys.exit(main())
