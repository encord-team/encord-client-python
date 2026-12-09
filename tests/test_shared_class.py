from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Dict
from unittest.mock import MagicMock, Mock
from uuid import UUID

import pytest

from encord.exceptions import OntologyError
from encord.http.v2.api_client import ApiClient
from encord.objects import OntologyStructure, Shape
from encord.objects.attributes import RadioAttribute, TextAttribute
from encord.objects.classification import Classification
from encord.objects.ontology_object import Object
from encord.orm.shared_class import CreateSharedClassPayload, ListSharedClassesParams, SharedClassType
from encord.orm.shared_class import SharedClass as OrmSharedClass
from encord.shared_class import SharedClass
from encord.user_client import EncordUserClient

CAR_ID = UUID("00000000-0000-0000-0000-0000000000c1")
WEATHER_ID = UUID("00000000-0000-0000-0000-0000000000c2")
LOCAL_FEATURE_ID = UUID("00000000-0000-0000-0000-0000000000c3")
NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)

# Nodes as the platform returns them: ids empty, linked through isGlobal and schemaFeatureUuid.
CAR_NODE: Dict[str, Any] = {
    "id": "",
    "name": "Car",
    "color": "#FF0000",
    "shape": "bounding_box",
    "featureNodeHash": "car00001",
    "required": True,
    "archived": False,
    "description": "Any passenger car",
    "isGlobal": True,
    "schemaFeatureUuid": str(CAR_ID),
    "allowOutOfBounds": False,
    "attributes": [{"id": "", "featureNodeHash": "make0001", "name": "Make", "type": "text", "required": False}],
}
WEATHER_NODE: Dict[str, Any] = {
    "id": "",
    "featureNodeHash": "weath001",
    "isGlobal": True,
    "schemaFeatureUuid": str(WEATHER_ID),
    "attributes": [
        {
            "id": "",
            "featureNodeHash": "weath002",
            "name": "Weather",
            "type": "radio",
            "required": False,
            "options": [
                {
                    "id": "",
                    "featureNodeHash": "sunny001",
                    "label": "Sunny",
                    "value": "sunny",
                    "options": [
                        {"id": "", "featureNodeHash": "glare001", "name": "Glare", "type": "text", "required": False}
                    ],
                },
                {"id": "", "featureNodeHash": "rainy001", "label": "Rainy", "value": "rainy"},
            ],
        }
    ],
}


def _shared_class_json(
    node: Dict[str, Any], *, uuid: UUID, name: str, feature_type: str, description: Any = None
) -> Dict[str, Any]:
    return {
        "uuid": str(uuid),
        "name": name,
        "featureType": feature_type,
        "description": description,
        "isRequired": bool(node.get("required", False)),
        "isArchived": False,
        "createdAt": NOW.isoformat(),
        "node": deepcopy(node),
    }


CAR_JSON = _shared_class_json(CAR_NODE, uuid=CAR_ID, name="Car", feature_type="object", description="Any passenger car")
WEATHER_JSON = _shared_class_json(WEATHER_NODE, uuid=WEATHER_ID, name="Weather", feature_type="classification")


def _shared_class(body: Dict[str, Any]) -> SharedClass:
    return SharedClass(Mock(spec=ApiClient), OrmSharedClass.from_dict(body))


def _user_client(api_client: Mock) -> EncordUserClient:
    user_client = EncordUserClient(MagicMock(), MagicMock())  # type: ignore[arg-type]
    user_client._api_client = api_client
    return user_client


# --- Wire shapes


def test_shared_class_is_read_from_the_wire() -> None:
    shared = _shared_class(CAR_JSON)
    assert shared.id == CAR_ID
    assert shared.name == "Car"
    assert shared.feature_type == SharedClassType.OBJECT
    assert shared.description == "Any passenger car"
    assert shared.is_required is True
    assert shared.is_archived is False
    assert shared.created_at == NOW


def test_an_unrecognized_feature_type_reads_as_unknown() -> None:
    shared = _shared_class({**CAR_JSON, "featureType": "somethingNew"})
    assert shared.feature_type == SharedClassType.UNKNOWN


def test_list_params_use_the_wire_names_and_omit_unset_filters() -> None:
    assert ListSharedClassesParams().to_dict() == {"includeArchived": False}
    assert ListSharedClassesParams(
        search="car", feature_type=SharedClassType.OBJECT, include_archived=True, page_size=10
    ).to_dict() == {"search": "car", "featureType": "object", "includeArchived": True, "pageSize": 10}


