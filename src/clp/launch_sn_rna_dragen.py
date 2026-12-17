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
"""Launch a single-nucleus RNA-seq (snRNA) workflow cascade for each library in a DRAGEN run folder in Seqera cloud.
"""
import argparse
import copy
import sys
from typing import Any, Dict, List, Optional, Tuple

import util.path_util as path_util
from clp.launch_sn_rna import LaunchSnRna
from manifest.constants import FASTQ_READ1, FASTQ_READ2
from manifest.manifest_keys import libraries, libraryDefaults, SnRnaDragenManifestKey, library, experimentDate, rgsm
from manifest.util.manifest_util import YamlManifestUtil
from util import misc_util
from util.argparse_util import LaunchSnRnaError, path_type

_FASTQ_LIST_COLUMNS = ["RGSM", "Read1File", "Read2File"]  # We don't care about columns "RGID", "RGLB", "Lane"


class LaunchSnRnaDragen(LaunchSnRna):
    manifest_key_class = SnRnaDragenManifestKey
    prog_description = __doc__

    def __init__(self) -> None:
        super().__init__()
        self.fastq_list_path: str = ""
        self.run_folder: str = ""

    def build_parser(self) -> argparse.ArgumentParser:
        parser = super().build_parser()
        parser.add_argument(
            "--run-folder", type=path_type, metavar="PATH", required=True,
            help="Path to the Dragen run folder.")
        return parser

    def load_launch_state(self, args: argparse.Namespace) -> None:
        super().load_launch_state(args)
        self.run_folder = args.run_folder.rstrip("/")
        self.fastq_list_path = f"{self.run_folder}/Reports/fastq_list.csv"

        self.manifests = YamlManifestUtil.apply_defaults(self.manifest, libraryDefaults, libraries)
        if args.output_dir and len(self.manifests) > 1:
            raise LaunchSnRnaError(
                f"--output-dir cannot be used with multiple libraries ({len(self.manifests)} found in manifest), "
                "because they would all write to the same output directory.")
        # Libraries with the same run name would write to the same default output directory.
        # This can't be detected by checking for pre-existing output, because the directory
        # doesn't exist until a launched workflow starts writing to it.
        seen_run_names = set()
        for manifest in self.manifests:
            if 'experimentDate' not in manifest or 'library' not in manifest:
                continue  # Missing required keys are reported by manifest validation.
            run_name = self.getRunName(manifest)
            if run_name in seen_run_names:
                raise LaunchSnRnaError(
                    f"Multiple libraries have the same experimentDate and library ('{run_name}'), "
                    "so they would write to the same output directory.")
            seen_run_names.add(run_name)
        # These statements just needed to satisfy manifest validation.
        self.manifest[libraries.name] = copy.deepcopy(self.manifests)
        self.manifest.pop(libraryDefaults.name, None)

        # Get each library's manifest ready for converting into nextflow manifest
        fastqDict = self.load_fastq_list()
        for manifest in self.manifests:
            if rgsm.name not in manifest:
                lstRgsm = [manifest[experimentDate.name] + '_' + manifest[library.name]]
            else:
                lstRgsm = misc_util.force_list(manifest[rgsm.name])
                del manifest[rgsm.name]
            fastq_entries = []
            for manifest_rgsm in lstRgsm:
                if manifest_rgsm not in fastqDict:
                    raise LaunchSnRnaError(
                        f"rgsm '{manifest_rgsm}' not found in '{self.fastq_list_path}'")
                fastq_entries.extend(fastqDict[manifest_rgsm])
            manifest[FASTQ_READ1] = [f"{self.run_folder}/{read1}" for read1, _read2 in fastq_entries]
            manifest[FASTQ_READ2] = [f"{self.run_folder}/{read2}" for _read1, read2 in fastq_entries]

    def get_manifest_label(self, manifest: Dict[str, Any]) -> str:
        """Dragen launches one manifest per library, so name the library."""
        return manifest.get(library.name, "")

    def load_fastq_list(self) -> Dict[str, List[Tuple[str, str]]]:
        """Load Reports/fastq_list.csv from the run folder, grouped by RGSM,
        with Read1File/Read2File reduced to just the filename."""
        rows = path_util.load_csv_rows(self.fastq_list_path, required_columns=_FASTQ_LIST_COLUMNS)
        result: Dict[str, List[Tuple[str, str]]] = {}
        for row in rows:
            read1 = row["Read1File"].rsplit("/", 1)[-1]
            read2 = row["Read2File"].rsplit("/", 1)[-1]
            result.setdefault(row["RGSM"], []).append((read1, read2))
        return result


def main(argv: Optional[List[str]] = None) -> int:
    try:
        return LaunchSnRnaDragen().main(argv)
    except LaunchSnRnaError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
