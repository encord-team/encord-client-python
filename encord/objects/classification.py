"""---
title: "Objects - Classification"
slug: "sdk-ref-objects-classification"
hidden: false
metadata:
  title: "Objects - Classification"
  description: "Encord SDK Objects - Classification."
category: "64e481b57b6027003f20aaa0"
---
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Type
from uuid import UUID

from encord.common.enum import StringEnum
from encord.objects._shared_class_link import add_shared_class_link, shared_class_id_from_dict
from encord.objects.attributes import (
    Attribute,
    AttributeType,
    _add_attribute,
    attribute_from_dict,
    attributes_to_list_dict,
)
from encord.objects.ontology_element import OntologyElement


class OntologyClassificationLevel(StringEnum):
    """Enumeration representing the hierarchical level of a classification
    within an ontology.

    Attributes:
        GLOBAL (OntologyClassificationLevel): Indicates a global, whole-image
            classification that applies to the entire data unit rather than
            to a specific object or region.
    """

    GLOBAL = "global"


@dataclass
class Classification(OntologyElement):
    """Represents a whole-image classification as part of an Ontology structure.

    This class encapsulates an image-level classification that describes the
    entire data unit rather than individual labeled objects. Each classification
    wraps a single `Attribute` (or multiple, if applicable) that defines metadata
    or semantic context for the image, such as scene type, lighting condition,
    or general content category.

    Attributes:
        uid (int): Deprecated. Please use `feature_node_hash` instead.
        feature_node_hash (str): Unique hash value identifying the feature node
            in the ontology tree corresponding to this classification.
        attributes (List[Attribute]): List of `Attribute` instances that define
            the semantic meaning or properties associated with the classification.
        _level (OntologyClassificationLevel | None): The hierarchical level of
            this classification (for example: `GLOBAL`). Optional: defaults to None.
        shared_class_id (UUID | None): The shared class this classification comes
            from, or None if it belongs to this ontology only.

    Example:
    ```
        >>> classification = Classification(
        ...     uid=1,
        ...     feature_node_hash="abc123",
        ...     attributes=[Attribute(name="Scene Type", value="Indoor")],
        ...     level=OntologyClassificationLevel.GLOBAL,
        ... )
    ```
    """

    uid: int
    feature_node_hash: str
    attributes: List[Attribute]
    _level: OntologyClassificationLevel | None = None
    shared_class_id: Optional[UUID] = None
    """The shared class this classification comes from, or ``None`` if it belongs to this ontology only.
    Unrelated to :attr:`is_global`, which is about the classification's level.
    See :meth:`encord.objects.ontology_structure.OntologyStructure.add_shared_class`."""

    @property
    def title(self) -> str:
        """Returns the title of the classification, which is the name of the first attribute.

        Returns:
            str: The title of the classification.
        """
        return self.attributes[0].name

    @property
    def level(self) -> OntologyClassificationLevel | None:
        """Get the level of the classification.

        Returns:
            OntologyClassificationLevel | None: The level of the classification.
        """
        return self._level

    @property
    def children(self) -> Sequence[OntologyElement]:
        """Returns the attributes of the classification as children elements.

        Returns:
            Sequence[OntologyElement]: The attributes of the classification.
        """
        return self.attributes

    @property
    def is_global(self) -> bool:
        """Check if the classification is global.

        Returns:
            bool: True if the classification level is global, False otherwise.
        """
        return self.level == OntologyClassificationLevel.GLOBAL

    def create_instance(self, range_only: bool = False) -> ClassificationInstance:
        """Create a ClassificationInstance to be used with a label row.

        Returns:
            ClassificationInstance: An instance of ClassificationInstance.
        """
        return ClassificationInstance(self, range_only=range_only)

    @classmethod
    def from_dict(cls, d: dict) -> Classification:
        """Create a Classification instance from a dictionary.

        Args:
            d (dict): A dictionary containing classification information.

        Returns:
            Classification: An instance of Classification.
        """
        attributes_ret: List[Attribute] = [attribute_from_dict(attribute_dict) for attribute_dict in d["attributes"]]
        level = OntologyClassificationLevel.from_string(str(d.get("level")))

        return Classification(
            uid=int(d["id"]),
            feature_node_hash=d["featureNodeHash"],
            attributes=attributes_ret,
            _level=level,
            shared_class_id=shared_class_id_from_dict(d),
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert the Classification instance to a dictionary.

        Returns:
            Dict[str, Any]: A dictionary representation of the classification.

        Raises:
            ValueError: If the classification does not have any attributes.
        """
        ret: Dict[str, Any] = {
            "id": str(self.uid),
            "featureNodeHash": self.feature_node_hash,
        }

        if self.level is not None:
            ret["level"] = self.level.value
        if attributes_list := attributes_to_list_dict(self.attributes):
            ret["attributes"] = attributes_list
        else:
            raise ValueError(f"Classification {str(self.uid)} requires attribute before use")
        add_shared_class_link(ret, self.shared_class_id)

        return ret

    def add_attribute(
        self,
        cls: Type[AttributeType],
        name: str,
        local_uid: Optional[int] = None,
        feature_node_hash: Optional[str] = None,
        required: bool = False,
    ) -> AttributeType:
        """Adds an attribute to the classification.

        Args:
            cls (Type[AttributeType]): The attribute type, one of `RadioAttribute`, `ChecklistAttribute`, `TextAttribute`.
            name (str): The user-visible name of the attribute.
            local_uid (Optional[int]): Integer identifier of the attribute. Normally auto-generated; omit this unless
                                       the aim is to create an exact clone of an existing ontology.
            feature_node_hash (Optional[str]): Global identifier of the attribute. Normally auto-generated; omit this
                                               unless the aim is to create an exact clone of an existing ontology.
            required (bool): Whether the label editor would mark this attribute as 'required'.

        Returns:
            AttributeType: The created attribute that can be further specified with Options, where appropriate.

        Raises:
            ValueError: If the classification already has an attribute assigned.
        """
        if self.attributes:
            raise ValueError("Classification should have exactly one root attribute")
        return _add_attribute(self.attributes, cls, name, [self.uid], local_uid, feature_node_hash, required)

    def __hash__(self):
        return hash(self.feature_node_hash)


from encord.objects.classification_instance import ClassificationInstance
