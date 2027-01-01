#!/usr/bin/env python3
# MIT License
#
# Copyright 2027 Broad Institute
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
"""Secrets such as TOWER_ACCESS_TOKEN and GITHUB_TOKEN, from the environment or else from the Nextflow secrets
store that `nextflow secrets set` writes.

The store is found and checked the way Nextflow's LocalSecretsProvider does:
https://github.com/nextflow-io/nextflow/blob/v26.10.9/modules/nextflow/src/main/groovy/nextflow/secret/LocalSecretsProvider.groovy
"""
import functools
import json
import os
import stat
from typing import Optional

from util.errors import ClpUserError

# Nextflow refuses a secrets store with any other permissions.
_STORE_PERMISSIONS = 0o600


def secrets_store_path() -> str:
    """Return the path of the Nextflow secrets store: NXF_SECRETS_FILE, either absolute or relative to NXF_HOME,
    or else $NXF_HOME/secrets/store.json, where NXF_HOME defaults to ~/.nextflow."""
    nxf_home = os.environ.get("NXF_HOME") or os.path.expanduser("~/.nextflow")
    # os.path.join() returns an absolute NXF_SECRETS_FILE as it is
    return os.path.join(nxf_home, os.environ.get("NXF_SECRETS_FILE") or "secrets/store.json")


@functools.cache
def get_secret(name: str) -> Optional[str]:
    """Return the secret from the environment variable of the same name, or else from the Nextflow secrets store,
    or None if neither has it."""
    value = os.environ.get(name)
    if value:
        return value
    path = secrets_store_path()
    if not os.path.exists(path):
        return None
    if stat.S_IMODE(os.stat(path).st_mode) != _STORE_PERMISSIONS:
        raise ClpUserError(
            f"the Nextflow secrets store '{path}' must be readable and writable only by its owner")
    with open(path) as f:
        secrets = json.load(f)
    return next((secret["value"] for secret in secrets if secret.get("name") == name), None)


def require_secret(name: str) -> str:
    """Return the secret as get_secret() does, or raise if neither the environment nor the store has it."""
    value = get_secret(name)
    if not value:
        raise ClpUserError(
            f"{name} is not set, and is not in the Nextflow secrets store '{secrets_store_path()}'.  "
            f"Set it, or run: nextflow secrets set {name} <value>")
    return value