# --- Definitions


def test_object_definition_fills_in_ids_and_keeps_the_link() -> None:
    definition = _shared_class(CAR_JSON).definition
    assert isinstance(definition, Object)
    assert definition.uid == 1
    assert definition.name == "Car"
    assert definition.shape == Shape.BOUNDING_BOX
    assert definition.required is True
    assert definition.shared_class_id == CAR_ID
    assert definition.attributes[0].uid == [1, 1]
    assert definition.attributes[0].name == "Make"


def test_classification_definition_fills_in_nested_ids() -> None:
    definition = _shared_class(WEATHER_JSON).definition
    assert isinstance(definition, Classification)
    assert definition.shared_class_id == WEATHER_ID
    weather = definition.attributes[0]
    assert weather.uid == [1, 1]
    option = weather.options[0]
    assert option.uid == [1, 1, 1]
    assert option.nested_options[0].uid == [1, 1, 1, 1]
    assert weather.options[1].uid == [1, 1, 2]


def test_definition_does_not_change_the_stored_node() -> None:
    shared = _shared_class(CAR_JSON)
    _ = shared.definition
    assert shared._instance.node["id"] == ""


def test_definition_replaces_ids_the_node_already_carries() -> None:
    node = deepcopy(CAR_NODE)
    node["id"] = "7"
    node["attributes"][0]["id"] = "7.3"

    definition = _shared_class({**CAR_JSON, "node": node}).definition

    assert definition.uid == 1
    assert definition.attributes[0].uid == [1, 1]


def test_definition_of_an_unknown_type_raises() -> None:
    with pytest.raises(OntologyError):
        _ = _shared_class({**CAR_JSON, "featureType": "somethingNew"}).definition


# --- Ontology round trip


def test_a_local_class_carries_no_link_even_when_the_platform_sends_its_uuid() -> None:
    local_node = {**CAR_NODE, "id": "1", "isGlobal": False, "schemaFeatureUuid": str(LOCAL_FEATURE_ID)}
    local_node["attributes"] = [{**CAR_NODE["attributes"][0], "id": "1.1"}]
    obj = Object.from_dict(local_node)
    assert obj.shared_class_id is None
    assert "isGlobal" not in obj.to_dict()
    assert "schemaFeatureUuid" not in obj.to_dict()


def test_a_shared_class_link_survives_reading_and_saving_an_ontology() -> None:
    structure = OntologyStructure()
    structure.add_shared_class(_shared_class(CAR_JSON))
    structure.add_shared_class(_shared_class(WEATHER_JSON))

    reread = OntologyStructure.from_dict(structure.to_dict())

    assert reread.objects[0].shared_class_id == CAR_ID
    assert reread.classifications[0].shared_class_id == WEATHER_ID
    saved = reread.to_dict()
    assert saved["objects"][0]["isGlobal"] is True
    assert saved["objects"][0]["schemaFeatureUuid"] == str(CAR_ID)
    assert saved["classifications"][0]["schemaFeatureUuid"] == str(WEATHER_ID)


def _saved_once(*shared_classes: SharedClass) -> OntologyStructure:
    """An ontology structure as it reads back after one save with these shared classes added."""
    structure = OntologyStructure()
    for shared_class in shared_classes:
        structure.add_shared_class(shared_class)
    return OntologyStructure.from_dict(structure.to_dict())


def test_a_shared_object_can_be_archived_after_the_first_save() -> None:
    """The counterpart to rejecting an archived shared class on add: once saved, archiving is sent with the link."""
    ontology = _saved_once(_shared_class(CAR_JSON))
    ontology.objects[0].archived = True

    node = ontology.to_dict()["objects"][0]

    assert node["archived"] is True
    assert node["isGlobal"] is True
    assert node["schemaFeatureUuid"] == str(CAR_ID)


def test_a_shared_object_attribute_can_be_archived_after_the_first_save() -> None:
    ontology = _saved_once(_shared_class(CAR_JSON))
    ontology.objects[0].attributes[0].archived = True

    node = ontology.to_dict()["objects"][0]

    assert node["archived"] is False
    assert node["attributes"][0]["archived"] is True
    assert node["schemaFeatureUuid"] == str(CAR_ID)


