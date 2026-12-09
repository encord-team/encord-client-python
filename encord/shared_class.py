"""Shared classes are objects and classifications defined once for a workspace and reused across ontologies.

Entry points are on :class:`encord.user_client.EncordUserClient`: ``create_shared_class``, ``get_shared_class`` and
``list_shared_classes``. Add a shared class to an ontology with
:meth:`encord.objects.ontology_structure.OntologyStructure.add_shared_class`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterator, Optional, Type, Union
from uuid import UUID

from encord.exceptions import OntologyError
from encord.http.v2.api_client import ApiClient
from encord.objects._shared_class_link import with_legacy_ids
from encord.objects.classification import Classification
from encord.objects.ontology_object import Object
from encord.orm.shared_class import CreateSharedClassPayload, ListSharedClassesParams, SharedClassType
from encord.orm.shared_class import SharedClass as OrmSharedClass


class SharedClass:
    """An object or classification defined once for the workspace and reused across ontologies.

    Obtain one with :meth:`encord.user_client.EncordUserClient.get_shared_class`,
    :meth:`encord.user_client.EncordUserClient.list_shared_classes` or
    :meth:`encord.user_client.EncordUserClient.create_shared_class`.
    """

    def __init__(self, client: ApiClient, orm_shared_class: OrmSharedClass):
        self._client = client
        self._instance = orm_shared_class

    @property
    def id(self) -> UUID:
        """Get the unique identifier of the shared class.

        Returns:
            UUID: The shared class ID.
        """
        return self._instance.id

    @property
    def name(self) -> str:
        """Get the name of the shared class.

        Returns:
            str: The name.
        """
        return self._instance.name

    @property
    def feature_type(self) -> SharedClassType:
        """Get whether the shared class is an object or a classification.

        Returns:
            SharedClassType: The type.
        """
        return self._instance.feature_type

    @property
    def description(self) -> Optional[str]:
        """Get the description of the shared class.

        Returns:
            Optional[str]: The description, or ``None`` if it has none.
        """
        return self._instance.description

    @property
    def is_required(self) -> bool:
        """Get whether annotators must label this class by default.

        Returns:
            bool: True if the class is required.
        """
        return self._instance.is_required

    @property
    def is_archived(self) -> bool:
        """Get whether the shared class is archived.

        Returns:
            bool: True if the class is archived.
        """
        return self._instance.is_archived

    @property
    def created_at(self) -> datetime:
        """Get when the shared class was created.

        Returns:
            datetime: The creation time.
        """
        return self._instance.created_at

    @property
    def definition(self) -> Union[Object, Classification]:
        """Get the class's definition: its shape, color and attributes, as an ontology object or classification.

        This is a copy for reading. To use the shared class in an ontology, pass it to
        :meth:`encord.objects.ontology_structure.OntologyStructure.add_shared_class`.

        Returns:
            Union[Object, Classification]: The definition, linked to this shared class.

        Raises:
            OntologyError: The shared class has a type this SDK version does not recognize.
        """
        return self._to_element(uid=1)

    def refetch_data(self) -> None:
        """Read the shared class again from the platform."""
        self._instance = SharedClass._fetch(self._client, self.id)

    def _element_type(self) -> Union[Type[Object], Type[Classification]]:
        """The ontology element class this shared class becomes. The only place a shared class's type is dispatched on.

        Raises:
            OntologyError: The shared class has a type this SDK version does not recognize.
        """
        if self.feature_type == SharedClassType.OBJECT:
            return Object
        if self.feature_type == SharedClassType.CLASSIFICATION:
            return Classification
        raise OntologyError(f"Shared class {self.id} has a type this SDK version does not recognize. Upgrade the SDK.")

    def _to_element(self, uid: int) -> Union[Object, Classification]:
        """The definition as an ontology element with integer id ``uid``, ready to go into an ontology."""
        return self._element_type().from_dict(with_legacy_ids(self._instance.node, uid))

    @staticmethod
    def _fetch(api_client: ApiClient, shared_class_id: UUID) -> OrmSharedClass:
        return api_client.get(f"shared-classes/{shared_class_id}", params=None, result_type=OrmSharedClass)

    @staticmethod
    def _get_shared_class(api_client: ApiClient, shared_class_id: UUID) -> SharedClass:
        return SharedClass(api_client, SharedClass._fetch(api_client, shared_class_id))

    @staticmethod
    def _list_shared_classes(
        api_client: ApiClient,
        search: Optional[str],
        feature_type: Optional[SharedClassType],
        include_archived: bool,
        page_size: Optional[int],
    ) -> Iterator[SharedClass]:
        params = ListSharedClassesParams(
            search=search, feature_type=feature_type, include_archived=include_archived, page_size=page_size
        )
        for item in api_client.get_paged_iterator("shared-classes", params=params, result_type=OrmSharedClass):
            yield SharedClass(api_client, item)

    @staticmethod
    def _create_shared_class(
        api_client: ApiClient, definition: Union[Object, Classification], description: Optional[str]
    ) -> SharedClass:
        if definition.shared_class_id is not None:
            raise ValueError(
                f"This {type(definition).__name__.lower()} is already the shared class {definition.shared_class_id}."
            )
        if isinstance(definition, Object):
            feature_type = SharedClassType.OBJECT
        elif isinstance(definition, Classification):
            feature_type = SharedClassType.CLASSIFICATION
        else:
            raise TypeError(f"Expected an Object or a Classification, got {type(definition).__name__}.")

        node = definition.to_dict()  # raises ValueError for a classification without an attribute
        if description is not None:
            node["description"] = description

        created = api_client.post(
            "shared-classes",
            params=None,
            payload=CreateSharedClassPayload(feature_type=feature_type, node=node),
            result_type=OrmSharedClass,
            # A retry after the class was created would create a second shared class.
            allow_retries=False,
        )
        return SharedClass(api_client, created)
