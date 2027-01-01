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
"""Look up pipeline runs and their tasks with `tw runs`."""
import argparse
import json
import tarfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, FrozenSet, Iterable, Iterator, List, Optional, Self

from util import path_util
from util.tw_util import run_tw, run_tw_json

# Run statuses of a run that may still be using its work directory.  UNKNOWN is when Seqera lost contact with the run,
# which may still be running.  The other statuses are SUCCEEDED, FAILED and CANCELLED.
ACTIVE_RUN_STATUSES = frozenset({"SUBMITTED", "RUNNING", "UNKNOWN"})

_PAGE_SIZE = 100
_DUMP_TASKS_JSON = "workflow-tasks.json"


def parse_tw_datetime(value: str) -> datetime:
    """Parse a timestamp from `tw` JSON output, e.g. 2021-11-15T14:59:36Z.  One without a time zone is taken as UTC."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass(frozen=True)
class TwRun:
    """A pipeline run, as listed by `tw runs list` or described by `tw runs dump`.

    work_dir is the run work directory, under which Nextflow makes a task directory for each task.  It may be
    shared by many runs, e.g. gs://bucket/work, or used by this run alone, e.g. gs://bucket/work/5J9pBnWd6uoC3w.

    session_id is the Nextflow session, shared by a run and every resume of it.  resume is False for the first run
    of a session, True for a resume, and None if `tw` did not say.

    labels are the names of the run's labels, e.g. {"cleaned"}, only from list_runs() and list_session_runs().  A
    resource label, e.g. owner=jdoe, is left out."""
    id: str
    run_name: str
    status: str
    submit: Optional[datetime]
    work_dir: Optional[str]
    session_id: Optional[str]
    resume: Optional[bool]
    labels: FrozenSet[str] = field(default=frozenset())

    @classmethod
    def from_json(cls, workflow: Dict[str, Any], labels: Optional[List[Dict[str, Any]]] = None) -> Self:
        """Make a run from `tw` JSON: a workflow, and the labels listed with it by `tw runs list --labels`."""
        submit = workflow.get("submit")
        return cls(
            id=workflow["id"],
            run_name=workflow.get("runName", ""),
            status=workflow.get("status", ""),
            submit=parse_tw_datetime(submit) if submit else None,
            work_dir=workflow.get("workDir"),
            session_id=workflow.get("sessionId"),
            resume=workflow.get("resume"),
            labels=frozenset(label["name"] for label in labels or [] if not label.get("resource")),
        )

    def describe(self) -> str:
        return f"run {self.id} {self.run_name} ({self.status}, submitted {self.submit})"

    @property
    def is_active(self) -> bool:
        """Return True if the run may still be using its work directory."""
        return self.status in ACTIVE_RUN_STATUSES


@dataclass(frozen=True)
class TwTask:
    """A task of a pipeline run, as described by `tw runs dump`.

    task_dir is the task directory, which `tw` calls the task's workdir: a run work directory, then the task's hash
    split after 2 hex digits, e.g. gs://bucket/work/38/2d0f03566d485112b53f082c477338.  hash is the short form,
    e.g. 38/2d0f03.  A cached task's task_dir is the one made by the earlier run of the session it was cached from,
    which is under that run's work directory.  A task that never started has no task_dir."""
    task_id: int
    name: str
    status: str
    hash: str
    task_dir: Optional[str]

    @classmethod
    def from_json(cls, task: Dict[str, Any]) -> Self:
        return cls(
            task_id=task["taskId"],
            name=task.get("name") or task.get("process", ""),
            status=task.get("status", ""),
            hash=task.get("hash", ""),
            task_dir=task.get("workdir"),
        )


def list_runs(
        args: argparse.Namespace,
        workspace: str,
        earliest: datetime,
        latest: Optional[datetime],
) -> List[TwRun]:
    """List the runs in a workspace submitted at or after earliest, and before latest if given, oldest first.
    The datetimes must have time zones."""
    # The server filters on dates only, in the browser's time zone, so ask it for an extra day on each side and filter
    # exactly here.  https://docs.seqera.io/platform-cloud/monitoring/overview
    search = f"after:{earliest.astimezone(timezone.utc).date() - timedelta(days=1)}"
    if latest:
        search += f" before:{latest.astimezone(timezone.utc).date() + timedelta(days=1)}"
    return sorted_by_submit(
        run
        for run in _list_runs(args, workspace, search)
        if run.submit and earliest <= run.submit and (latest is None or run.submit < latest)
    )


