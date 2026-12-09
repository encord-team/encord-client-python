"""Wire shapes of the shared class routes.

Identifiers are ``*_id`` in Python and ``uuid`` on the wire.
"""

from __future__ import annotations

from datetime import datetime
from enum import auto
from typing import Any, Dict, Optional
from uuid import UUID

from encord.orm.analytics import CamelStrEnum
from encord.orm.base_dto import BaseDTO, wire_field


class SharedClassType(CamelStrEnum):
    """Whether a shared class is an object or a classification.

    **Values:**

    - **OBJECT:** An object class, such as a bounding box or polygon.
    - **CLASSIFICATION:** A classification.
    - **UNKNOWN:** A type this SDK version does not recognize.
    """

    OBJECT = auto()
    CLASSIFICATION = auto()

    UNKNOWN = "_UNKNOWN_"

    @classmethod
    def _missing_(cls, value: Any) -> SharedClassType:
        """Return UNKNOWN for any type added to the platform after this SDK version."""
        return cls.UNKNOWN


class SharedClass(BaseDTO):
    """A shared class as the platform returns it.

    ``node`` is the class as an ontology node, linked to the shared class through ``isGlobal`` and
    ``schemaFeatureUuid``. Its ``id`` fields are left empty: an ontology assigns them when the class is added.
    """

    id: UUID = wire_field("uuid")
    name: str
    feature_type: SharedClassType
    description: Optional[str] = None
    is_required: bool
    is_archived: bool
    created_at: datetime
    node: Dict[str, Any]


class CreateSharedClassPayload(BaseDTO):
    """Body of a request to create a shared class from an ontology object or classification node."""

    feature_type: SharedClassType
    node: Dict[str, Any]


class ListSharedClassesParams(BaseDTO):
    """Query parameters for listing shared classes. A parameter left as ``None`` is not sent."""

    search: Optional[str] = None
    feature_type: Optional[SharedClassType] = None
    include_archived: bool = False
    page_size: Optional[int] = None
    page_token: Optional[str] = None
