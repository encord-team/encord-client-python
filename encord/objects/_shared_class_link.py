"""How an ontology node records that it is a shared class, and how a lone shared class node gets ids.

A node added from a shared class carries ``isGlobal: true`` and the shared class's ``schemaFeatureUuid``. The platform
also sets ``schemaFeatureUuid`` on classes local to one ontology, so it only marks a shared class together with
``isGlobal``.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional
from uuid import UUID


def shared_class_id_from_dict(d: Dict[str, Any]) -> Optional[UUID]:
    """The shared class a node links to, or ``None`` for a class local to its ontology."""
    shared_class_id = d.get("schemaFeatureUuid")
    if d.get("isGlobal") and shared_class_id:
        return UUID(str(shared_class_id))
    return None


def add_shared_class_link(ret: Dict[str, Any], shared_class_id: Optional[UUID]) -> None:
    """Write the link to a shared class into a node's dict. A local class gets no link fields."""
    if shared_class_id is not None:
        ret["isGlobal"] = True
        ret["schemaFeatureUuid"] = str(shared_class_id)


def with_legacy_ids(node: Dict[str, Any], uid: int) -> Dict[str, Any]:
    """A copy of a shared class node with its legacy dotted ids set under ``uid``.

    These ids only mean something inside one ontology, so the ontology owns them: any id the node already carries is
    replaced. The platform leaves them empty on a shared class.
    """
    ret = copy.deepcopy(node)
    ret["id"] = str(uid)
    _set_attribute_ids(ret.get("attributes") or [], ret["id"])
    return ret


def _set_attribute_ids(attributes: List[Dict[str, Any]], parent_id: str) -> None:
    for attribute_index, attribute in enumerate(attributes, start=1):
        attribute["id"] = f"{parent_id}.{attribute_index}"
        for option_index, option in enumerate(attribute.get("options") or [], start=1):
            option["id"] = f"{attribute['id']}.{option_index}"
            # A nestable option holds further attributes under the same key.
            _set_attribute_ids(option.get("options") or [], option["id"])
