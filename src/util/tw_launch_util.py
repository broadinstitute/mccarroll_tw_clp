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
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import yaml

from util import path_util
from util.argparse_util import HiddenArguments, path_type
from util.errors import LaunchSnRnaError
from util.path_util import StorageBackend

# Seqera run name validation.
# Based on:
#  - https://github.com/nextflow-io/nextflow/blob/v26.10.8/modules/nf-cli-v1/src/main/groovy/nextflow/cli/CmdRun.groovy#L68
#  - https://github.com/nextflow-io/nextflow/blob/v26.10.8/modules/nf-cli-v1/src/main/groovy/nextflow/cli/CmdRun.groovy#L552-L555
_TW_RUN_NAME_MAX_LENGTH = 80
_TW_RUN_NAME_RE = re.compile(r"[A-Za-z](?:[A-Za-z0-9]|[-_](?=[A-Za-z0-9])){0,79}")
# Nextflow also rejects this name, which refers to the last run
_TW_RUN_NAME_RESERVED = "last"
_TW_RUN_NAME_INVALID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_TW_RUN_NAME_SEPARATORS_RE = re.compile(r"([-_])[-_]+")

COMPUTE_ENV_PREFIXES = {
    StorageBackend.GCS: "Google_Batch_Compute",
    StorageBackend.LOCAL: "UGER_Compute",
}

TOWER_ACCESS_TOKEN_ENV = "TOWER_ACCESS_TOKEN"
_warned_missing_tower_access_token = False

_compute_env_suffixes_by_workspace: dict[str, str] = {}
_nextflow_config_files_by_workspace_and_compute_env: dict[Tuple[str, str], Optional[str]] = {}


def add_tw_launch_arguments(
        parser: argparse.ArgumentParser,
        hidden: HiddenArguments,
        default_pipeline: Optional[str],
        default_revision: Optional[str],
        default_nextflow_version: str = "26.10",
        default_syntax_parser: str = "v2",
        default_workspace_secrets: str = "SENDGRID_API_KEY",
) -> None:
    """Add the options that control how the workflow is launched with `tw launch`.

    --verbose and --dry-run are shown by --help, since the functions here read them.  The other options are needed
    by few users, so they are hidden from --help and only shown by --help-full.

    With no default_pipeline, --pipeline is not added, and the caller must add an argument with dest "pipeline".
    With no default_revision, `tw` runs the pipeline's default branch."""
    parser.add_argument("--verbose", "-v", action="count", default=0,
                        help="Print more details.  Repeat for even more, e.g. -vv.")
    parser.add_argument("--dry-run", action="store_true", default=False, help="Don't actually run the workflow")
    group = parser.add_argument_group("tw launch options")
    if default_pipeline:
        hidden.add_argument(
            group, "--pipeline", default=default_pipeline,
            help="Nextflow pipeline to invoke: a GitHub URL, or the name of a pipeline in the workspace Launchpad.  "
                 "Default: %(default)s")
    revision_default_help = "%(default)s" if default_revision else "the pipeline's default branch"
    hidden.add_argument(
        group, "--revision", "-r", default=default_revision, metavar="REVISION",
        help=f"Git branch or tag of the pipeline to run.  Default: {revision_default_help}")
    hidden.add_argument(
        group, "--commit-id", metavar="COMMIT",
        help="Optional. Pin the pipeline to this git commit hash, e.g. to reproduce an earlier run.")
    hidden.add_argument(
        group, "--profile", metavar="PROFILE[,PROFILE...]",
        help="Optional. Comma-separated Nextflow config profile names to apply.")
    hidden.add_argument(
        group, "--compute-env", metavar="NAME",
        help="Optional. Full name of an existing compute environment.  "
             "Also accepts a prefix match of Google_Batch_Compute or UGER_Compute.  "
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
        group, "--pull-latest", action="store_true", default=False,
        help="Pull the latest version of the pipeline from the repository, instead of a copy Seqera already has.")
    hidden.add_argument(
        group, "--entry-name", metavar="NAME",
        help="Optional. Name of the workflow entry point to run, instead of the unnamed workflow.")
    hidden.add_argument(
        group, "--head-job-cpus", type=int, metavar="CPUS",
        help="Optional. Number of CPUs for the Nextflow head job.")
    hidden.add_argument(
        group, "--head-job-memory", type=int, metavar="MB",
        help="Optional. Memory in megabytes for the Nextflow head job.")
    hidden.add_argument(
        group, "--stub-run", action="store_true", default=False,
        help="Run the processes' stub blocks instead of their scripts, to test the workflow.")
    hidden.add_argument(
        group, "--tw", default="tw",
        help="Path to the TW executable. Use this if (annoyingly) PyCharm uv doesn't respect PATH changes.  "
             "Default: %(default)s")


