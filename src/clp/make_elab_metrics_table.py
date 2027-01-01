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
"""Write a tab-separated table of ELAB metrics to stdout, one row per cell_selection directory, for one or
more library directories in GCS or on a local filesystem.

Cell selection directories are <libraryDir>/*/cbrb/*/cell_selection/*.
"""
import argparse
import csv
import sys
from typing import Dict, List

from util import path_util
from util.errors import ClpUserError, run_main

COLUMNS = ["library", "nuclei", "reads_per_umi", "median_umis", "ambient_peak", "cell_selection"]
METRICS_SUFFIX = ".cell_selection_assignments_summary.txt"
METRICS_COLUMNS = {
    "nuclei": "n_STAMPs",
    "reads_per_umi": "medianReadsPerUMI",
    "median_umis": "UMIs_STAMPs_median",
    "ambient_peak": "UMIs_ambient",
}


def library_name(library_dir: str) -> str:
    properties_path = path_util.join(library_dir, "properties.yaml")
    if not path_util.is_file(properties_path):
        raise ClpUserError(f"'{library_dir}' is not a library directory: it has no properties.yaml")
    properties = path_util.load_yaml(properties_path)
    for key in ("experimentDate", "library"):
        if key not in properties:
            raise ClpUserError(
                f"'{library_dir}' is not a library directory: '{key}' not found in its properties.yaml")
    return f"{properties['experimentDate']}_{properties['library']}"


def find_cell_selection_dirs(library_dir: str) -> List[str]:
    """Return the sorted <libraryDir>/*/cbrb/*/cell_selection/* directories that contain a properties.yaml."""
    dirs = set()
    for path in path_util.glob(library_dir, "*/cbrb/*/cell_selection/*/properties.yaml"):
        parent_dir = path_util.parent_dir(path)
        dirs.add(parent_dir.rstrip("/") + "/")
    return sorted(dirs)


def read_metrics(cell_selection_dir: str) -> Dict[str, str]:
    """Load the single data row of <library>.readQualityMetrics.txt in the cell selection directory."""
    metrics_paths = path_util.glob(cell_selection_dir, f"*{METRICS_SUFFIX}")
    if len(metrics_paths) != 1:
        raise ValueError(f"expected exactly one *{METRICS_SUFFIX} in '{cell_selection_dir}', "
                        f"found {len(metrics_paths)}")
    reader = csv.DictReader(path_util.read_text(metrics_paths[0]).splitlines(), delimiter="\t")
    missing = [col for col in METRICS_COLUMNS.values() if col not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"'{metrics_paths[0]}' is missing column(s): {', '.join(missing)}")
    rows = list(reader)
    if len(rows) != 1:
        raise ValueError(f"expected exactly one data row in '{metrics_paths[0]}', found {len(rows)}")
    return rows[0]


def make_rows(library_dir: str) -> List[Dict[str, str]]:
    library = library_name(library_dir)
    rows = []
    for cell_selection_dir in find_cell_selection_dirs(library_dir):
        properties = path_util.load_yaml(path_util.join(cell_selection_dir, "properties.yaml"))
        if "cell_selection_label" not in properties:
            raise ValueError(f"'cell_selection_label' not found in properties.yaml of '{cell_selection_dir}'")
        metrics = read_metrics(cell_selection_dir)
        row = {"library": library, "cell_selection": properties["cell_selection_label"]}
        row.update({column: metrics[source] for column, source in METRICS_COLUMNS.items()})
        rows.append(row)
    return rows


def write_table(library_dirs: List[str]) -> int:
    """Write the table for the library directories to stdout, and return the exit code."""
    writer = csv.DictWriter(sys.stdout, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n")
    writer.writeheader()
    for library_dir in library_dirs:
        writer.writerows(make_rows(library_dir))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("library_dirs", nargs="+", metavar="LIBRARY_DIR",
                        help="Library directory")
    args = parser.parse_args(argv)
    return run_main(lambda: write_table(args.library_dirs))


if __name__ == "__main__":
    sys.exit(main())
