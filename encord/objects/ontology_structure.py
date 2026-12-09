"""---
title: "Objects - Ontology Structure"
slug: "sdk-ref-objects-ont-structure"
hidden: false
metadata:
  title: "Objects - Ontology Structure"
  description: "Encord SDK Objects - Ontology Structure."
category: "64e481b57b6027003f20aaa0"
---
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple, Type, Union, cast
from uuid import uuid4

from encord.beta.visibility_conditions import (
    VisibilityCondition,
    add_visibility_conditions_to_dict,
    validate_visibility_conditions,
    visibility_conditions_from_dict,
)
from encord.exceptions import OntologyError
from encord.objects.classification import Classification, OntologyClassificationLevel
from encord.objects.common import Shape
from encord.objects.constants import AVAILABLE_COLORS
from encord.objects.ontology_element import (
    OntologyElement,
    OntologyElementT,
    OntologyNestedElement,
    _assert_singular_result_list,
    _get_element_by_hash,
)
from encord.objects.ontology_object import Object
from encord.objects.skeleton_template import SkeletonTemplate
from encord.objects.utils import checked_cast, does_type_match

if TYPE_CHECKING:
    from encord.metadata_schema import MetadataSchema
    from encord.shared_class import SharedClass


@dataclass
class OntologyStructure:
    objects: List[Object] = field(default_factory=list)
    classifications: List[Classification] = field(default_factory=list)
    skeleton_templates: Dict[str, SkeletonTemplate] = field(default_factory=dict)
    _visibility_conditions: Dict[str, List[VisibilityCondition]] = field(default_factory=dict, init=False, repr=False)
    """Each top-level feature's visibility conditions, by ``feature_node_hash``. A feature without an entry keeps the
    conditions stored on the platform when the ontology is saved. Conditions belong to the ontology, not the feature:
    the same shared class can have different conditions in each ontology it is in. Use
    :meth:`get_visibility_conditions` and :meth:`set_visibility_conditions`."""

    def get_child_by_hash(
        self,
        feature_node_hash: str,
        type_: Optional[Type[OntologyElementT]] = None,
    ) -> OntologyElementT:
        """Returns the first child node of this ontology tree node with the matching feature node hash. If there is
        more than one child with the same feature node hash in the ontology tree node, then the ontology would be in
        an invalid state. Throws if nothing is found or if the type is not matched.

        Args:
            feature_node_hash: The feature_node_hash of the child node to search for in the ontology.
            type_: The expected type of the item. If the found child does not match the type, an error will be thrown.

        Raises:
            OntologyError: If the item with the specified feature_node_hash is not found or if the type does not match.
        """
        for object_ in self.objects:
            if object_.feature_node_hash == feature_node_hash:
                return checked_cast(object_, type_)

            found_item = _get_element_by_hash(feature_node_hash, object_.attributes)
            if found_item is not None:
                return checked_cast(found_item, type_)

        for classification in self.classifications:
            if classification.feature_node_hash == feature_node_hash:
                return checked_cast(classification, type_)
            found_item = _get_element_by_hash(feature_node_hash, classification.attributes)
            if found_item is not None:
                return checked_cast(found_item, type_)

        raise OntologyError(f"Item not found: can't find an item with a hash {feature_node_hash} in the ontology.")

    def get_child_by_title(
        self,
        title: str,
        type_: Optional[Type[OntologyElementT]] = None,
    ) -> OntologyElementT:
        """Returns a child node of this ontology tree node with the matching title and matching type if specified. If more
        than one child in this Object have the same title, then an error will be thrown. If no item is found, an error
        will be thrown as well.

        Args:
            title: The exact title of the child node to search for in the ontology.
            type_: The expected type of the child node. Only a node that matches this type will be returned.

        Raises:
            OntologyError: If no child node with the specified title and type is found, or if multiple matches are found.
        """
        found_items = self.get_children_by_title(title, type_)
        _assert_singular_result_list(found_items, title, type_)
        return found_items[0]

    def get_children_by_title(
        self,
        title: str,
        type_: Optional[Type[OntologyElementT]] = None,
    ) -> List[OntologyElementT]:
        """Returns all the child nodes of this ontology tree node with the matching title and matching type if specified.
        Title in ontologies do not need to be unique, however, we recommend unique titles when creating ontologies.

        Args:
            title: The exact title of the child node to search for in the ontology.
            type_: The expected type of the item. Only nodes that match this type will be returned.

        Returns:
            List[OntologyElementT]: A list of child nodes with the matching title and type.
        """
        ret: List[OntologyElement] = []
        for object_ in self.objects:
            if object_.title == title and does_type_match(object_, type_):
                ret.append(object_)

            if type_ is None or issubclass(type_, OntologyNestedElement):
                found_items = object_.get_children_by_title(title, type_=type_)
                ret.extend(found_items)

        for classification in self.classifications:
            if classification.title == title and does_type_match(classification, type_):
                ret.append(classification)

            if type_ is None or issubclass(type_, OntologyNestedElement):
                found_items = classification.get_children_by_title(title, type_=type_)
                ret.extend(found_items)

        # type checks in the code above guarantee the type conformity of the return value
        # but there is no obvious way to tell that to mypy, so just casting here for now
        return cast(List[OntologyElementT], ret)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> OntologyStructure:
        """Create an OntologyStructure from a dictionary.

        Args:
            d: A JSON blob of an "ontology structure" (e.g. from Encord web app)

        Returns:
            OntologyStructure: The created OntologyStructure object.

        Raises:
            KeyError: If the dict is missing a required field.
        """
        objects_ret = [Object.from_dict(object_dict) for object_dict in d["objects"]]
        classifications_ret = [
            Classification.from_dict(classification_dict) for classification_dict in d["classifications"]
        ]
        skeleton_templates = [
            SkeletonTemplate.from_dict(skeleton_template_dict["template"])
            for skeleton_template_dict in d.get("skeleton_templates", [])
        ]
        dict_skeleton_templates = {template.name: template for template in skeleton_templates}
        visibility_conditions: Dict[str, List[VisibilityCondition]] = {}
        for feature_dict in [*d["objects"], *d["classifications"]]:
            conditions = visibility_conditions_from_dict(feature_dict)
            if conditions is not None:
                visibility_conditions[feature_dict["featureNodeHash"]] = conditions
        structure = OntologyStructure(
            objects=objects_ret, classifications=classifications_ret, skeleton_templates=dict_skeleton_templates
        )
        structure._visibility_conditions = visibility_conditions
        return structure

    def to_dict(self) -> Dict[str, List[Dict[str, Any]]]:
        """Convert the OntologyStructure to a dictionary.

        Returns:
            Dict[str, List[Dict[str, Any]]]: The dictionary representation of the ontology.
        """
        ret: Dict[str, List[Dict[str, Any]]] = dict()
        ontology_objects: List[Dict[str, Any]] = list()
        ret["objects"] = ontology_objects
        for ontology_object in self.objects:
            ontology_objects.append(self._feature_to_dict(ontology_object))

        ontology_classifications: List[Dict[str, Any]] = list()
        ret["classifications"] = ontology_classifications
        for ontology_classification in self.classifications:
            ontology_classifications.append(self._feature_to_dict(ontology_classification))
        skeleton_templates: List[Dict[str, Any]] = list()
        skeleton_templates = [{"template": template.to_dict()} for template in self.skeleton_templates.values()]
        ret["skeleton_templates"] = skeleton_templates
        return ret

    def _feature_to_dict(self, feature: Union[Object, Classification]) -> Dict[str, Any]:
        ret = feature.to_dict()
        add_visibility_conditions_to_dict(ret, self._visibility_conditions.get(feature.feature_node_hash))
        return ret

    def _top_level_feature_hash(self, feature: Union[Object, Classification]) -> str:
        if any(
            top_level.feature_node_hash == feature.feature_node_hash
            for top_level in [*self.objects, *self.classifications]
        ):
            return feature.feature_node_hash
        raise OntologyError(
            f"{type(feature).__name__} '{feature.feature_node_hash}' is not a top-level object or classification of this "
            "ontology. Only top-level features have visibility conditions."
        )

    def get_visibility_conditions(self, feature: Union[Object, Classification]) -> Optional[List[VisibilityCondition]]:
        """Get the visibility conditions of a top-level object or classification in this ontology.

        **Early access:** part of the ontology visibility conditions beta; it may change before general availability.

        A feature with visibility conditions shows in the label editor only on items whose metadata meets all of them,
        while the ontology's visibility conditions are switched on (see
        :meth:`encord.ontology.Ontology.set_visibility_conditions_enabled`). Conditions belong to the ontology: the same
        shared class can have different conditions in each ontology it is in.

        Args:
            feature: A top-level object or classification of this ontology.

        Returns:
            Optional[List[VisibilityCondition]]: A copy of the feature's conditions, or ``None`` if it has none.
            Change them with :meth:`set_visibility_conditions`.

        Raises:
            OntologyError: If ``feature`` is not a top-level object or classification of this ontology.
        """
        conditions = self._visibility_conditions.get(self._top_level_feature_hash(feature))
        return list(conditions) if conditions is not None else None

    def set_visibility_conditions(
        self, feature: Union[Object, Classification], conditions: Optional[Sequence[VisibilityCondition]]
    ) -> None:
        """Set the visibility conditions of a top-level object or classification in this ontology.

        **Early access:** part of the ontology visibility conditions beta; it may change before general availability.

        The change is kept when you call :meth:`encord.ontology.Ontology.save`.

        Example:
        ```
            >>> from encord.beta.visibility_conditions import VisibilityCondition
            >>> schema = user_client.metadata_schema()
            >>> box = ontology.structure.get_child_by_title("Box", type_=Object)
            >>> ontology.structure.set_visibility_conditions(
            ...     box, [VisibilityCondition.from_metadata_schema(schema, "task_type", ["kitting"])]
            ... )
            >>> ontology.save()
        ```

        Args:
            feature: A top-level object or classification of this ontology.
            conditions: The conditions, all of which an item's metadata must meet for the feature to show on it.
                ``[]`` removes the feature's conditions on save, so it shows on every item. ``None`` leaves the
                conditions stored on the platform unchanged on save.

        Raises:
            OntologyError: If ``feature`` is not a top-level object or classification of this ontology.
        """
        feature_node_hash = self._top_level_feature_hash(feature)
        if conditions is None:
            self._visibility_conditions.pop(feature_node_hash, None)
        else:
            self._visibility_conditions[feature_node_hash] = list(conditions)

    def validate_visibility_conditions(self, metadata_schema: Optional[MetadataSchema] = None) -> None:
        """Check the visibility conditions of every top-level object and classification before you save.

        **Early access:** part of the ontology visibility conditions beta; it may change before general availability.

        Checks that each condition has a supported operator and 1 to 256 values, that each feature has at most 32
        conditions, and that no field appears twice on one feature. With ``metadata_schema``, also checks that each
        field is an enum of the schema that isn't deleted, and that each value is one of the enum's values.

        All conditions are checked, including ones you haven't changed. The platform only checks the conditions you
        change when you save, so a condition on a metadata field deleted since it was added fails here but not on save.

        Args:
            metadata_schema: Your organization's metadata schema, from
                :meth:`encord.user_client.EncordUserClient.metadata_schema`. Leave out to skip the schema checks.

        Raises:
            OntologyError: Listing every invalid condition, by feature.
        """
        features: List[Tuple[str, Optional[List[VisibilityCondition]]]] = [
            (f"Object '{obj.name}'", self._visibility_conditions.get(obj.feature_node_hash)) for obj in self.objects
        ]
        features.extend(
            (
                f"Classification '{c.attributes[0].name if c.attributes else c.feature_node_hash}'",
                self._visibility_conditions.get(c.feature_node_hash),
            )
            for c in self.classifications
        )
        validate_visibility_conditions(features, metadata_schema)

    def add_object(
        self,
        name: str,
        shape: Shape,
        uid: Optional[int] = None,
        color: Optional[str] = None,
        feature_node_hash: Optional[str] = None,
    ) -> Object:
        """Adds an object class definition to the structure.

        Args:
            name: The user-visible name of the object.
            shape: The kind of object (bounding box, polygon, etc). See :py:class:`encord.objects.common.Shape` enum for possible values.
            uid: Integer identifier of the object. Normally auto-generated; omit this unless the aim is to create an exact clone of existing structure.
            color: The color of the object in the label editor. Normally auto-assigned, should be in '#1A2B3F' syntax.
            feature_node_hash: Global identifier of the object. Normally auto-generated; omit this unless the aim is to create an exact clone of existing structure.

        Returns:
            Object: The created object class that can be further customized with attributes.

        Raises:
            ValueError: If a duplicate uid or feature_node_hash is provided.
        """
        if uid is None:
            if self.objects:
                uid = max([obj.uid for obj in self.objects]) + 1
            else:
                uid = 1
        else:
            if any([obj.uid == uid for obj in self.objects]):
                raise ValueError(f"Duplicate uid '{uid}'")

        if color is None:
            color_index = 0
            if self.objects:
                try:
                    color_index = AVAILABLE_COLORS.index(self.objects[-1].color) + 1
                    if color_index >= len(AVAILABLE_COLORS):
                        color_index = 0
                except ValueError:
                    pass
            color = AVAILABLE_COLORS[color_index]

        if feature_node_hash is None:
            feature_node_hash = str(uuid4())[:8]

        if any([obj.feature_node_hash == feature_node_hash for obj in self.objects]):
            raise ValueError(f"Duplicate feature_node_hash '{feature_node_hash}'")

        obj = Object(uid=uid, name=name, color=color, shape=shape, feature_node_hash=feature_node_hash)
        self.objects.append(obj)
        return obj

    def add_classification(
        self,
        uid: Optional[int] = None,
        feature_node_hash: Optional[str] = None,
        level: Optional[OntologyClassificationLevel] = None,
    ) -> Classification:
        """Adds a classification definition to the ontology.

        Args:
            uid: Integer identifier of the object. Normally auto-generated; omit this unless the aim is to create an exact clone of existing structure.
            feature_node_hash: Global identifier of the object. Normally auto-generated; omit this unless the aim is to create an exact clone of existing structure.
            level: The level at which this classification applies. See :py:class:`encord.objects.classification.OntologyClassificationLevel` enum for possible values.

        Returns:
            Classification: The created classification node. Note that classification attribute should be further specified by calling its `add_attribute()` method.

        Raises:
            ValueError: If a duplicate uid or feature_node_hash is provided.
        """
        if uid is None:
            if self.classifications:
                uid = max([cls.uid for cls in self.classifications]) + 1
            else:
                uid = 1
        else:
            if any([cls.uid == uid for cls in self.classifications]):
                raise ValueError(f"Duplicate uid '{uid}'")

        if feature_node_hash is None:
            feature_node_hash = str(uuid4())[:8]

        if any([cls.feature_node_hash == feature_node_hash for cls in self.classifications]):
            raise ValueError(f"Duplicate feature_node_hash '{feature_node_hash}'")

        cls = Classification(uid=uid, feature_node_hash=feature_node_hash, attributes=list(), _level=level)
        self.classifications.append(cls)
        return cls

    def add_shared_class(self, shared_class: SharedClass) -> Union[Object, Classification]:
        """Adds a shared class to the ontology, linked to the shared class rather than copied.

        The added object or classification takes its definition from the shared class. In this ontology you can
        change only whether it is ``required`` and whether it is ``archived``; edit anything else on the shared class
        itself. Call :meth:`encord.ontology.Ontology.save` to keep the change.

        Save the ontology once with the shared class in it before you change ``required`` or ``archived``, on the
        class or on its attributes. A change made before that first save is dropped without an error.

        Args:
            shared_class: The shared class, from :meth:`encord.user_client.EncordUserClient.get_shared_class` or
                :meth:`encord.user_client.EncordUserClient.list_shared_classes`.

        Returns:
            Union[Object, Classification]: The added object or classification, per the shared class's
            ``feature_type``.

        Raises:
            ValueError: The shared class is archived or already in this ontology, or another class here has the same
                ``feature_node_hash``. The structure is left unchanged when this is raised.
            OntologyError: The shared class has a type this SDK version does not recognize.
        """
        if shared_class.is_archived:
            raise ValueError(
                f"Shared class '{shared_class.name}' ({shared_class.id}) is archived and cannot be added to an ontology"
            )
        elements: List[Union[Object, Classification]] = [*self.objects, *self.classifications]
        if any(element.shared_class_id == shared_class.id for element in elements):
            raise ValueError(f"Shared class '{shared_class.name}' ({shared_class.id}) is already in this ontology")

        siblings: Sequence[Union[Object, Classification]] = (
            self.objects if shared_class._element_type() is Object else self.classifications
        )
        element = shared_class._to_element(uid=max((sibling.uid for sibling in siblings), default=0) + 1)
        if any(sibling.feature_node_hash == element.feature_node_hash for sibling in siblings):
            raise ValueError(f"Duplicate feature_node_hash '{element.feature_node_hash}'")

        if isinstance(element, Object):
            self.objects.append(element)
        else:
            self.classifications.append(element)
        return element

    def add_skeleton_object(
        self,
        name: str,
        skeleton_template: SkeletonTemplate,
        color: Optional[str] = None,
        feature_node_hash: Optional[str] = None,
    ) -> Tuple[Object, SkeletonTemplate]:
        """Adds a skeleton object and its template as a linked pair.

        The object is minted first and the template reuses the object's ``feature_node_hash``.
        The two hashes must be equal for the skeleton to render in the label editor, which keys
        the object's template option (``skeleton_<objectHash>``) off the template's
        ``feature_node_hash``. Prefer this over calling ``add_object`` and ``add_skeleton_template``
        separately: it removes the need to manage feature hashes by hand.

        Args:
            name: The user-visible name of the skeleton object.
            skeleton_template: The SkeletonTemplate to link to the object.
            color: The color of the object in the label editor. Normally auto-assigned, should be in '#1A2B3F' syntax.
            feature_node_hash: Global identifier shared by the object and its template. Normally auto-generated; omit this unless the aim is to create an exact clone of existing structure.

        Returns:
            Tuple[Object, SkeletonTemplate]: The created skeleton object and its linked template,
                sharing one feature_node_hash. The template is the same instance that was passed in.

        Raises:
            ValueError: If a duplicate feature_node_hash is provided, or a skeleton template
                with the same name already exists. The structure is left unchanged when this is raised.
        """
        if skeleton_template.name in self.skeleton_templates:
            raise ValueError("Already a template with this name associated to this ontology")

        obj = self.add_object(name=name, shape=Shape.SKELETON, color=color, feature_node_hash=feature_node_hash)
        self.add_skeleton_template(skeleton_template, feature_node_hash=obj.feature_node_hash)
        return obj, skeleton_template

    def add_skeleton_template(
        self,
        skeleton_template: SkeletonTemplate,
        feature_node_hash: Optional[str] = None,
    ) -> None:
        """Adds a skeleton template to the ontology structure.

        Args:
            skeleton_template: The SkeletonTemplate object to be added.
            feature_node_hash: Global identifier of the skeleton template. Normally auto-generated; omit this unless the aim is to create an exact clone of existing structure.

        Raises:
            ValueError: If a skeleton template with the same name already exists in the ontology.
        """
        if feature_node_hash is None:
            feature_node_hash = str(uuid4())[:8]
        skeleton_template.feature_node_hash = feature_node_hash
        if skeleton_template.name in self.skeleton_templates:
            raise ValueError("Already a template with this name associated to this ontology")
        self.skeleton_templates[skeleton_template.name] = skeleton_template