def test_a_shared_classification_can_be_archived_through_its_attribute_after_the_first_save() -> None:
    """A classification has no archived flag of its own: archiving its attribute archives it."""
    ontology = _saved_once(_shared_class(WEATHER_JSON))
    ontology.classifications[0].attributes[0].archived = True

    node = ontology.to_dict()["classifications"][0]

    assert node["attributes"][0]["archived"] is True
    assert node["isGlobal"] is True
    assert node["schemaFeatureUuid"] == str(WEATHER_ID)


def test_ontology_dicts_without_shared_classes_are_unchanged() -> None:
    structure = OntologyStructure()
    car = structure.add_object("Car", Shape.BOUNDING_BOX, feature_node_hash="car00001")
    car.add_attribute(TextAttribute, "Make", feature_node_hash="make0001")
    weather = structure.add_classification(feature_node_hash="weath001")
    weather.add_attribute(RadioAttribute, "Weather", feature_node_hash="weath002").add_option(
        "Sunny", feature_node_hash="sunny001"
    )

    saved = structure.to_dict()

    # What the SDK wrote for these classes before shared classes were added.
    assert saved["objects"] == [
        {
            "id": "1",
            "name": "Car",
            "color": "#D33115",
            "shape": "bounding_box",
            "featureNodeHash": "car00001",
            "required": False,
            "archived": False,
            "attributes": [
                {
                    "id": "1.1",
                    "featureNodeHash": "make0001",
                    "name": "Make",
                    "type": "text",
                    "required": False,
                    "dynamic": False,
                    "archived": False,
                }
            ],
        }
    ]
    assert saved["classifications"] == [
        {
            "id": "1",
            "featureNodeHash": "weath001",
            "attributes": [
                {
                    "id": "1.1",
                    "featureNodeHash": "weath002",
                    "name": "Weather",
                    "type": "radio",
                    "required": False,
                    "dynamic": False,
                    "archived": False,
                    "options": [
                        {
                            "id": "1.1.1",
                            "featureNodeHash": "sunny001",
                            "label": "Sunny",
                            "value": "sunny",
                            "archived": False,
                        }
                    ],
                }
            ],
        }
    ]


# --- add_shared_class


def test_add_shared_class_appends_an_object_with_the_next_uid() -> None:
    structure = OntologyStructure()
    structure.add_object("Person", Shape.POLYGON)

    added = structure.add_shared_class(_shared_class(CAR_JSON))

    assert isinstance(added, Object)
    assert structure.objects[-1] is added
    assert added.uid == 2
    assert added.attributes[0].uid == [2, 1]
    assert added.shared_class_id == CAR_ID
    assert structure.get_child_by_hash("car00001", Object) is added


def test_add_shared_class_appends_a_classification_with_the_next_uid() -> None:
    structure = OntologyStructure()
    structure.add_object("Person", Shape.POLYGON, uid=5)
    structure.add_classification()

    added = structure.add_shared_class(_shared_class(WEATHER_JSON))

    assert isinstance(added, Classification)
    assert structure.classifications[-1] is added
    assert added.uid == 2
    assert added.attributes[0].uid == [2, 1]


def test_add_shared_class_twice_raises_and_leaves_the_structure_unchanged() -> None:
    structure = OntologyStructure()
    structure.add_shared_class(_shared_class(CAR_JSON))

    with pytest.raises(ValueError, match="already in this ontology"):
        structure.add_shared_class(_shared_class(CAR_JSON))
    assert len(structure.objects) == 1


def test_add_shared_class_rejects_a_clashing_feature_node_hash() -> None:
    structure = OntologyStructure()
    structure.add_object("Local car", Shape.BOUNDING_BOX, feature_node_hash="car00001")

    with pytest.raises(ValueError, match="Duplicate feature_node_hash"):
        structure.add_shared_class(_shared_class(CAR_JSON))
    assert len(structure.objects) == 1


def test_add_shared_classification_twice_raises_and_leaves_the_structure_unchanged() -> None:
    structure = OntologyStructure()
    structure.add_shared_class(_shared_class(WEATHER_JSON))

    with pytest.raises(ValueError, match="already in this ontology"):
        structure.add_shared_class(_shared_class(WEATHER_JSON))
    assert len(structure.classifications) == 1


