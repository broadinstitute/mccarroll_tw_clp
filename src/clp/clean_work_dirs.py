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
"""Clean the Nextflow work directories of the Seqera cloud runs."""
import argparse
import getpass
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from typing import Dict, List, Optional, Tuple

import yaml

import util.path_util as path_util
from util import project_metadata_util, tw_util
from util.argparse_util import HiddenArguments, datetime_type
from util.errors import ClpUserError, run_main
from util.path_util import StorageBackend
from util.project_metadata_util import PROJECT_METADATA_DEFAULTS, ProjectMetadata
from util.tw_runs_util import (
    TwRun,
    TwTask,
    append_run_label,
    dump_run_tasks,
    list_run_tasks,
    list_runs,
    list_session_runs,
    sorted_by_submit,
)

_MODULE_DOC = __doc__

CLEANED_FILE_NAME = "cleaned_task_dir.yaml"
PENDING_FILE_NAME = "cleaned_task_dir.pending.yaml"
_CLEANING_FILE_NAMES = (CLEANED_FILE_NAME, PENDING_FILE_NAME)
FUSION_METRICS_FILE_NAME = ".fusion/metrics.jsonl.gz"
CLEANED_LABEL = "cleaned"
LIST_TASKS_WITH_WORKDIR_COLUMN = False # Waiting on https://github.com/seqeralabs/tower-cli/pull/769
DEFAULT_EARLIEST_DAYS_AGO = 45
DEFAULT_LATEST_DAYS_AGO = 30
PROJECT_METADATA_STORAGE_BACKEND = StorageBackend.GCS

# The end of a task directory: the first 2 hex digits of the task's hash, then the other 30, then from Nextflow 26.11
# maybe an attempt number, e.g. 38/2d0f03566d485112b53f082c477338-2.  Group 1 is the hash.  The attempt number is
# added here:
#  - https://github.com/nextflow-io/nextflow/blob/v26.11.0-edge/modules/nextflow/src/main/groovy/nextflow/processor/DefaultTaskCacheStrategy.groovy#L117
_TASK_DIR_RE = re.compile(r"/([0-9a-f]{2}/[0-9a-f]{30})(?:-[0-9]+)?/?$")


def midnight_days_ago(days: int, today: date) -> datetime:
    """Return local midnight at the start of the day the given number of days before today."""
    return datetime.combine(today - timedelta(days=days), time()).astimezone()


def tasks_root(task_dir: str) -> str:
    """Return the directory a task directory was made in: the run work directory, or the bucketDir for a task run in
    the cloud by a run on the cluster, e.g. /work of /work/38/2d0f03566d485112b53f082c477338."""
    match = _TASK_DIR_RE.search(task_dir)
    if not match:
        raise ValueError(f"'{task_dir}' is not a task directory")
    return task_dir[:match.start()]


def is_task_log(file_name: str) -> bool:
    """Return True for a file that `nextflow clean -keep-logs` keeps, or a file that Fusion tags as metadata.
    """
    # `fusion.tags` currently tags `[.command.*|.exitcode|.fusion.*]` as metadata:
    #  - https://docs.seqera.io/nextflow/reference/config/fusion#fusiontags
    return file_name.startswith((".command.", ".fusion.")) or file_name == ".exitcode"


def is_kept(task_dir: str, path: str) -> bool:
    """Return True for a file in a task directory that is never removed."""
    name = path_util.basename(path)
    # Fusion task metrics may be useful for future troubleshooting.
    # Keeping for now, but we may remove them later if they are not useful.
    # - https://docs.seqera.io/fusion/troubleshooting/fusion-task-metrics
    return (
            is_task_log(name)
            or path == path_util.join(task_dir, FUSION_METRICS_FILE_NAME)
            or (path_util.parent_dir(path) == task_dir and name in _CLEANING_FILE_NAMES)
    )


class TaskOutcome(StrEnum):
    CLEANED = "cleaned"
    WOULD_CLEAN = "would be cleaned"
    FINISHED = "finished an interrupted cleaning"
    WOULD_FINISH = "would finish an interrupted cleaning"
    ALREADY_CLEANED = "already cleaned"
    NOT_FOUND = "not found"
    NO_TASK_DIR = "never started"
    SKIPPED = "skipped"
    ROOT_NOT_FOUND = "in a directory not found"


