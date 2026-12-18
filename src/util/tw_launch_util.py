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
"""Shared command-line options and command construction for `tw launch`."""
import argparse
import json
import os
import subprocess
import tempfile
from typing import Any, List, Optional, Tuple

from util import path_util
from util.argparse_util import HiddenArguments, path_type
from util.path_util import StorageBackend

COMPUTE_ENV_PREFIXES = {
    StorageBackend.GCS: "Google_Batch_Compute",
    StorageBackend.LOCAL: "UGER_Compute",
}

_compute_env_suffixes_by_workspace: dict[str, str] = {}
_nextflow_config_files_by_workspace_and_compute_env: dict[Tuple[str, str], Optional[str]] = {}


def add_tw_launch_arguments(
        parser: argparse.ArgumentParser,
        hidden: HiddenArguments,
        default_pipeline: str,
        default_revision: str,
        default_nextflow_version: str = "26.10",
        default_syntax_parser: str = "v2",
        default_workspace_secrets: str = "SENDGRID_API_KEY",
) -> None:
    """Add the options that control how the workflow is launched with `tw launch`.

    Most users never need these, so they are hidden from --help and only shown by --help-full."""
    group = parser.add_argument_group("tw launch options")
    hidden.add_argument(
        group, "--pipeline", default=default_pipeline,
        help="Nextflow pipeline to invoke: a GitHub URL, or the name of a pipeline in the workspace Launchpad.  "
             "Default: %(default)s")
    hidden.add_argument(
        group, "--revision", "-r", default=default_revision, metavar="REVISION",
        help="Git branch or tag of the pipeline to run.  Default: %(default)s")
    hidden.add_argument(
        group, "--commit-id", metavar="COMMIT",
        help="Optional. Pin the pipeline to this git commit hash, e.g. to reproduce an earlier run.")
    hidden.add_argument(
        group, "--profile", metavar="PROFILE[,PROFILE...]",
        help="Optional. Comma-separated Nextflow config profile names to apply.")
    hidden.add_argument(
        group, "--compute-env", metavar="NAME",
        help="Optional. Name of compute environment, Google_Batch_Compute, or UGER_Compute.  "
             "Default: Determined from the workspace's primary compute environment and the output directory.")
    hidden.add_argument(
        group, "--work-dir", type=path_type, metavar="PATH",
        help="Optional. Nextflow work directory.  Default: the compute environment's work directory.")
    hidden.add_argument(
        group, "--workspace-secrets", default=default_workspace_secrets, metavar="NAME[,NAME...]",
        help="Comma-separated workspace secrets to make available to the pipeline.  "
             "Use an empty string for none.  Default: %(default)s")
    hidden.add_argument(
        group, "--nextflow-version", default=default_nextflow_version, metavar="VERSION",
        help="Nextflow version to run in a launch container.  "
             "For more information see https://docs.seqera.io/platform-cloud/launch/advanced#nextflow-version  "
             "Default: %(default)s")
    hidden.add_argument(
        group, "--syntax-parser", default=default_syntax_parser, choices=["v1", "v2"],
        help="Nextflow syntax parser version.  Default: %(default)s")
    hidden.add_argument(
        group, "--labels", metavar="LABEL[,LABEL...]",
        help="Optional. Comma-separated labels to assign to the run.")
    hidden.add_argument(
        group, "--tw", default="tw",
        help="Path to the TW executable. Use this if (annoyingly) PyCharm uv doesn't respect PATH changes.  "
             "Default: %(default)s")


def build_tw_launch_command(args: argparse.Namespace, workspace: str, params_file: str, run_name: str,
                            output_dir: str) -> List[str]:
    """Build the `tw launch` command line from the options added by add_tw_launch_arguments.

    Note that --pre-run and --config are deliberately never taken from the user: they would take priority over the
    Nextflow config in the compute environment, which is where lineage, mail and retry settings are kept."""
    # Go get the config file from the compute environment, if any.
    # Reproduces the functionality of the web launcher, which always specifies it.
    # `tw launch` currently does not, but an issue has been filed here:
    # https://github.com/seqeralabs/tower-cli/issues/762
    (compute_env, config_file) = get_tw_compute(args, workspace, output_dir)
    command = [
        args.tw,
        "launch",
        "--workspace=" + workspace,
        "--params-file=" + params_file,
        "--name=" + run_name,
        "--compute-env=" + compute_env,
        # Seqera lists a run's outputs from the launch configuration's outputDir, not from params.outdir
        "--output-dir=" + output_dir,
    ]
    optional_flags = [
        ("--revision", args.revision),
        ("--commit-id", args.commit_id),
        ("--profile", args.profile),
        ("--work-dir", args.work_dir),
        ("--workspace-secrets", args.workspace_secrets),
        ("--nextflow-version", args.nextflow_version),
        ("--syntax-parser", args.syntax_parser),
        ("--labels", args.labels),
        ("--config", config_file),
    ]
    command.extend(f"{flag}={value}" for flag, value in optional_flags if value)
    command.append(args.pipeline)
    return command