def test_add_shared_class_rejects_a_classification_with_a_clashing_feature_node_hash() -> None:
    structure = OntologyStructure()
    structure.add_classification(feature_node_hash="weath001")

    with pytest.raises(ValueError, match="Duplicate feature_node_hash"):
        structure.add_shared_class(_shared_class(WEATHER_JSON))
    assert len(structure.classifications) == 1


def test_add_shared_class_rejects_an_archived_class() -> None:
    structure = OntologyStructure()

    with pytest.raises(ValueError, match="is archived"):
        structure.add_shared_class(_shared_class({**CAR_JSON, "isArchived": True}))
    assert structure.objects == []


def test_add_shared_class_of_an_unknown_type_raises_and_leaves_the_structure_unchanged() -> None:
    structure = OntologyStructure()

    with pytest.raises(OntologyError):
        structure.add_shared_class(_shared_class({**CAR_JSON, "featureType": "somethingNew"}))
    assert structure.objects == []
    assert structure.classifications == []


# --- User client


def test_get_shared_class_reads_one_class() -> None:
    api_client = Mock(spec=ApiClient)
    api_client.get.return_value = OrmSharedClass.from_dict(CAR_JSON)

    shared = _user_client(api_client).get_shared_class(str(CAR_ID))

    api_client.get.assert_called_once_with(f"shared-classes/{CAR_ID}", params=None, result_type=OrmSharedClass)
    assert shared.id == CAR_ID


def test_list_shared_classes_pages_through_all_results() -> None:
    api_client = Mock(spec=ApiClient)
    api_client.get_paged_iterator.return_value = iter(
        [OrmSharedClass.from_dict(CAR_JSON), OrmSharedClass.from_dict(WEATHER_JSON)]
    )

    listed = list(
        _user_client(api_client).list_shared_classes(
            search="a", feature_type=SharedClassType.OBJECT, include_archived=True, page_size=50
        )
    )

    assert [s.name for s in listed] == ["Car", "Weather"]
    (path,) = api_client.get_paged_iterator.call_args.args
    params = api_client.get_paged_iterator.call_args.kwargs["params"]
    assert path == "shared-classes"
    assert params == ListSharedClassesParams(
        search="a", feature_type=SharedClassType.OBJECT, include_archived=True, page_size=50
    )


def test_create_shared_class_sends_the_definition_once() -> None:
    api_client = Mock(spec=ApiClient)
    api_client.post.return_value = OrmSharedClass.from_dict(CAR_JSON)
    draft = OntologyStructure()
    car = draft.add_object("Car", Shape.BOUNDING_BOX)
    car.add_attribute(TextAttribute, "Make")

    shared = _user_client(api_client).create_shared_class(car, description="Any passenger car")

    assert shared.id == CAR_ID
    kwargs = api_client.post.call_args.kwargs
    assert api_client.post.call_args.args == ("shared-classes",)
    assert kwargs["allow_retries"] is False
    payload = kwargs["payload"]
    assert isinstance(payload, CreateSharedClassPayload)
    assert payload.feature_type == SharedClassType.OBJECT
    assert payload.node == {**car.to_dict(), "description": "Any passenger car"}
    assert payload.to_dict()["featureType"] == "object"


def test_create_shared_class_infers_a_classification() -> None:
    api_client = Mock(spec=ApiClient)
    api_client.post.return_value = OrmSharedClass.from_dict(WEATHER_JSON)
    weather = OntologyStructure().add_classification()
    weather.add_attribute(RadioAttribute, "Weather").add_option("Sunny")

    _user_client(api_client).create_shared_class(weather)

    payload = api_client.post.call_args.kwargs["payload"]
    assert payload.feature_type == SharedClassType.CLASSIFICATION
    assert "description" not in payload.node


def test_create_shared_class_rejects_a_class_that_is_already_shared() -> None:
    api_client = Mock(spec=ApiClient)
    definition = _shared_class(CAR_JSON).definition

    with pytest.raises(ValueError, match="already the shared class"):
        _user_client(api_client).create_shared_class(definition)
    api_client.post.assert_not_called()


def test_create_shared_class_rejects_a_classification_without_an_attribute() -> None:
    api_client = Mock(spec=ApiClient)

    with pytest.raises(ValueError):
        _user_client(api_client).create_shared_class(OntologyStructure().add_classification())
    api_client.post.assert_not_called()