def list_session_runs(args: argparse.Namespace, workspace: str, session_id: str) -> List[TwRun]:
    """List all the runs of a Nextflow session in a workspace, whenever they were submitted, oldest first."""
    return sorted_by_submit(
        run
        for run in _list_runs(args, workspace, f"sessionId:{session_id}")
        if run.session_id == session_id
    )


def sorted_by_submit(runs: Iterable[TwRun]) -> List[TwRun]:
    """Sort runs oldest first.  Runs with no submit time come first."""
    return sorted(runs, key=lambda run: run.submit or datetime.min.replace(tzinfo=timezone.utc))


def _list_runs(args: argparse.Namespace, workspace: str, search: str) -> List[TwRun]:
    """List the runs in a workspace that match a search, e.g. 'sessionId:<id>', with their labels, reading every
    page.  A run listed again, e.g. moved onto the next page by a run submitted while paging, is only returned once."""
    tw_args = ["runs", "list", "--workspace=" + workspace, "--filter=" + search, "--labels"]
    runs_by_id: Dict[str, TwRun] = {}
    for element in _read_pages(args, tw_args, lambda output: output.get("workflows") or []):
        run = TwRun.from_json(element["workflow"], element.get("labels"))
        runs_by_id.setdefault(run.id, run)
    return list(runs_by_id.values())


def _read_pages(args: argparse.Namespace, tw_args: List[str], items: Callable[[Any], List[Any]]) -> Iterator[Any]:
    """Run a `tw` command that takes --max and --offset for every page, and yield the items of each page.  items
    returns the items in the parsed output of one page."""
    offset = 0
    while True:
        page = items(run_tw_json(args, tw_args + [f"--max={_PAGE_SIZE}", f"--offset={offset}"]))
        yield from page
        if len(page) < _PAGE_SIZE:
            return
        offset += _PAGE_SIZE


def dump_run_tasks(args: argparse.Namespace, workspace: str, run_id: str) -> List[TwTask]:
    """Return all the tasks of a run, from `tw runs dump`.

    The dump is used because, unlike `tw runs view tasks` before `tw` had its workdir column, it includes each task's
    work directory.  See list_run_tasks()."""
    with path_util.temp_dir(prefix="tw_runs_dump.") as temp_dir:
        dump_file = path_util.join(temp_dir, run_id + ".tar.gz")
        run_tw(args, ["runs", "dump", "-i", run_id, "--workspace=" + workspace, "--output=" + dump_file, "--silent"])
        with tarfile.open(dump_file) as tar:
            tasks = _load_tar_json(tar, _DUMP_TASKS_JSON)
    return [TwTask.from_json(task) for task in tasks]


def list_run_tasks(args: argparse.Namespace, workspace: str, run_id: str) -> List[TwTask]:
    """Return all the tasks of a run, with their work directories, from `tw runs view tasks`, reading every page.

    Requires a `tw` with the workdir column of `tw runs view tasks --columns`.  Without it, `tw` fails."""
    tw_args = ["runs", "view", "-i", run_id, "--workspace=" + workspace, "tasks", "--columns=hash,workdir"]
    return [TwTask.from_json(task) for task in _read_pages(args, tw_args, lambda output: output or [])]


def _load_tar_json(tar: tarfile.TarFile, name: str) -> Any:
    """Parse a JSON file in a tar.  Raises KeyError if the tar has no such file."""
    member = tar.extractfile(name)
    if member is None:
        raise ValueError(f"{name} in the tar is not a regular file")
    with member:
        return json.load(member)


def append_run_label(args: argparse.Namespace, workspace: str, run_id: str, label: str) -> None:
    """Add a label to a run, keeping its other labels, and create the label in the workspace if it is new."""
    # Without --operations=append, `tw runs labels` replaces all the run's labels with the given ones.
    run_tw(args, ["runs", "labels", "-i", run_id, "--workspace=" + workspace, "--operations=append", label])