def tw_run_name(name: str) -> str:
    """Return name as a valid run name."""
    name = _TW_RUN_NAME_INVALID_RE.sub("_", name)
    name = _TW_RUN_NAME_SEPARATORS_RE.sub(r"\1", name)
    name = name.strip("-_")
    if not name[:1].isalpha() or name == _TW_RUN_NAME_RESERVED:
        name = 'x' + name
    return name[:_TW_RUN_NAME_MAX_LENGTH].rstrip("-_")


def tw_run_name_type(value: str) -> str:
    """A run name given by the user, which unlike a generated one is not changed, so it must already be valid."""
    if value == _TW_RUN_NAME_RESERVED:
        raise argparse.ArgumentTypeError(f"run name can't be '{_TW_RUN_NAME_RESERVED}'")
    if not _TW_RUN_NAME_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(
            f"invalid run name '{value}': use up to {_TW_RUN_NAME_MAX_LENGTH} letters, digits, - and _, "
            f"starting with a letter, with each - or _ followed by a letter or digit")
    return value


def write_params_yaml(params: Dict[str, Any], prefix: str, verbose: int) -> str:
    """Write the params to a local temp yaml file, named starting with prefix, for `tw launch --params-file`.
    Return the file's path."""
    (params_fd, params_yaml) = tempfile.mkstemp(suffix=".yaml", prefix=prefix + '.', text=True)
    with os.fdopen(params_fd, "w") as f:
        yaml.safe_dump(params, f, default_flow_style=False, sort_keys=False)
    if verbose:
        print("Wrote params to " + params_yaml)
    return params_yaml


def build_tw_launch_command(
        args: argparse.Namespace,
        workspace: str,
        params_file: Optional[str],
        run_name: Optional[str],
        output_dir: str,
        main_script: Optional[str] = None,
        schema_name: Optional[str] = None,
) -> List[str]:
    """Build the `tw launch` command line from the options added by add_tw_launch_arguments.

    With no params_file the pipeline runs with its default params, and with no run_name Seqera generates one.
    With no main_script the pipeline runs main.nf, and with no schema_name Seqera uses nextflow_schema.json, both at
    the root of the repository.

    Note that --pre-run and --config are deliberately never taken from the user: they would take priority over the
    Nextflow config in the compute environment, which is where lineage, mail and retry settings are kept."""
    # Go get the config file from the compute environment, if any.
    # Reproduces the functionality of the web launcher, which always specifies it.
    # `tw launch` currently does not, but an issue has been filed here:
    # https://github.com/seqeralabs/tower-cli/issues/762
    (compute_env, config_file) = get_tw_compute(args, workspace, output_dir)
    command = tw_command(args) + [
        "launch",
        "--workspace=" + workspace,
        "--compute-env=" + compute_env,
        # Seqera lists a run's outputs from the launch configuration's outputDir, not from params.outdir
        "--output-dir=" + output_dir,
    ]
    optional_flags = [
        ("--params-file", params_file),
        ("--name", run_name),
        ("--revision", args.revision),
        ("--commit-id", args.commit_id),
        ("--profile", args.profile),
        ("--work-dir", args.work_dir),
        ("--workspace-secrets", args.workspace_secrets),
        ("--nextflow-version", args.nextflow_version),
        ("--syntax-parser", args.syntax_parser),
        ("--labels", args.labels),
        ("--main-script", main_script),
        ("--schema-name", schema_name),
        ("--entry-name", args.entry_name),
        ("--head-job-cpus", args.head_job_cpus),
        ("--head-job-memory", args.head_job_memory),
        ("--config", config_file),
    ]
    command.extend(f"{flag}={value}" for flag, value in optional_flags if value)
    switches = [
        ("--pull-latest", args.pull_latest),
        ("--stub-run", args.stub_run),
    ]
    command.extend(flag for flag, value in switches if value)
    command.append(args.pipeline)
    return command


