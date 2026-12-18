import json
from unittest.mock import patch
from uuid import UUID

import pytest
from requests import Response
from requests.adapters import HTTPAdapter

from encord.user_client import EncordUserClient

DATASET_ID = UUID(int=10)
ONTOLOGY_ID = UUID(int=20)
PROJECT_ID = UUID(int=30)


@pytest.mark.parametrize(
    ("arguments", "expected_body"),
    [
        ({}, {"title": "Road scenes", "description": ""}),
        (
            {
                "dataset_hashes": [str(DATASET_ID)],
                "ontology_hash": ONTOLOGY_ID,
                "project_description": "Images to review",
            },
            {
                "title": "Road scenes",
                "description": "Images to review",
                "datasetIds": [str(DATASET_ID)],
                "ontologyId": str(ONTOLOGY_ID),
            },
        ),
    ],
    ids=["defaults", "existing-dataset-and-ontology"],
)
def test_create_project_v3_posts_project_details_and_returns_the_id(arguments, expected_body) -> None:
    client = EncordUserClient.create_with_bearer_token("token", domain="https://sdk-test.invalid")
    response = Response()
    response.status_code = 201
    response._content = json.dumps({"projectId": str(PROJECT_ID)}).encode()

    with patch.object(HTTPAdapter, "send", return_value=response) as send:
        created = client.create_project_v3(project_title="Road scenes", **arguments)

    send.assert_called_once()
    request = send.call_args.args[0]
    assert request.method == "POST"
    assert request.url == "https://sdk-test.invalid/v2/public/projects"
    assert json.loads(request.body) == expected_body
    assert created == str(PROJECT_ID)
