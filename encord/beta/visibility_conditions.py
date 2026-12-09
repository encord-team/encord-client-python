"""Conditions on item metadata that decide which top-level ontology features show on an item.

**Early access:** part of the ontology visibility conditions beta; it may change before general availability.

Conditions belong to the ontology, not to the object or classification: the same shared class can have different
conditions in each ontology it is in. Set them with :meth:`encord.objects.OntologyStructure.set_visibility_conditions`,
save the ontology, and switch them on with :meth:`encord.ontology.Ontology.set_visibility_conditions_enabled`.

```python
from encord.beta.visibility_conditions import VisibilityCondition

schema = user_client.metadata_schema()
box = ontology.structure.get_child_by_title("Box", type_=Object)
ontology.structure.set_visibility_conditions(
    box, [VisibilityCondition.from_metadata_schema(schema, "task_type", ["kitting"])]
)
ontology.save()
```
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Sequence, Tuple

from encord.exceptions import OntologyError

if TYPE_CHECKING:
    from encord.metadata_schema import MetadataSchema

SUPPORTED_OPERATORS = ("in",)
"""Operators the Encord platform accepts in a visibility condition."""

MAX_VALUES_PER_CONDITION = 256
MAX_CONDITIONS_PER_FEATURE = 32


@dataclass
class VisibilityCondition:
    """A condition on an item's metadata that decides whether a top-level ontology feature shows on that item.

    A feature with visibility conditions shows in the label editor only on items whose metadata meets all of them, and
    only while the ontology's visibility conditions are switched on
    (see :meth:`encord.ontology.Ontology.set_visibility_conditions_enabled`). A feature without conditions shows on
    every item.

    ``field`` must be an enum field of your organization's metadata schema, and ``values`` some of that field's values.
    The condition is met when the item's value for ``field`` is one of ``values``. Each field can appear in at most one
    condition per feature.

    Creating a condition checks what can be checked without the metadata schema: a non-empty field, a supported
    operator and 1 to 256 values. To also check the field and values against your metadata schema, create it with
    :meth:`from_metadata_schema`, or check a whole ontology with
    :meth:`encord.objects.OntologyStructure.validate_visibility_conditions`. The platform checks the conditions you
    change again when you save the ontology.

    Example:
    ```
        >>> schema = user_client.metadata_schema()
        >>> ontology.structure.set_visibility_conditions(
        ...     box, [VisibilityCondition.from_metadata_schema(schema, "task_type", ["kitting"])]
        ... )
        >>> ontology.save()
    ```

    Raises:
        OntologyError: If the field is empty, the operator is not supported, or there are no values or more than 256.
    """

    field: str
    values: List[str]
    operator: str = "in"
    """Only ``in`` is supported."""

    def __post_init__(self) -> None:
        _raise_if_any(f"'{self.field}'", self._local_errors())

    @classmethod
    def from_metadata_schema(
        cls, metadata_schema: MetadataSchema, field: str, values: Sequence[str]
    ) -> VisibilityCondition:
        """Create an ``in`` condition and check it against your organization's metadata schema.

        Args:
            metadata_schema: Your organization's metadata schema, from
                :meth:`encord.user_client.EncordUserClient.metadata_schema`.
            field: An enum field of the schema.
            values: Values of that enum. The condition is met when the item's value for ``field`` is one of them.

        Returns:
            VisibilityCondition: The checked condition.

        Raises:
            OntologyError: If ``field`` is not in the schema, is deleted or is not an enum, or if any of ``values`` is
                not one of the enum's values.
        """
        condition = cls(field=field, values=list(values))
        _raise_if_any(f"'{field}'", condition._metadata_schema_errors(metadata_schema))
        return condition

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> VisibilityCondition:
        # Not checked: a condition read from the platform is kept as is, so an SDK that predates a new operator can
        # still load and save ontologies that use it.
        condition = cls.__new__(cls)
        condition.field = d["field"]
        condition.values = list(d.get("value", []))
        condition.operator = d.get("operator", "in")
        return condition

    def to_dict(self) -> Dict[str, Any]:
        return {"field": self.field, "operator": self.operator, "value": list(self.values)}

    def _local_errors(self) -> List[str]:
        errors: List[str] = []
        if not self.field:
            errors.append("the field is empty")
        if self.operator not in SUPPORTED_OPERATORS:
            errors.append(f"operator '{self.operator}' is not supported, use one of {list(SUPPORTED_OPERATORS)}")
        if not self.values:
            errors.append("there are no values")
        elif len(self.values) > MAX_VALUES_PER_CONDITION:
            errors.append(f"there are {len(self.values)} values, the most allowed is {MAX_VALUES_PER_CONDITION}")
        return errors

    def _metadata_schema_errors(self, metadata_schema: MetadataSchema) -> List[str]:
        from encord.metadata_schema import MetadataSchemaError

        try:
            if not metadata_schema.has_key(self.field):
                return ["the field is not in the metadata schema"]
            if metadata_schema.is_key_deleted(self.field):
                return ["the field is deleted from the metadata schema"]
            if metadata_schema.get_key_type(self.field) != "enum":
                return ["the field is not an enum"]
            options = set(metadata_schema.get_enum_options(self.field))
        except MetadataSchemaError as e:
            return [str(e)]
        unknown = sorted(set(self.values) - options)
        return [f"{unknown} are not values of the enum"] if unknown else []


def validate_visibility_conditions(
    features: Iterable[Tuple[str, Optional[List[VisibilityCondition]]]],
    metadata_schema: Optional[MetadataSchema] = None,
) -> None:
    """Check the conditions of each ``(feature label, conditions)`` pair and raise one error listing every problem."""
    errors: List[str] = []
    for label, conditions in features:
        if not conditions:
            continue
        if len(conditions) > MAX_CONDITIONS_PER_FEATURE:
            errors.append(
                f"{label}: there are {len(conditions)} conditions, the most allowed is {MAX_CONDITIONS_PER_FEATURE}"
            )
        repeated = sorted(field for field, count in Counter(c.field for c in conditions).items() if count > 1)
        if repeated:
            errors.append(f"{label}: fields {repeated} appear in more than one condition")
        for condition in conditions:
            condition_errors = condition._local_errors()
            if not condition_errors and metadata_schema is not None:
                condition_errors = condition._metadata_schema_errors(metadata_schema)
            errors.extend(f"{label}, '{condition.field}': {error}" for error in condition_errors)
    if errors:
        raise OntologyError("Invalid visibility conditions: " + "; ".join(errors))


def _raise_if_any(label: str, errors: List[str]) -> None:
    if errors:
        raise OntologyError(f"Invalid visibility condition {label}: " + "; ".join(errors))


def visibility_conditions_from_dict(d: Dict[str, Any]) -> Optional[List[VisibilityCondition]]:
    """Read a feature's ``visibilityConditions``. Absent, null or empty gives ``None``.

    The platform returns ``[]`` for a feature without conditions and treats it like ``None``, so reading both as
    ``None`` keeps a fetched ontology equal to the same ontology built locally.
    """
    raw = d.get("visibilityConditions")
    if not raw:
        return None
    return [VisibilityCondition.from_dict(condition) for condition in raw]


def add_visibility_conditions_to_dict(
    ret: Dict[str, Any], visibility_conditions: Optional[List[VisibilityCondition]]
) -> None:
    """Write a feature's ``visibilityConditions`` unless they are ``None``.

    Leaving the field out of a save keeps the conditions stored on the server, so an ontology built locally without
    conditions doesn't clear the ones set in the app. An empty list clears them.
    """
    if visibility_conditions is not None:
        ret["visibilityConditions"] = [condition.to_dict() for condition in visibility_conditions]
