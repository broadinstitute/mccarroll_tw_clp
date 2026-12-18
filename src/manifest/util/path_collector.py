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
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from manifest.enums import YamlSchemaElementType
from manifest.util.prop_manifest_util import YamlPropManifestUtil
from manifest.util.schema_element import YamlSchemaElement
from manifest.util.validator import YamlValidator


def collect_paths(manifest_map: Mapping[str, Any],
                  elements: Iterable[YamlSchemaElement],
                  path_to_here: Optional[List[str]] = None) -> List[Tuple[str, str]]:
    """Return (location, path) for every value of a PATH-typed element in a manifest, e.g.
    ('libraries/vcf', 'gs://bucket/x.vcf').

    Walks the manifest the way YamlValidator does: DICT elements are recursed into, whether the value is
    a dict or a list of dicts, and values of list_allowed elements may be a scalar or a list.  Call this
    after validation: unknown keys and malformed shapes are skipped here, not reported.

    An element named "*" describes every key that has no element of its own.  YamlValidator lets such keys
    through without validating them, so we check them here too.

    :param manifest_map: loaded yaml
    :param elements: definitions of what is expected in this map, e.g. SnRnaManifestKey.root_elements()
    :param path_to_here: parent elements, for reporting. Nearest parent is the first item in the list,
        as in YamlValidator.validate.
    :return: (location, path) pairs, in manifest order.  location is the yaml key path joined with "/"
    """
    if path_to_here is None:
        path_to_here = []
    element_map: Dict[str, YamlSchemaElement] = {element.name: element for element in elements}
    wildcard = element_map.get("*")
    found: List[Tuple[str, str]] = []
    for key, value in manifest_map.items():
        element = element_map.get(key, wildcard)
        if element is None:
            continue
        if element.tyype == YamlSchemaElementType.PATH:
            location = YamlValidator.key_with_path(key, path_to_here)
            found.extend((location, str(v)) for v in YamlPropManifestUtil.force_list(value))
        elif element.tyype == YamlSchemaElementType.DICT:
            nested_path = [key] + path_to_here
            for child_map in YamlPropManifestUtil.force_list(value):
                if isinstance(child_map, dict):
                    found.extend(collect_paths(child_map, element.children, nested_path))
    return found