def run_tw_launch(command: List[str], args: argparse.Namespace) -> None:
    """Print the command if requested, and run it unless this is a dry run."""
    if args.verbose or args.dry_run:
        print(" ".join(command))
    if not args.dry_run:
        subprocess.run(command, check=True)


def list_compute_envs(args: argparse.Namespace, workspace: str) -> List[dict[str, Any]]:
    """List the compute environments in a workspace."""
    command = [args.tw, "--output=json", "compute-envs", "list", "--workspace=" + workspace]
    if args.verbose:
        print(" ".join(command))
    result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
    compute_envs = json.loads(result.stdout).get("computeEnvs", [])
    if not compute_envs:
        raise ValueError(f"No compute environments found in workspace '{workspace}'")
    return compute_envs


def view_compute_env(args: argparse.Namespace, compute_env: str, workspace: str) -> dict[str, Any]:
    """List the compute environment information."""
    command = [args.tw, "--output=json", "compute-envs", "view", "--name=" + compute_env, "--workspace=" + workspace]
    if args.verbose:
        print(" ".join(command))
    try:
        result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
    except subprocess.CalledProcessError as e:
        raise ValueError(
            f"Could not view compute environment '{compute_env}' in workspace '{workspace}'.  "
            f"Check that it exists, or use --compute-env to choose another.") from e
    compute_env_info = json.loads(result.stdout)
    if not isinstance(compute_env_info, dict):
        raise ValueError(
            f"expected a JSON object for compute environment '{compute_env}', found {type(compute_env_info).__name__}")
    return compute_env_info


def find_primary_compute_env_name(compute_envs: List[dict[str, Any]], workspace: str) -> str:
    """Return the name of the compute environment with "primary" set to true."""
    for compute_env in compute_envs:
        if compute_env.get("primary"):
            return compute_env["name"]
    raise ValueError(f"No primary compute environment found in workspace '{workspace}'")


def get_compute_env_suffix(args: argparse.Namespace, workspace: str) -> str:
    """Return the compute environment suffix for the given workspace."""
    if workspace in _compute_env_suffixes_by_workspace:
        return _compute_env_suffixes_by_workspace[workspace]

    compute_envs = list_compute_envs(args, workspace)
    compute_env_primary = find_primary_compute_env_name(compute_envs, workspace)

    for prefix in COMPUTE_ENV_PREFIXES.values():
        if compute_env_primary.startswith(prefix + "_"):
            compute_env_suffix = compute_env_primary[len(prefix) + 1:]
            _compute_env_suffixes_by_workspace[workspace] = compute_env_suffix
            return compute_env_suffix

    raise ValueError(
        f"Primary compute environment '{compute_env_primary}' does not start with a known prefix ({', '.join(COMPUTE_ENV_PREFIXES.values())})")


def write_tw_config(args: argparse.Namespace, compute_env: str, workspace: str) -> Optional[str]:
    config_key = (workspace, compute_env)

    if config_key in _nextflow_config_files_by_workspace_and_compute_env:
        return _nextflow_config_files_by_workspace_and_compute_env[config_key]

    compute_env_info = view_compute_env(args, compute_env, workspace)
    nextflow_config = compute_env_info.get("config", {}).get("nextflowConfig")

    if nextflow_config is None:
        config_file = None
    else:
        (config_fd, config_file) = tempfile.mkstemp(suffix=".config", prefix=compute_env_info["name"] + '.', text=True)
        with os.fdopen(config_fd, "w") as f:
            f.write(nextflow_config)
        if args.verbose:
            print("Wrote compute environment config to " + config_file)

    _nextflow_config_files_by_workspace_and_compute_env[config_key] = config_file
    return config_file


def get_tw_compute(args: argparse.Namespace, workspace: str, output_dir: str) -> Tuple[str, Optional[str]]:
    """Return the compute environment name and config file to use for `tw launch`."""
    backend = path_util.storage_backend(output_dir)
    compute_env_prefix = COMPUTE_ENV_PREFIXES[backend]

    if args.compute_env in COMPUTE_ENV_PREFIXES.values() and args.compute_env != compute_env_prefix:
        raise ValueError(
            f"--compute-env {args.compute_env} cannot be used with {backend.label} outputs ('{output_dir}'); "
            f"use {compute_env_prefix} or omit --compute-env")

    if args.dry_run:
        compute_env = args.compute_env if args.compute_env else compute_env_prefix
        if compute_env in COMPUTE_ENV_PREFIXES.values():
            compute_env = f"{compute_env_prefix}_<suffix>"
        return compute_env, f'{compute_env}.tmp.config'

    if args.compute_env and args.compute_env != compute_env_prefix:
        compute_env = args.compute_env
    else:
        compute_env_suffix = get_compute_env_suffix(args, workspace)
        compute_env = f"{compute_env_prefix}_{compute_env_suffix}"

    config_file = write_tw_config(args, compute_env, workspace)
    return compute_env, config_file
