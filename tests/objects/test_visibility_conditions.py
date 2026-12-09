import copy
from unittest.mock import MagicMock

import pytest

from encord.beta.visibility_conditions import VisibilityCondition
from encord.exceptions import OntologyError
from encord.metadata_schema import MetadataSchema
from encord.objects import Object, OntologyStructure, Shape
from encord.ontology import Ontology
from encord.orm.ontology import OntologyVisibilityConditionsEnabledPayload

KITTING = {"field": "task_type", "operator": "in", "value": ["kitting"]}

OBJECT = {
    "id": "1",
    "name": "Box",
    "color": "#000000",
    "shape": "bounding_box",
    "featureNodeHash": "box",
    "required": False,
    "archived": False,
}

CLASSIFICATION = {
    "id": "2",
    "featureNodeHash": "prompt",
    "attributes": [
        {
            "id": "2.1",
            "name": "Prompt",
            "type": "text",
            "featureNodeHash": "prompt-attr",
            "required": False,
        }
    ],
}


def _structure(object_conditions=None, classification_conditions=None) -> OntologyStructure:
    obj = dict(OBJECT)
    classification = copy.deepcopy(CLASSIFICATION)
    if object_conditions is not None:
        obj["visibilityConditions"] = object_conditions
    if classification_conditions is not None:
        classification["visibilityConditions"] = classification_conditions
    return OntologyStructure.from_dict({"objects": [obj], "classifications": [classification]})


def test_conditions_round_trip_through_the_structure():
    structure = _structure([KITTING], [KITTING])
    box, prompt = structure.objects[0], structure.classifications[0]

    expected = [VisibilityCondition(field="task_type", values=["kitting"])]
    assert structure.get_visibility_conditions(box) == expected
    assert structure.get_visibility_conditions(prompt) == expected
    assert structure.to_dict()["objects"][0]["visibilityConditions"] == [KITTING]
    assert structure.to_dict()["classifications"][0]["visibilityConditions"] == [KITTING]


def test_conditions_are_not_part_of_the_feature():
    # Conditions are per ontology: the same shared class can have different conditions in each ontology it is in.
    structure = _structure([KITTING], [KITTING])
    box, prompt = structure.objects[0], structure.classifications[0]

    assert not hasattr(box, "visibility_conditions")
    assert "visibilityConditions" not in box.to_dict()
    assert "visibilityConditions" not in prompt.to_dict()
    assert "visibilityConditions" not in Object.from_dict({**OBJECT, "visibilityConditions": [KITTING]}).to_dict()


def test_absent_null_or_empty_conditions_are_left_out_so_a_save_keeps_the_stored_ones():
    # The platform returns [] for a feature without conditions.
    for raw in (None, [], "absent"):
        structure = _structure(None if raw == "absent" else raw)
        assert structure.get_visibility_conditions(structure.objects[0]) is None
        assert "visibilityConditions" not in structure.to_dict()["objects"][0]
        assert structure == _structure()


def test_set_visibility_conditions():
    structure = _structure([KITTING])
    box = structure.objects[0]

    structure.set_visibility_conditions(
        box, [VisibilityCondition(field="task_type", values=["kitting", "barcode_scanning"])]
    )
    assert structure.to_dict()["objects"][0]["visibilityConditions"] == [
        {"field": "task_type", "operator": "in", "value": ["kitting", "barcode_scanning"]}
    ]

    # [] is sent, so a save clears the stored conditions.
    structure.set_visibility_conditions(box, [])
    assert structure.get_visibility_conditions(box) == []
    assert structure.to_dict()["objects"][0]["visibilityConditions"] == []

    # None is left out, so a save keeps the stored conditions.
    structure.set_visibility_conditions(box, None)
    assert structure.get_visibility_conditions(box) is None
    assert "visibilityConditions" not in structure.to_dict()["objects"][0]


def test_get_returns_a_copy():
    structure = _structure([KITTING])
    box = structure.objects[0]

    structure.get_visibility_conditions(box).append(VisibilityCondition(field="site", values=["london"]))  # type: ignore[union-attr]

    assert structure.to_dict()["objects"][0]["visibilityConditions"] == [KITTING]