_DRY_RUN_OUTCOMES = {TaskOutcome.CLEANED: TaskOutcome.WOULD_CLEAN, TaskOutcome.FINISHED: TaskOutcome.WOULD_FINISH}
_REMOVING_OUTCOMES = frozenset(_DRY_RUN_OUTCOMES) | frozenset(_DRY_RUN_OUTCOMES.values())


@dataclass(frozen=True)
class TaskDirFiles:
    """A task directory, and the files written by this at the top of it."""
    task_dir: str

    @property
    def cleaned(self) -> str:
        return path_util.join(self.task_dir, CLEANED_FILE_NAME)

    @property
    def pending(self) -> str:
        return path_util.join(self.task_dir, PENDING_FILE_NAME)


@dataclass
class TaskResult:
    task: TwTask
    outcome: TaskOutcome
    removed: List[str] = field(default_factory=list)
    message: str = ""


class CleanWorkDirs:
    """Cleans the task directories of the Seqera runs submitted in a time window, a session at a time."""

    prog_description = _MODULE_DOC

    def build_parser(self) -> argparse.ArgumentParser:
        today = date.today()
        default_earliest = midnight_days_ago(DEFAULT_EARLIEST_DAYS_AGO, today)
        default_latest = midnight_days_ago(DEFAULT_LATEST_DAYS_AGO, today)
        parser = argparse.ArgumentParser(description=self.prog_description)
        hidden = HiddenArguments()
        hidden.add_help_full_argument(parser)
        parser.add_argument(
            "--earliest",
            type=datetime_type,
            default=default_earliest,
            metavar="DATETIME",
            help="Clean runs submitted at or after this date, or date and time, e.g. 2026-01-31 or 2026-01-31T13:45, "
                 "in the local time zone unless one is given.  "
                 f"Default: midnight {DEFAULT_EARLIEST_DAYS_AGO} days ago, {default_earliest.date()}",
        )
        parser.add_argument(
            "--latest",
            type=datetime_type,
            default=default_latest,
            metavar="DATETIME",
            help="Clean runs submitted before this date, or date and time, in the same format as --earliest.  "
                 "A run resumed at or after it is not cleaned.  "
                 f"Default: midnight {DEFAULT_LATEST_DAYS_AGO} days ago, {default_latest.date()}",
        )
        project_metadata_util.add_project_argument(parser, default_help="the runs in the workspaces of all projects.")
        project_metadata_util.add_project_metadata_argument(
            parser,
            default=PROJECT_METADATA_DEFAULTS[PROJECT_METADATA_STORAGE_BACKEND],
        )
        tw_util.add_verbose_argument(parser)
        tw_util.add_dry_run_argument(
            parser,
            help="Don't remove anything.  Only list the task directories that would be cleaned.",
        )
        tw_util.add_tw_executable_argument(hidden, parser.add_argument_group("tw options"))
        return parser

    def parse_args(self, argv: Optional[List[str]] = None) -> argparse.Namespace:
        parser = self.build_parser()
        args = parser.parse_args(argv)
        if args.earliest >= args.latest:
            parser.error(f"--earliest {args.earliest} must be before --latest {args.latest}")
        return args

    @staticmethod
    def get_workspaces(args: argparse.Namespace) -> List[str]:
        """Return the workspaces to clean."""
        project_metadata = ProjectMetadata.from_yaml(args.project_metadata, PROJECT_METADATA_STORAGE_BACKEND)
        if args.project:
            return [project_metadata.tower_workspace(args.project)]
        workspaces = project_metadata.tower_workspaces()
        if not workspaces:
            raise ClpUserError(
                f"No project has a 'tower_workspace' in the project metadata '{args.project_metadata}'",
            )
        return workspaces

    @staticmethod
    def find_session_runs(
            args: argparse.Namespace,
            workspace: str,
            session_id: str,
            listed: List[TwRun],
    ) -> List[TwRun]:
        """Return all the runs of a session, given the runs listed from --earliest until now that are in it."""

        # If the oldest listed run is not a --resume, the listed runs are all of them.
        if listed[0].resume is False:
            return listed
        # If the oldest listed run is a --resume, list the runs of the session from the beginning.
        runs_by_id = {run.id: run for run in list_session_runs(args, workspace, session_id) + listed}
        return sorted_by_submit(runs_by_id.values())

    @staticmethod
    def why_skip_session(session_runs: List[TwRun], latest: datetime) -> Optional[str]:
        """Return a reason why a session is skip cleaning, or None."""
        if all(CLEANED_LABEL in run.labels for run in session_runs):
            return f"every run already has the label '{CLEANED_LABEL}'"
        for run in session_runs:
            if run.is_active:
                return f"{run.describe()} may still be running"
            if run.submit is None:
                return f"{run.describe()} has no submit time"
            if run.submit >= latest:
                return f"{run.describe()} was submitted at or after --latest"
        return None

    @staticmethod
    def check_task_dir(task: TwTask, task_dir: str) -> Optional[str]:
        """Return why a task's directory must not be cleaned, or None if it may be."""
        # Ensure the directory is a task directory named for the task's hash.
        match = _TASK_DIR_RE.search(task_dir)
        if not match or not task.hash or not match.group(1).startswith(task.hash):
            return f"'{task_dir}' is not the task directory of a task with hash '{task.hash}'"
        # Ensure neither the directory nor its hash prefix directory, e.g. 38, is a symbolic link.
        root = tasks_root(task_dir)
        if path_util.has_symlink_between(root, task_dir):
            return f"'{task_dir}' is, or is under, a symbolic link in '{root}'"
        return None

    @staticmethod
    def describe_cleaning(workspace: str, run: TwRun, task: TwTask, removed: List[str]) -> str:
        """Return the YAML of the cleaned_task_dir.pending.yaml written before a task directory is cleaned."""
        cleaning = {
            "started": datetime.now().astimezone().isoformat(timespec="seconds"),
            "user": getpass.getuser(),
            "workspace": workspace,
            "sessionId": run.session_id,
            "runId": run.id,
            "runName": run.run_name,
            "taskId": task.task_id,
            "taskName": task.name,
            "removed": removed,
        }
        return yaml.safe_dump(cleaning, default_flow_style=False, sort_keys=False, allow_unicode=True)

    @staticmethod
    def read_removed(path: str) -> List[str]:
        """Return the files listed under 'removed' as written by describe_cleaning()."""
        cleaning = yaml.safe_load(path_util.read_text(path))
        if not isinstance(cleaning, dict):
            raise ValueError(f"expected a yaml mapping at '{path}', found {type(cleaning).__name__}")
        removed = cleaning.get("removed")
        if not isinstance(removed, list):
            raise ValueError(f"expected a list under 'removed' at '{path}', found {type(removed).__name__}")
        for file in removed:
            if not isinstance(file, str):
                raise ValueError(f"expected a file name under 'removed' at '{path}', found {type(file).__name__}")
        return removed

    @staticmethod
    def check_removed_file(task_dir: str, file: str) -> Optional[str]:
        """Return why a file must not be removed from task_dir, or None if it may be.  file is relative to task_dir.
        """
        task_dir = path_util.normpath(task_dir)
        path = path_util.normpath(path_util.join(task_dir, file))
        # Ensure the file is inside the task directory, not outside it, e.g. ../x
        if path == task_dir or not path_util.is_parent_child(task_dir, path):
            return f"'{path}' is not inside the task directory"
        # Ensure the file is not under a symbolic link to a directory, e.g. link/x
        if path_util.has_symlink_between(task_dir, path_util.parent_dir(path)):
            return f"'{path}' is under a symbolic link"
        # Ensure the file is not any other kept file.
        if is_kept(task_dir, path):
            return "it is a file that should be kept"
        return None

    @staticmethod
    def check_files_to_remove(task_dir: str, files: List[str]) -> None:
        """Raise ValueError if any file must not be removed from task_dir. """
        for file in files:
            reason = CleanWorkDirs.check_removed_file(task_dir, file)
            if reason:
                raise ValueError(f"Not removing '{file}' from task directory '{task_dir}': {reason}")

    @staticmethod
    def list_files_to_remove(task_dir: str) -> List[str]:
        """Return the files in a task directory to remove, relative to it: all but those kept."""
        return [
            path_util.relpath(file, task_dir)
            for file in path_util.list_files_recursive(task_dir)
            if not is_kept(task_dir, file)
        ]

    @staticmethod
    def remove_files(files: TaskDirFiles, removed: List[str]) -> None:
        """Actually remove the files in a task directory, delete empty directories,
        and rename the pending file to the cleaned file.
        """
        for file in removed:
            # The same path check_removed_file() checked, e.g. not link/../x, which the OS would resolve through link.
            path = path_util.normpath(path_util.join(files.task_dir, file))
            path_util.delete_file(path, missing_ok=True)
        #
        path_util.delete_empty_dirs(files.task_dir)
        path_util.rename_file(files.pending, files.cleaned)

    def clean_task(
            self,
            args: argparse.Namespace,
            workspace: str,
            run: TwRun,
            task: TwTask,
            dirs_found: Dict[str, bool],
    ) -> TaskResult:
        """Leave the task logs, the Fusion metrics, and a cleaned_task_dir.yaml, remove everything else."""
        if not task.task_dir:
            return TaskResult(task, TaskOutcome.NO_TASK_DIR)

        # Check and clean only the normalized paths.
        task_dir = path_util.normpath(task.task_dir).rstrip("/")

        # Check if there's a reason not to clean this task directory.
        reason = self.check_task_dir(task, task_dir)
        if reason:
            return TaskResult(task, TaskOutcome.SKIPPED, message=reason)

        # Distinguish removed task directories from those that cannot be found.
        # For example a bucketDir on gs:// without access does not end up labeled as cleaned.
        root = tasks_root(task_dir)
        if not self.is_dir_found(dirs_found, root):
            return TaskResult(task, TaskOutcome.ROOT_NOT_FOUND, message=root)

        files = TaskDirFiles(task_dir)
        if path_util.exists(files.cleaned):
            # There's a rare case we left behind the pending file too on gs://. Just in case, try to remove it.
            if not args.dry_run:
                path_util.delete_file(files.pending, missing_ok=True)
            return TaskResult(task, TaskOutcome.ALREADY_CLEANED)
        if not path_util.is_dir(files.task_dir):
            return TaskResult(task, TaskOutcome.NOT_FOUND)

        # Did we start cleaning this task directory before, but not finish?
        finishing = path_util.exists(files.pending)
        removed = self.read_removed(files.pending) if finishing else self.list_files_to_remove(files.task_dir)

        # Review the files to remove, in case something changed since they were listed in the pending file.
        self.check_files_to_remove(files.task_dir, removed)

        # Figure out if we're finishing an interrupted cleaning, or starting a new one.
        outcome = TaskOutcome.FINISHED if finishing else TaskOutcome.CLEANED
        if args.dry_run:
            return TaskResult(task, _DRY_RUN_OUTCOMES[outcome], removed)

        # Write the pending file before removing anything, so if interrupted we can finish the cleaning later.
        if not finishing:
            path_util.write_text(files.pending, self.describe_cleaning(workspace, run, task, removed))

        # Clean up.
        self.remove_files(files, removed)
        return TaskResult(task, outcome, removed)

    @staticmethod
    def print_task_result(args: argparse.Namespace, result: TaskResult) -> None:
        task_dir = result.task.task_dir
        if result.outcome == TaskOutcome.SKIPPED:
            print(f"  Task {result.task.task_id} {result.outcome}: {result.message}", file=sys.stderr)
        elif result.outcome in _REMOVING_OUTCOMES and (args.verbose or args.dry_run):
            print(f"  {result.outcome.capitalize()}, {len(result.removed)} file(s): {task_dir}")
            if args.verbose:
                for removed in result.removed:
                    print(f"    {removed}")
        elif args.verbose:
            print(f"  {result.outcome.capitalize()}: {task_dir or result.task.name}")

    @staticmethod
    def is_dir_found(dirs_found: Dict[str, bool], dir_path: str) -> bool:
        """Return True if a directory is found, looking each one up only once.
        dirs_found holds those already looked up in the workspace, e.g. a work directory shared by all its sessions.
        Not found may also mean not readable, for example a gs:// path without access."""
        if dir_path not in dirs_found:
            dirs_found[dir_path] = path_util.is_dir(dir_path)
        return dirs_found[dir_path]

    @staticmethod
    def find_work_dir(runs: List[TwRun]) -> Optional[str]:
        """Return the one work directory shared by the runs of a session, or None if there is a problem."""
        # normpath("") is ".", so a missing work directory is kept as "".
        work_dirs = list(dict.fromkeys(
            path_util.normpath(run.work_dir).rstrip("/") if run.work_dir else "" for run in runs
        ))
        if len(work_dirs) > 1:
            print(
                f"  Failed: the runs of the session have different work directories:\n  - {'\n  - '.join(work_dirs)}",
                file=sys.stderr,
            )
            return None
        if not work_dirs[0]:
            print("  Failed: the runs of the session have no work directory", file=sys.stderr)
            return None
        return work_dirs[0]

    @staticmethod
    def read_tasks(args: argparse.Namespace, workspace: str, run: TwRun) -> List[TwTask]:
        """Return all the tasks of a run, with their task directories.  See LIST_TASKS_WITH_WORKDIR_COLUMN.
        Raises CalledProcessError if `tw` fails."""
        # A run that never started has no tasks, and `tw runs dump` fails on it because it has no Nextflow log.
        if run.start is None:
            return []
        if not LIST_TASKS_WITH_WORKDIR_COLUMN:
            return dump_run_tasks(args, workspace, run.id)
        return list_run_tasks(args, workspace, run.id)

    def clean_tasks(
            self,
            args: argparse.Namespace,
            workspace: str,
            session_runs: List[TwRun],
            dirs_found: Dict[str, bool],
    ) -> Tuple[List[TaskResult], List[TwRun]]:
        """Clean the task directory of each task of a session's runs, oldest run first, printing each result.
        Return the task results, and the runs whose tasks could not be read."""
        task_results = []
        unread_runs = []
        seen_task_dirs = set()
        for run in session_runs:
            try:
                tasks = self.read_tasks(args, workspace, run)
            except subprocess.CalledProcessError:
                # `tw` has already printed why, e.g. Unable to get Google storage blob: gs://bucket/work/nf-<id>.log
                print(f"  Failed to read the tasks of {run.describe()}", file=sys.stderr)
                unread_runs.append(run)
                continue
            for task in tasks:
                # A task directory is listed again by each later run that cached it.  Clean it once, as a task of the
                # earliest run that lists it, which is usually the run that made it.
                if task.task_dir and task.task_dir in seen_task_dirs:
                    continue
                seen_task_dirs.add(task.task_dir)
                result = self.clean_task(args, workspace, run, task, dirs_found)
                self.print_task_result(args, result)
                task_results.append(result)
        return task_results, unread_runs

    def clean_session(
            self,
            args: argparse.Namespace,
            workspace: str,
            session_id: str,
            listed: List[TwRun],
            dirs_found: Dict[str, bool],
    ) -> bool:
        """Clean the task directories of all the runs of a session, unless it is recent.
        listed are the runs in the session listed from --earliest until now.
        dirs_found holds the directories already looked up in the workspace.
        Return False only if the runs do not share one work directory.
        A skipped task, a missing directory, or a run whose tasks cannot be read leaves the session unlabeled."""
        session_runs = self.find_session_runs(args, workspace, session_id, listed)
        print(f"Session {session_id}")
        for run in session_runs:
            print(f"  - {run.describe()}")
        reason = self.why_skip_session(session_runs, args.latest)
        if reason:
            print(f"  Skipped: {reason}")
            return True
        work_dir = self.find_work_dir(session_runs)
        if work_dir is None:
            return False
        if not self.is_dir_found(dirs_found, work_dir):
            # Skip manually removed, or an unmounted path.
            print(f"  Skipped: work directory not found: '{work_dir}'")
            return True
        task_results, unread_runs = self.clean_tasks(args, workspace, session_runs, dirs_found)
        counts = Counter(result.outcome for result in task_results)
        removed = sum(len(result.removed) for result in task_results)
        summary = ", ".join(f"{count} {outcome}" for outcome, count in sorted(counts.items()))
        removed_verb = "would be removed" if args.dry_run else "removed"
        if task_results:
            print(f"  {len(task_results)} task(s): {summary}; {removed} file(s) {removed_verb}")
        else:
            print(f"  No tasks: {self.why_no_tasks(session_runs, unread_runs)}")
        missing_roots = dict.fromkeys(r.message for r in task_results if r.outcome == TaskOutcome.ROOT_NOT_FOUND)
        for root in missing_roots:
            print(f"  Not labeled '{CLEANED_LABEL}': directory of task directories not found: '{root}'")
        for run in unread_runs:
            print(f"  Not labeled '{CLEANED_LABEL}': tasks not read: {run.describe()}")
        if TaskOutcome.SKIPPED in counts:
            print(f"  Not labeled '{CLEANED_LABEL}' because of the problems above")
        if not missing_roots and not unread_runs and TaskOutcome.SKIPPED not in counts:
            self.label_cleaned(args, workspace, session_runs)
        return True

    @staticmethod
    def why_no_tasks(session_runs: List[TwRun], unread_runs: List[TwRun]) -> str:
        """Return why a session's runs listed no tasks."""
        never_started = [run for run in session_runs if run.start is None]
        # The rest started and were read, but listed no tasks, e.g. a run that failed before submitting any.
        had_no_tasks = [run for run in session_runs if run not in never_started and run not in unread_runs]
        reasons = []
        if never_started:
            reasons.append(f"{len(never_started)} run(s) never started")
        if unread_runs:
            reasons.append(f"tasks of {len(unread_runs)} run(s) not read")
        if had_no_tasks:
            reasons.append(f"{len(had_no_tasks)} run(s) had no tasks")
        return ", ".join(reasons)

    @staticmethod
    def label_cleaned(args: argparse.Namespace, workspace: str, session_runs: List[TwRun]) -> None:
        """Add the label 'cleaned' to each run of a cleaned session that does not have it yet."""
        unlabeled = [run for run in session_runs if CLEANED_LABEL not in run.labels]
        if args.dry_run:
            print(f"  Would label {len(unlabeled)} run(s) '{CLEANED_LABEL}'")
            return
        for run in unlabeled:
            append_run_label(args, workspace, run.id, CLEANED_LABEL)
        print(f"  Labeled {len(unlabeled)} run(s) '{CLEANED_LABEL}'")

    def clean_workspace(self, args: argparse.Namespace, workspace: str) -> bool:
        """Clean the sessions of the runs in a workspace submitted in the window.  Return False if anything failed."""
        print(f"Workspace {workspace}")
        # Runs submitted after the window are listed too, to find the sessions that they resumed.
        # list_runs() only returns runs with a submit time.
        runs = list_runs(args, workspace, args.earliest, None)
        in_window = [run for run in runs if run.submit < args.latest]
        ok = True
        for run in in_window:
            if not run.session_id:
                print(f"Error: {run.describe()} has no session ID, so it is not cleaned", file=sys.stderr)
                ok = False
        session_ids = list(dict.fromkeys(run.session_id for run in in_window if run.session_id))
        print(f"{len(in_window)} run(s) submitted in the window, in {len(session_ids)} session(s)")
        dirs_found: Dict[str, bool] = {}
        for session_id in session_ids:
            session_runs = [run for run in runs if run.session_id == session_id]
            ok = self.clean_session(args, workspace, session_id, session_runs, dirs_found) and ok
        return ok

    def main(self, argv: Optional[List[str]] = None) -> int:
        args = self.parse_args(argv)
        workspaces = self.get_workspaces(args)
        print(
            f"Cleaning the work directories of runs submitted from {args.earliest} to {args.latest}"
            + (" (dry run)" if args.dry_run else ""),
        )
        ok = True
        for workspace in workspaces:
            ok = self.clean_workspace(args, workspace) and ok
        return 0 if ok else 1


def main(argv: Optional[List[str]] = None) -> int:
    return run_main(lambda: CleanWorkDirs().main(argv))


if __name__ == "__main__":
    sys.exit(main())