def check_tower_access_token(args: argparse.Namespace) -> None:
    """Require TOWER_ACCESS_TOKEN.  Only warn during a dry run."""
    global _warned_missing_tower_access_token
    if os.environ.get(TOWER_ACCESS_TOKEN_ENV):
        return
    if not args.dry_run:
        raise LaunchSnRnaError(
            f"{TOWER_ACCESS_TOKEN_ENV} is not set.")
    if not _warned_missing_tower_access_token:
        _warned_missing_tower_access_token = True
        print(f"Warning: {TOWER_ACCESS_TOKEN_ENV} is not set.  `tw` will fail without it.", file=sys.stderr)


def tw_command(args: argparse.Namespace) -> List[str]:
    """Return the start of a `tw` command line, asking `tw` to log its HTTP requests at -vv and above."""
    check_tower_access_token(args)
    command = [args.tw]
    if args.verbose >= 2:
        command.append("--verbose")
    return command


def run_tw_launch(command: List[str], args: argparse.Namespace) -> None:
    """Print the command if requested, and run it unless this is a dry run."""
    if args.verbose or args.dry_run:
        print(" ".join(command))
    if not args.dry_run:
        subprocess.run(command, check=True)


def list_compute_envs(args: argparse.Namespace, workspace: str) -> List[dict[str, Any]]:
    """List the compute environments in a workspace."""
    command = tw_command(args) + ["--output=json", "compute-envs", "list", "--workspace=" + workspace]
    if args.verbose:
        print(" ".join(command))
    result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
    compute_envs = json.loads(result.stdout).get("computeEnvs", [])
    if not compute_envs:
        raise ValueError(f"No compute environments found in workspace '{workspace}'")
    return compute_envs


def view_compute_env(args: argparse.Namespace, compute_env: str, workspace: str) -> dict[str, Any]:
    """List the compute environment information."""
    command = tw_command(args) + [
        "--output=json", "compute-envs", "view", "--name=" + compute_env, "--workspace=" + workspace]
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
        f"Primary compute environment '{compute_env_primary}' does not start with a known prefix "
        f"({', '.join(COMPUTE_ENV_PREFIXES.values())})")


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


def resolve_compute_env(compute_env: Optional[str], backend: StorageBackend, output_dir: str) -> Optional[str]:
    """Return the compute environment named by --compute-env, or None to use the output directory's prefix with the
    workspace's suffix.

    The start of a prefix in COMPUTE_ENV_PREFIXES, ignoring case, stands for that prefix, e.g. `google` or `uger`.
    Anything else, e.g. `oogle`, is passed on as the name of a compute environment."""
    if not compute_env:
        return None
    compute_env_prefix = COMPUTE_ENV_PREFIXES[backend]
    if compute_env_prefix.lower().startswith(compute_env.lower()):
        return None
    other_prefixes = [
        prefix for prefix in COMPUTE_ENV_PREFIXES.values() if prefix.lower().startswith(compute_env.lower())]
    if other_prefixes:
        raise LaunchSnRnaError(
            f"--compute-env {compute_env} ({', '.join(other_prefixes)}) cannot be used with {backend.label} outputs "
            f"('{output_dir}').  Use {compute_env_prefix} or omit --compute-env.")
    return compute_env


def get_tw_compute(args: argparse.Namespace, workspace: str, output_dir: str) -> Tuple[str, Optional[str]]:
    """Return the compute environment name and config file to use for `tw launch`."""
    backend = path_util.storage_backend(output_dir)
    compute_env_prefix = COMPUTE_ENV_PREFIXES[backend]
    compute_env = resolve_compute_env(args.compute_env, backend, output_dir)

    if args.dry_run:
        if not compute_env:
            compute_env = f"{compute_env_prefix}_<suffix>"
        return compute_env, f'{compute_env}.tmp.config'

    if not compute_env:
        compute_env_suffix = get_compute_env_suffix(args, workspace)
        compute_env = f"{compute_env_prefix}_{compute_env_suffix}"

    config_file = write_tw_config(args, compute_env, workspace)
    return compute_env, config_file