def test_conditions_only_apply_to_top_level_features_of_this_ontology():
    structure = _structure()
    other = OntologyStructure().add_object("Box", Shape.BOUNDING_BOX)

    with pytest.raises(OntologyError, match="not a top-level object or classification of this ontology"):
        structure.set_visibility_conditions(other, [VisibilityCondition(field="task_type", values=["kitting"])])
    with pytest.raises(OntologyError, match="not a top-level"):
        structure.get_visibility_conditions(other)


def test_conditions_can_only_be_set_through_set_visibility_conditions():
    with pytest.raises(TypeError):
        OntologyStructure(_visibility_conditions={"box": []})  # type: ignore[call-arg]


def test_a_removed_feature_is_not_sent_with_its_old_conditions():
    structure = _structure([KITTING])
    structure.objects.clear()

    assert structure.to_dict()["objects"] == []


def test_set_visibility_conditions_enabled_puts_the_switch():
    api_client = MagicMock()
    instance = MagicMock()
    instance.ontology_hash = "ontology-hash"

    Ontology(instance, api_client).set_visibility_conditions_enabled(True)

    api_client.put.assert_called_once_with(
        "ontologies/ontology-hash/visibility-conditions/enabled",
        params=None,
        payload=OntologyVisibilityConditionsEnabledPayload(enabled=True),
    )


def _schema() -> MetadataSchema:
    schema = MetadataSchema(MagicMock())
    schema._schema = {}
    schema.add_enum("task_type", values=["kitting", "barcode_scanning"])
    schema.add_enum("old_enum", values=["a"])
    schema.delete_key("old_enum")
    schema.add_scalar("notes", data_type="text")
    return schema


def test_constructor_rejects_what_the_platform_would():
    for kwargs, message in [
        ({"field": "", "values": ["kitting"]}, "the field is empty"),
        ({"field": "task_type", "values": []}, "there are no values"),
        ({"field": "task_type", "values": [str(i) for i in range(257)]}, "the most allowed is 256"),
        ({"field": "task_type", "values": ["kitting"], "operator": "not_in"}, "operator 'not_in' is not supported"),
    ]:
        with pytest.raises(OntologyError, match=message):
            VisibilityCondition(**kwargs)


def test_conditions_from_the_platform_are_not_checked_so_new_operators_still_load():
    condition = VisibilityCondition.from_dict({"field": "task_type", "operator": "not_in", "value": ["kitting"]})
    assert condition.operator == "not_in"
    assert condition.to_dict() == {"field": "task_type", "operator": "not_in", "value": ["kitting"]}


def test_from_metadata_schema_accepts_enum_values():
    condition = VisibilityCondition.from_metadata_schema(_schema(), "task_type", ["kitting"])
    assert condition == VisibilityCondition(field="task_type", values=["kitting"])


@pytest.mark.parametrize(
    "field, values, message",
    [
        ("tsak_type", ["kitting"], "not in the metadata schema"),
        ("old_enum", ["a"], "deleted from the metadata schema"),
        ("notes", ["x"], "not an enum"),
        ("task_type", ["kitting", "kiting"], r"\['kiting'\] are not values of the enum"),
    ],
)
def test_from_metadata_schema_rejects_unavailable_fields_and_values(field, values, message):
    with pytest.raises(OntologyError, match=message):
        VisibilityCondition.from_metadata_schema(_schema(), field, values)


def test_validate_visibility_conditions_lists_every_problem_by_feature():
    structure = _structure(
        [KITTING, {"field": "task_type", "operator": "in", "value": ["barcode_scanning"]}],
        [{"field": "notes", "operator": "in", "value": ["x"]}],
    )

    # Without the schema, only the checks that need no schema run.
    with pytest.raises(OntologyError) as without_schema:
        structure.validate_visibility_conditions()
    assert "Object 'Box': fields ['task_type'] appear in more than one condition" in str(without_schema.value)
    assert "notes" not in str(without_schema.value)

    with pytest.raises(OntologyError) as with_schema:
        structure.validate_visibility_conditions(_schema())
    assert "Object 'Box': fields ['task_type']" in str(with_schema.value)
    assert "Classification 'Prompt', 'notes': the field is not an enum" in str(with_schema.value)


def test_validate_visibility_conditions_passes_valid_and_missing_conditions():
    _structure([KITTING]).validate_visibility_conditions(_schema())
