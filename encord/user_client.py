"""---
title: "User Client"
slug: "sdk-ref-user-client"
hidden: false
metadata:
  title: "User Client"
  description: "Encord SDK EncordUserClient classe."
category: "64e481b57b6027003f20aaa0"
---
"""

from __future__ import annotations

import base64
import logging
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime
from enum import Enum
from math import ceil
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Union
from uuid import UUID

import requests

import encord.exceptions
from encord.beta.curation_query import CurationFields, CurationFrame, CurationQuery, FolderScope
from encord.client import EncordClient, EncordClientDataset, EncordClientProject
from encord.client_metadata_schema import get_client_metadata_schema, set_client_metadata_schema_from_dict
from encord.collection import Collection
from encord.common.deprecated import deprecated
from encord.common.organisation_tags import (
    ORGANISATION_TAGS_PATH,
    resolve_organisation_tag_names,
    resolve_organisation_tag_uuid,
)
from encord.common.time_parser import parse_datetime, parse_datetime_optional
from encord.configs import ENCORD_DOMAIN, BearerConfig, SshConfig, UserConfig, get_env_ssh_key
from encord.constants.string_constants import TYPE_DATASET, TYPE_PROJECT
from encord.dataset import Dataset
from encord.filter_preset import FilterPreset
from encord.group import Group
from encord.http.constants import DEFAULT_REQUESTS_SETTINGS, RequestsSettings
from encord.http.querier import Querier
from encord.http.utils import (
    CloudUploadSettings,
    upload_to_signed_url_list,
)
from encord.http.v2.api_client import ApiClient
from encord.http.v2.payloads import Page
from encord.label_set import LabelSet
from encord.metadata_schema import MetadataSchema
from encord.ml_models_client import MlModelsClient
from encord.objects import OntologyStructure
from encord.objects.classification import Classification
from encord.objects.common import (
    DeidentifyRedactTextMode,
    SaveDeidentifiedDicomCondition,
)
from encord.objects.ontology_object import Object
from encord.ontology import Ontology
from encord.orm.client_metadata_schema import ClientMetadataSchemaTypes
from encord.orm.cloud_integration import CloudIntegration, GetCloudIntegrationsParams, GetCloudIntegrationsResponse
from encord.orm.dataset import (
    DEFAULT_DATASET_ACCESS_SETTINGS,
    CreateDatasetPayload,
    CreateDatasetResponse,
    CreateDatasetResponseV2,
    DatasetAccessSettings,
    DatasetInfo,
    DatasetsWithUserRolesListParams,
    DatasetsWithUserRolesListResponse,
    StorageLocation,
    dataset_user_role_str_enum_to_int_enum,
)
from encord.orm.deidentification import (
    DicomDeIdGetResultLongPollingStatus,
    DicomDeIdGetResultParams,
    DicomDeIdGetResultResponse,
    DicomDeIdRedactTextMode,
    DicomDeIdSaveCondition,
    DicomDeIdSaveConditionType,
    DicomDeIdStartPayload,
)
from encord.orm.label_set import LabelSetOrigin, ProjectSource
from encord.orm.ontology import CreateOrUpdateOntologyPayload
from encord.orm.organisation_user import (
    AddOrganisationUserPayload,
    OrganisationMemberType,
    OrganisationUser,
    OrganisationUserRoleName,
)
from encord.orm.project import (
    BenchmarkQaWorkflowSettings,
    CreateOrganisationTagPayload,
    CvatExportType,
    CvatImportDataItem,
    CvatImportGetResultLongPollingStatus,
    CvatImportGetResultParams,
    CvatImportGetResultResponse,
    CvatImportStartPayload,
    CvatReviewMode,
    ManualReviewWorkflowSettings,
    OrganisationTag,
    ProjectDTO,
    ProjectFilterParams,
    ProjectSettings,
    ProjectWorkflowSettings,
    ProjectWorkflowType,
    ReviewMode,
    _CreateProjectV3Payload,
    _CreateProjectV3Result,
)
from encord.orm.project import Project as OrmProject
from encord.orm.project_with_user_role import ProjectWithUserRole
from encord.orm.shared_class import SharedClassType
from encord.orm.storage import (
    ClientMetadataPatchJobResult,
    ClientMetadataPatchResult,
    CloudSyncedFolderParams,
    ListFoldersParams,
    ListItemsParams,
    StorageItemType,
    _CurationCountResponse,
    _CurationQueryPayload,
    _QueryFramesParams,
    _QueryStorageItemsParams,
)
from encord.orm.storage import StorageItem as OrmStorageItem
from encord.project import Project, _load_project
from encord.project_copy import ProjectCopyJob
from encord.shared_class import SharedClass
from encord.storage import (
    ClientMetadataPatchByUrlResult,
    ClientMetadataPatchJobs,
    ClientMetadataPatchJobsByUrl,
    FoldersSortBy,
    StorageFolder,
    StorageItem,
    _start_client_metadata_patch_jobs,
    _start_client_metadata_patch_jobs_by_url,
    _wait_for_client_metadata_patch_jobs,
)
from encord.utilities.client_utilities import (
    CvatImporterError,
    CvatImporterSuccess,
    ImportMethod,
    Issues,
    LocalImport,
)
from encord.utilities.hash_utilities import convert_to_uuid
from encord.utilities.ontology_user import OntologiesFilterParams, OntologyWithUserRole
from encord.utilities.project_user import ProjectUserRole

CVAT_LONG_POLLING_RESPONSE_RETRY_N = 3
CVAT_LONG_POLLING_SLEEP_ON_FAILURE_SECONDS = 10
CVAT_LONG_POLLING_MAX_REQUEST_TIME_SECONDS = 60
DICOM_DEID_LONG_POLLING_RESPONSE_RETRY_N = 3
DICOM_DEID_LONG_POLLING_SLEEP_ON_FAILURE_SECONDS = 10
DICOM_DEID_LONG_POLLING_MAX_REQUEST_TIME_SECONDS = 60
# The search routes answer 400 to a larger page.
_CURATION_SEARCH_MAX_PAGE_SIZE = 1000

log = logging.getLogger(__name__)


def _curation_search_page_size(query: CurationQuery, page_size: Optional[int]) -> Optional[int]:
    """The page size to send with a Curation search: None for the route's default, and at most the route's limit."""
    if query.rank_by is not None and page_size is not None:
        raise ValueError("A query with rank_by returns its top_k results in one page, so it takes no page_size")
    if page_size is not None and page_size < 1:
        raise ValueError(f"page_size must be at least 1, got {page_size}")
    return None if page_size is None else min(page_size, _CURATION_SEARCH_MAX_PAGE_SIZE)


class EncordUserClient:
    """High-level entry point to the Encord SDK for an authenticated user.

    `EncordUserClient` is the primary interface for interacting with Encord resources such as Projects, Datasets,
    Collections, Workflows, and Storage Items. It manages authentication, request signing, and low-level
    communication on behalf of the user.

    Create a client with one of the `create_*` methods, for example
    :meth:`encord.user_client.EncordUserClient.create_with_ssh_private_key` or
    :meth:`encord.user_client.EncordUserClient.create_with_bearer_token`, rather than calling the constructor
    directly. Then use its methods for:

    - Listing or retrieving projects and datasets
    - Accessing project configuration, ontology, and workflows
    - Managing storage and data units
    - Running analytics queries
    - Interacting with collections and Curate

    Args:
        config: The user configuration containing authentication credentials and client options.
        querier: Internal HTTP/query executor used to communicate with the Encord API. Users do not normally
            construct this directly.
    """

    def __init__(self, config: UserConfig, querier: Querier):
        self._config = config
        self._querier = querier
        self._api_client = ApiClient(config.config)

    @property
    def ml_models(self) -> MlModelsClient:
        """Access Encord ML Models functionality.

        Returns:
            MlModelsClient: Client for interacting with Encord's ML models
        """
        return MlModelsClient(self._api_client)

    @property
    def querier(self) -> Querier:
        return self._querier

    @property
    def user_config(self) -> UserConfig:
        return self._config

    def get_bearer_token(self) -> str:
        """Get a bearer token for the authenticated user.

        Use the token with :meth:`encord.user_client.EncordUserClient.create_with_bearer_token`, for example to
        give a short-lived credential to another process instead of your SSH key. The token is valid for one day,
        or until the credential it was created from expires, if that is sooner.

        Returns:
            str: The bearer token.
        """
        client = EncordClient(querier=self.querier, config=self._config.config, api_client=self._api_client)
        return client.get_bearer_token().token

    def get_dataset(
        self,
        dataset_hash: Union[str, UUID],
        dataset_access_settings: DatasetAccessSettings = DEFAULT_DATASET_ACCESS_SETTINGS,
        include_data_rows: bool = True,
    ) -> Dataset:
        """Get the Dataset class to access dataset fields and manipulate a dataset.

        You can access a dataset if you are one of the following:

        - A Dataset Admin or User
        - An Admin of a project that uses the dataset
        - An Organization admin, or a user with a custom organization role that can manage all datasets

        Args:
            dataset_hash: The Dataset ID
            dataset_access_settings: Set the dataset_access_settings if you would like to change the defaults.
            include_data_rows: Whether to eagerly fetch the dataset's data rows. Defaults to
                ``True``. Set to ``False`` to fetch dataset
                metadata only and avoid pulling every data row.

        Returns:
            Returns all Dataset information (title, dataset_hash, dataset_type, and more). Data rows
            are included only when ``include_data_rows`` is ``True`` (the default).
        """
        if isinstance(dataset_hash, UUID):
            dataset_hash = str(dataset_hash)

        querier = Querier(self._config.config, resource_type=TYPE_DATASET, resource_id=dataset_hash)
        client = EncordClientDataset(
            querier=querier,
            config=self._config.config,
            dataset_access_settings=dataset_access_settings,
            api_client=self._api_client,
        )
        orm_dataset = client.get_dataset(fetch_rows=include_data_rows)
        return Dataset(client, orm_dataset, data_rows_fetched=include_data_rows)

    def get_project(self, project_hash: Union[str, UUID]) -> Project:
        """Get the Project class to access project fields and manipulate a project.

        You can access a project if you have any role on it (Admin, Team Manager, Annotator, Reviewer, Annotator &
        Reviewer, or Viewer). Organization admins, and users with a custom organization role that can manage all
        projects, can also access any project in their organization.

        Args:
            project_hash: The Project ID

        Returns:
            Project: The project. See :class:`encord.project.Project` for details.
        """
        return _load_project(self._api_client, self._config.config, project_hash)

    def get_project_copy_job(self, job_id: Union[str, UUID]) -> ProjectCopyJob:
        """Return a copy-job handle without fetching its status.

        Use the same user that started the copy.
        """
        return ProjectCopyJob(convert_to_uuid(job_id), self._api_client, self._config.config)

    def get_ontology(self, ontology_hash: str) -> Ontology:
        """Get the Ontology class to access and edit an ontology.

        Args:
            ontology_hash: The ontology ID.

        Returns:
            Ontology: The ontology, including its structure. See :class:`encord.ontology.Ontology` for details.
        """
        ontology_with_user_role = self._api_client.get(
            f"ontologies/{ontology_hash}", params=None, result_type=OntologyWithUserRole
        )
        return Ontology._from_api_payload(ontology_with_user_role, self._api_client)

    def __create_dataset(
        self,
        title: str,
        description: Optional[str],
        storage_location: StorageLocation,
        create_backing_folder: bool,
        legacy_call: bool,
    ) -> CreateDatasetResponse:
        res_dataset = self._api_client.post(
            "datasets",
            params=None,
            payload=CreateDatasetPayload(
                title=title,
                description=description,
                create_backing_folder=create_backing_folder,
                legacy_call=legacy_call,
            ),
            result_type=CreateDatasetResponseV2,
            allow_retries=False,
        )

        return CreateDatasetResponse(
            title=title,
            storage_location=storage_location,
            dataset_hash=str(res_dataset.dataset_uuid),
            user_hash="fields withdrawn for compliance reasons",
            backing_folder_uuid=res_dataset.backing_folder_uuid,
        )

    @deprecated("0.1.104", alternative=".create_dataset")
    def create_private_dataset(
        self,
        dataset_title: str,
        dataset_type: StorageLocation,
        dataset_description: Optional[str] = None,
    ) -> CreateDatasetResponse:
        """DEPRECATED - please use `create_dataset` instead."""
        return self.__create_dataset(
            title=dataset_title,
            description=dataset_description,
            storage_location=dataset_type,
            create_backing_folder=True,
            legacy_call=True,
        )

    def create_dataset(
        self,
        dataset_title: str,
        dataset_type: StorageLocation,
        dataset_description: Optional[str] = None,
        create_backing_folder: bool = True,
    ) -> CreateDatasetResponse:
        """Create a new dataset.

        Args:
            dataset_title (str): Title of the dataset.
            dataset_type (StorageLocation): Type of storage location where the data will be stored.
            dataset_description (Optional[str]): Optional description of the dataset.
            create_backing_folder (bool): Whether to create a mirrored backing Folder. If True (default),
                the Folder and Dataset are synced. Recommended to set False for complex
                or large-scale projects.

        Returns:
            CreateDatasetResponse: The title, storage location, and ID (`dataset_hash`) of the new dataset, and the
                UUID of its backing folder if one was created.
        """
        return self.__create_dataset(
            title=dataset_title,
            description=dataset_description,
            storage_location=dataset_type,
            create_backing_folder=create_backing_folder,
            legacy_call=False,
        )

    def get_datasets(
        self,
        title_eq: Optional[str] = None,
        title_like: Optional[str] = None,
        desc_eq: Optional[str] = None,
        desc_like: Optional[str] = None,
        created_before: Optional[Union[str, datetime]] = None,
        created_after: Optional[Union[str, datetime]] = None,
        edited_before: Optional[Union[str, datetime]] = None,
        edited_after: Optional[Union[str, datetime]] = None,
        include_org_access: bool = False,
    ) -> List[Dict[str, Any]]:
        """List either all (if called with no arguments) or matching datasets the user has access to.

        Args:
            title_eq: Optional exact title filter.
            title_like: Optional title pattern in SQL `LIKE` syntax, where `%` matches any characters. Matching is
                case-sensitive. For example, `"%cars%"` matches titles that contain "cars".
            desc_eq: Optional exact description filter.
            desc_like: Optional description pattern in SQL `LIKE` syntax, where `%` matches any characters. Matching
                is case-sensitive.
            created_before: Optional filter to only include results created on or before this date. Accepts a
                `datetime` or a date string.
            created_after: Optional filter to only include results created on or after this date. Accepts a
                `datetime` or a date string.
            edited_before: Optional filter to only include results last edited on or before this date. Accepts a
                `datetime` or a date string.
            edited_after: Optional filter to only include results last edited on or after this date. Accepts a
                `datetime` or a date string.
            include_org_access: if set to true and the calling user is the organization admin, the
              method returns all datasets in the organization.

        Returns:
            list of datasets matching filter conditions, with the roles that the current user has on them. Each item
            is a dictionary with `"dataset"` and `"user_role"` keys. If include_org_access is set to
            True, some of the datasets may have a `None` value for the `"user_role"` key.
        """
        res = self._api_client.get(
            "/datasets/list",
            params=DatasetsWithUserRolesListParams(
                title_eq=title_eq,
                title_like=title_like,
                description_eq=desc_eq,
                description_like=desc_like,
                created_before=parse_datetime_optional(created_before),
                created_after=parse_datetime_optional(created_after),
                edited_before=parse_datetime_optional(edited_before),
                edited_after=parse_datetime_optional(edited_after),
                include_org_access=include_org_access,
            ),
            result_type=DatasetsWithUserRolesListResponse,
        )

        return [
            {
                "dataset": DatasetInfo(
                    dataset_hash=str(x.dataset_uuid),
                    user_hash="field withdrawn for compliance reasons",
                    title=x.title,
                    description=x.description,
                    type=int(x.storage_location or 0),
                    created_at=x.created_at,
                    last_edited_at=x.last_edited_at,
                    backing_folder_uuid=x.backing_folder_uuid,
                ),
                "user_role": dataset_user_role_str_enum_to_int_enum(x.user_role) if x.user_role is not None else None,
            }
            for x in res.result
        ]

    @staticmethod
    def create_with_ssh_private_key(
        ssh_private_key: Optional[str] = None,
        password: Optional[str] = None,
        requests_settings: RequestsSettings = DEFAULT_REQUESTS_SETTINGS,
        ssh_private_key_path: Optional[Union[str, Path]] = None,
        domain: str = ENCORD_DOMAIN,
        **kwargs,
    ) -> EncordUserClient:
        """Creates an instance of EncordUserClient authenticated with private SSH key.
        Accepts the private key content, path to key file, that can be provided as method parameters or as following environment variables:

        * **ENCORD_SSH_KEY**: environment variable with the private key content
        * **ENCORD_SSH_KEY_FILE**: environment variable with the path to the key file

        Args:
            ssh_private_key: the private key content
            password: private key password
            requests_settings: Request settings. Useful default provided
            ssh_private_key_path: the path to the private key file
            domain: The underlying Encord domain to connect to. Only needs to be changed for US or Private Clouds.

        Returns:
            EncordUserClient: A client authenticated with the SSH key.
        """
        if ssh_private_key_path is not None:
            if isinstance(ssh_private_key_path, str):
                ssh_private_key_path = Path(ssh_private_key_path)

            # Expand ~ to the user's home directory
            ssh_private_key_path = ssh_private_key_path.expanduser()

            ssh_private_key = ssh_private_key_path.read_text(encoding="ascii")

        if not ssh_private_key:
            ssh_private_key = get_env_ssh_key()

        config = SshConfig.from_ssh_private_key(
            ssh_private_key, password, requests_settings=requests_settings, domain=domain, **kwargs
        )
        user_config = UserConfig(config)
        querier = Querier(user_config)
        return EncordUserClient(user_config, querier)

    @staticmethod
    def create_with_bearer_token(
        token: str,
        *,
        requests_settings: RequestsSettings = DEFAULT_REQUESTS_SETTINGS,
        domain: str = ENCORD_DOMAIN,
        **kwargs,
    ) -> EncordUserClient:
        """Creates an instance of EncordUserClient authenticated with a bearer token.

        Get a bearer token with :meth:`encord.user_client.EncordUserClient.get_bearer_token` from a client that is
        already authenticated, for example with an SSH key.

        Args:
            token: The bearer token.
            requests_settings: Request settings. Useful default provided.
            domain: The underlying Encord domain to connect to. Only needs to be changed for US or Private Clouds.

        Returns:
            EncordUserClient: A client authenticated with the bearer token.
        """
        config = BearerConfig.from_bearer_token(
            token=token, requests_settings=requests_settings, domain=domain, **kwargs
        )
        user_config = UserConfig(config)
        querier = Querier(user_config)
        return EncordUserClient(user_config, querier)

    @deprecated("0.1.181", ".list_projects()")
    def get_projects(
        self,
        title_eq: Optional[str] = None,
        title_like: Optional[str] = None,
        desc_eq: Optional[str] = None,
        desc_like: Optional[str] = None,
        created_before: Optional[Union[str, datetime]] = None,
        created_after: Optional[Union[str, datetime]] = None,
        edited_before: Optional[Union[str, datetime]] = None,
        edited_after: Optional[Union[str, datetime]] = None,
    ) -> List[Dict]:
        """List either all (if called with no arguments) or matching projects the user has access to.

        Args:
            title_eq: Optional exact title filter.
            title_like: Optional title pattern in SQL `LIKE` syntax, where `%` matches any characters. Matching is
                case-sensitive. For example, `"%cars%"` matches titles that contain "cars".
            desc_eq: Optional exact description filter.
            desc_like: Optional description pattern in SQL `LIKE` syntax, where `%` matches any characters. Matching
                is case-sensitive.
            created_before: Optional filter to only include results created on or before this date. Accepts a
                `datetime` or a date string.
            created_after: Optional filter to only include results created on or after this date. Accepts a
                `datetime` or a date string.
            edited_before: Optional filter to only include results last edited on or before this date. Accepts a
                `datetime` or a date string.
            edited_after: Optional filter to only include results last edited on or after this date. Accepts a
                `datetime` or a date string.

        Returns:
            list of Projects matching filter conditions, with the roles that the current user has on them. Each item
            is a dictionary with `"project"` and `"user_role"` keys.
        """
        properties_filter = self.__validate_filter(locals())
        # a hack to be able to share validation code without too much c&p
        data = self._querier.get_multiple(ProjectWithUserRole, payload={"filter": properties_filter})
        return [{"project": OrmProject(p.project), "user_role": ProjectUserRole(p.user_role)} for p in data]

    def list_projects(
        self,
        title_eq: Optional[str] = None,
        title_like: Optional[str] = None,
        desc_eq: Optional[str] = None,
        desc_like: Optional[str] = None,
        created_before: Optional[Union[str, datetime]] = None,
        created_after: Optional[Union[str, datetime]] = None,
        edited_before: Optional[Union[str, datetime]] = None,
        edited_after: Optional[Union[str, datetime]] = None,
        include_org_access: bool = False,
        tags_anyof: Optional[Union[List[str], List[OrganisationTag]]] = None,
    ) -> Iterable[Project]:
        """List either all (if called with no arguments) or matching projects the user has access to.

        Args:
            title_eq: Optional exact title filter.
            title_like: Optional title pattern in SQL `LIKE` syntax, where `%` matches any characters. Matching is
                case-sensitive. For example, `"%cars%"` matches titles that contain "cars".
            desc_eq: Optional exact description filter.
            desc_like: Optional description pattern in SQL `LIKE` syntax, where `%` matches any characters. Matching
                is case-sensitive.
            created_before: Optional filter to only include results created on or before this date. Accepts a
                `datetime` or a date string.
            created_after: Optional filter to only include results created on or after this date. Accepts a
                `datetime` or a date string.
            edited_before: Optional filter to only include results last edited on or before this date. Accepts a
                `datetime` or a date string.
            edited_after: Optional filter to only include results last edited on or after this date. Accepts a
                `datetime` or a date string.
            include_org_access: if set to true and the calling user is the organization admin, the
              method will return all projects in the organization.
            tags_anyof: optional tag names filter; matches projects having at least one of the tag
                names. Accepts either tag name strings or :class:`encord.orm.project.OrganisationTag` instances.

        Returns:
            Iterable[Project]: The projects that match the filters, as :class:`encord.project.Project` instances.
                Projects are fetched page by page as you iterate.
        """
        tag_names = (
            [t.name if isinstance(t, OrganisationTag) else t for t in tags_anyof] if tags_anyof is not None else None
        )
        properties_filter = ProjectFilterParams.from_dict(self.__validate_filter(locals()))
        properties_filter.include_org_access = include_org_access
        properties_filter.tags_anyof = tag_names
        for row in self._api_client.get_paged_iterator("projects", params=properties_filter, result_type=ProjectDTO):
            querier = Querier(self._config.config, resource_type=TYPE_PROJECT, resource_id=str(row.project_hash))
            client = EncordClientProject(querier=querier, config=self._config.config, api_client=self._api_client)

            yield Project(
                client=client,
                project_instance=row,
                ontology=None,  # lazy-load
                api_client=self._api_client,
            )

    def list_organisation_tags(self) -> List[OrganisationTag]:
        """List all tags defined in the Organization.

        Returns:
            List[OrganisationTag]: All tags in the organization. Each can be attached to projects or to
            storage folders.
        """
        return self._api_client.get(
            ORGANISATION_TAGS_PATH,
            params=None,
            result_type=Page[OrganisationTag],
        ).results

    @deprecated(version="0.1.205", alternative=".list_organisation_tags")
    def list_project_tags(self) -> List[OrganisationTag]:
        """DEPRECATED: Renamed to :meth:`encord.user_client.EncordUserClient.list_organisation_tags`, which returns
        the same tags, because tags are defined at organization level and can also be attached to storage folders.

        Returns:
            List[OrganisationTag]: All tags in the organization.
        """
        return self.list_organisation_tags()

    def create_organisation_tag(self, name: str, description: Optional[str] = None) -> OrganisationTag:
        """Create a new tag in the Organization.

        Organization tags can be attached to projects, with :meth:`encord.project.Project.add_organisation_tag`, or to
        storage folders, in the Encord app. Requires the caller to be an organization admin (the
        ``tags.manage`` permission).

        Args:
            name: Name of the tag. Must be unique within the organization.
            description: Optional free-text description of the tag.

        Returns:
            OrganisationTag: The newly created tag.

        Raises:
            encord.exceptions.ResourceExistsError: A tag with this name already exists.
            encord.exceptions.AuthorisationError: The caller is not an organization admin.
        """
        return self._api_client.post(
            ORGANISATION_TAGS_PATH,
            params=None,
            payload=CreateOrganisationTagPayload(name=name, description=description),
            result_type=OrganisationTag,
        )

    def delete_organisation_tag(
        self,
        tag: Optional[OrganisationTag] = None,
        *,
        tag_name: Optional[str] = None,
        tag_uuid: Optional[Union[UUID, str]] = None,
    ) -> None:
        """Delete a tag from the Organization.

        Pass the tag itself, or exactly one of ``tag_name`` or ``tag_uuid``. This detaches the tag from every
        project and storage folder it is attached to. Requires the caller to be an organization admin (the
        ``tags.manage`` permission).

        Args:
            tag: The tag to delete, as returned by ``create_organisation_tag`` or ``list_organisation_tags``.
            tag_name: Name of the tag to delete.
            tag_uuid: Unique identifier of the tag to delete.

        Raises:
            ValueError: If the tag is not identified by exactly one of ``tag``, ``tag_name`` or ``tag_uuid``.
            TypeError: ``tag`` is not an :class:`encord.orm.project.OrganisationTag`.
            encord.exceptions.ResourceNotFoundError: No tag with this name or UUID exists in the organization.
            encord.exceptions.AuthorisationError: The caller is not an organization admin.
        """
        resolved_uuid = resolve_organisation_tag_uuid(self._api_client, tag=tag, tag_name=tag_name, tag_uuid=tag_uuid)
        self._api_client.delete(f"{ORGANISATION_TAGS_PATH}/{resolved_uuid}", params=None, result_type=None)

    def create_project(
        self,
        project_title: str,
        dataset_hashes: List[str],
        project_description: str = "",
        ontology_hash: str = "",
        workflow_settings: ProjectWorkflowSettings = ManualReviewWorkflowSettings(),
        workflow_template_hash: Optional[str] = None,
        settings: Optional[ProjectSettings] = None,
    ) -> str:
        """Creates a new Project and returns its uid ('project_hash')

        Args:
            project_title: the title of the Project
            dataset_hashes: a list of the Dataset uids that the project will use
            project_description: the optional description of the project
            ontology_hash: the uid of an Ontology to be used. If omitted, a new empty Ontology will be created
            workflow_settings: selects and configures the type of the quality control Workflow to use, See :class:`encord.orm.project.ProjectWorkflowSettings` for details. If omitted, :class:`encord.orm.project.ManualReviewWorkflowSettings` is used.
            workflow_template_hash: Project is created using a Workflow based on the template provided. If omitted, the project will be created using the default standard workflow.
            settings: the project settings to apply, see :class:`encord.orm.project.ProjectSettings` for details. If omitted, the project is created with the default settings.

        Returns:
            the uid of the Project.
        """
        project: Dict[str, Any] = {
            "title": project_title,
            "description": project_description,
            "dataset_hashes": dataset_hashes,
            "workflow_type": ProjectWorkflowType.MANUAL_QA.value,
        }
        if isinstance(workflow_settings, BenchmarkQaWorkflowSettings):
            project["workflow_type"] = ProjectWorkflowType.BENCHMARK_QA.value
            project["source_projects"] = workflow_settings.source_projects
        if ontology_hash and len(ontology_hash):
            project["ontology_hash"] = ontology_hash

        if workflow_template_hash is not None:
            project["workflow_template_id"] = workflow_template_hash

        settings_payload = settings.model_dump(exclude_none=True) if settings is not None else {}
        if settings_payload:
            project["settings"] = settings_payload

        return self._querier.basic_setter(OrmProject, uid=None, payload=project)

    def create_project_v3(
        self,
        project_title: str,
        dataset_hashes: Optional[Sequence[Union[str, UUID]]] = None,
        project_description: str = "",
        ontology_hash: Optional[Union[str, UUID]] = None,
    ) -> str:
        """Create a project with the default Workflow V3 workflow.

        Workflow V3 project creation must be enabled for your workspace.

        Args:
            project_title: Title of the project.
            dataset_hashes: Existing datasets to attach. Omit to create a project without data.
            project_description: Description of the project.
            ontology_hash: Existing ontology to use. Omit to create an empty ontology.

        Returns:
            The project ID. You can load the project with `get_project()` while
            data from attached datasets enters the workflow in the background.
        """
        result = self._api_client.post(
            "projects",
            params=None,
            payload=_CreateProjectV3Payload(
                title=project_title,
                description=project_description,
                dataset_ids=[convert_to_uuid(dataset_hash) for dataset_hash in dataset_hashes]
                if dataset_hashes is not None
                else None,
                ontology_id=convert_to_uuid(ontology_hash) if ontology_hash is not None else None,
            ),
            result_type=_CreateProjectV3Result,
            allow_retries=False,
        )
        return str(result.project_id)

    @deprecated("0.1.98", ".get_dataset()")
    def get_dataset_client(
        self,
        dataset_hash: str,
        dataset_access_settings: DatasetAccessSettings = DEFAULT_DATASET_ACCESS_SETTINGS,
        **kwargs,
    ) -> EncordClientDataset:
        """DEPRECATED - prefer using :meth:`encord.user_client.EncordUserClient.get_dataset` instead."""
        if isinstance(dataset_hash, UUID):
            dataset_hash = str(dataset_hash)

        return EncordClientDataset(
            querier=Querier(
                self._config.config,
                resource_type=TYPE_DATASET,
                resource_id=dataset_hash,
            ),
            config=self._config.config,
            dataset_access_settings=dataset_access_settings,
            api_client=self._api_client,
        )

    @deprecated("0.1.98", ".get_project()")
    def get_project_client(
        self,
        project_hash: str,
        **kwargs,
    ) -> EncordClientProject:
        """DEPRECATED - prefer using :meth:`encord.user_client.EncordUserClient.get_project` instead."""
        if isinstance(project_hash, UUID):
            project_hash = str(project_hash)

        return EncordClientProject(
            querier=Querier(
                self._config.config,
                resource_type=TYPE_PROJECT,
                resource_id=project_hash,
            ),
            config=self._config.config,
            api_client=self._api_client,
        )

    def create_project_from_cvat_start(
        self,
        *,
        import_method: ImportMethod,
        dataset_name: str,
        review_mode: ReviewMode,
        transform_bounding_boxes_to_polygons: bool,
    ) -> UUID:
        """Start importing a CVAT project into Encord. This is the first part of a two-step import process.
        Export your CVAT project with the "CVAT for images 1.1" option and use this function to begin
        importing your images and annotations. Ensure that the "Save images" checkbox is enabled when
        exporting from CVAT.

        Args:
            import_method: The chosen import method. Currently, only LocalImport is supported.
            dataset_name: The name of the dataset that will be created.
            review_mode: Set how much interaction is needed from the labeler and reviewer for the CVAT labels. See the `ReviewMode` documentation for more details.
            transform_bounding_boxes_to_polygons: If True, all instances of CVAT bounding boxes will be converted to polygons in the final Encord project.

        Returns:
            UUID: A unique identifier for tracking the import process.

        Raises:
            ValueError: If the CVAT directory has an invalid format or if a non-LocalImport method is used.
        """
        if not isinstance(import_method, LocalImport):
            raise ValueError("Only local imports are currently supported ")

        cvat_directory_path = import_method.file_path

        directory_path = Path(cvat_directory_path)
        images_directory_path = directory_path.joinpath("images")

        if images_directory_path not in list(directory_path.iterdir()):
            raise ValueError("The expected directory 'images' was not found.")

        annotations_file_path = directory_path.joinpath("annotations.xml")

        if not annotations_file_path.is_file():
            raise ValueError(f"The file `{annotations_file_path}` does not exist.")

        with annotations_file_path.open("rb") as f:
            annotations_bytes = f.read()
            annotations_str = annotations_bytes.decode("utf-8")
            annotations_base64 = base64.b64encode(annotations_bytes).decode("utf-8")

        images_paths, used_base_path = self.__get_images_paths(
            annotations_str,
            images_directory_path,
        )

        log.info("Starting image upload.")

        successful_uploads = upload_to_signed_url_list(
            file_paths=images_paths,
            config=self._config,
            api_client=self._api_client,
            upload_item_type=StorageItemType.IMAGE,
            cloud_upload_settings=CloudUploadSettings(),
        )

        if len(images_paths) != len(successful_uploads):
            raise RuntimeError("Could not upload all the images successfully. Aborting CVAT upload.")

        image_title_to_image = {
            str(image_path.relative_to(used_base_path)): {
                "data_hash": successful_upload["data_hash"],
                "file_link": successful_upload["file_link"],
                "title": successful_upload["title"],
            }
            for image_path, successful_upload in zip(
                images_paths,
                successful_uploads,
            )
        }

        log.info("Image upload completed.")

        # This is a bit hacky, but allows more flexibility for CVAT project imports
        if import_method.map_filename_to_cvat_name:
            image_title_to_image = {
                import_method.map_filename_to_cvat_name(key): value for key, value in image_title_to_image.items()
            }

        log.info("Starting project import. This may take a few minutes.")

        dataset_hash = self.create_dataset(
            dataset_name,
            StorageLocation.CORD_STORAGE,
        ).dataset_hash

        cvat_import_uuid = self._api_client.post(
            "projects/cvat-import",
            payload=CvatImportStartPayload(
                annotations_base64=annotations_base64,
                dataset_uuid=UUID(dataset_hash),
                review_mode=CvatReviewMode(review_mode),
                data=[
                    CvatImportDataItem(
                        data_path=data_path,
                        data_link=data["file_link"],
                        title=data["title"],
                    )
                    for data_path, data in image_title_to_image.items()
                ],
                transform_bounding_boxes_to_polygons=transform_bounding_boxes_to_polygons,
            ),
            params=None,
            result_type=UUID,
            allow_retries=False,
        )

        return cvat_import_uuid

    def create_project_from_cvat_get_result(
        self,
        cvat_import_uuid: UUID,
        *,
        timeout_seconds: int = 1 * 24 * 60 * 60,  # 1 day
    ) -> Union[CvatImporterSuccess, CvatImporterError]:
        """Check the status and get the result of a CVAT import process. This is the second part of the
        two-step import process.

        Args:
            cvat_import_uuid: The UUID returned by create_project_from_cvat_start.
            timeout_seconds: Maximum time in seconds to wait for the import to complete. Defaults to 24 hours. The method polls the server periodically during this time.

        Returns:
            Union[CvatImporterSuccess, CvatImporterError]: The result of the import process.
            - CvatImporterSuccess: Contains project_hash, dataset_hash, and any issues if the import succeeded.
            - CvatImporterError: Contains any issues if the import failed.

        Raises:
            ValueError: If the server returns an unexpected status or invalid response structure.
        """
        failed_requests_count = 0
        polling_start_timestamp = time.perf_counter()

        while True:
            try:
                polling_elapsed_seconds = ceil(time.perf_counter() - polling_start_timestamp)
                polling_available_seconds = max(0, timeout_seconds - polling_elapsed_seconds)

                log.info(f"create_project_from_cvat_get_result started polling call {polling_elapsed_seconds=}")
                tmp_res = self._api_client.get(
                    f"projects/cvat-import/{cvat_import_uuid}",
                    params=CvatImportGetResultParams(
                        timeout_seconds=min(
                            polling_available_seconds,
                            CVAT_LONG_POLLING_MAX_REQUEST_TIME_SECONDS,
                        ),
                    ),
                    result_type=CvatImportGetResultResponse,
                )

                if tmp_res.status == CvatImportGetResultLongPollingStatus.DONE:
                    log.info(f"cvat import job completed with cvat_import_uuid={cvat_import_uuid}.")

                polling_elapsed_seconds = ceil(time.perf_counter() - polling_start_timestamp)
                polling_available_seconds = max(0, timeout_seconds - polling_elapsed_seconds)

                if polling_available_seconds == 0 or tmp_res.status in [
                    CvatImportGetResultLongPollingStatus.DONE,
                    CvatImportGetResultLongPollingStatus.ERROR,
                ]:
                    res = tmp_res
                    break

                failed_requests_count = 0
            except (requests.exceptions.RequestException, encord.exceptions.RequestException):
                failed_requests_count += 1

                if failed_requests_count >= CVAT_LONG_POLLING_RESPONSE_RETRY_N:
                    raise

                time.sleep(CVAT_LONG_POLLING_SLEEP_ON_FAILURE_SECONDS)

        if res.status == CvatImportGetResultLongPollingStatus.DONE:
            if res.project_uuid is None:
                raise ValueError(f"{res.project_uuid=}, res.project_uuid should not be None with DONE status")

            if res.issues is None:
                raise ValueError(f"{res.issues=}, res.issues should not be None with DONE status")

            return CvatImporterSuccess(
                project_hash=str(res.project_uuid),
                dataset_hash=str(list(self.get_project(res.project_uuid).list_datasets())[0]),
                issues=Issues.from_dict(res.issues),
            )
        elif res.status == CvatImportGetResultLongPollingStatus.ERROR:
            if res.issues is None:
                raise ValueError(f"{res.issues=}, res.issues should not be None with DONE status")

            return CvatImporterError(
                issues=Issues.from_dict(res.issues),
            )
        else:
            raise ValueError(f"{res.status=}, only DONE and ERROR status is expected after successful long polling")

    def create_project_from_cvat(
        self,
        import_method: ImportMethod,
        dataset_name: str,
        review_mode: ReviewMode = ReviewMode.LABELLED,
        *,
        transform_bounding_boxes_to_polygons=False,
        timeout_seconds: int = 1 * 24 * 60 * 60,  # 1 day
    ) -> Union[CvatImporterSuccess, CvatImporterError]:
        """Create a new Encord project from a CVAT export. This method combines the two-step import process
        (create_project_from_cvat_start and create_project_from_cvat_get_result) into a single call.
        Export your CVAT project with the "CVAT for images 1.1" option and use this function to import
        your images and annotations. Ensure that the "Save images" checkbox is enabled when exporting
        from CVAT.

        Args:
            import_method: The chosen import method. Currently, only LocalImport is supported.
            dataset_name: The name of the dataset that will be created.
            review_mode: Set how much interaction is needed from the labeler and reviewer for the CVAT labels. See the `ReviewMode` documentation for more details. Defaults to ReviewMode.LABELLED.
            transform_bounding_boxes_to_polygons: If True, all instances of CVAT bounding boxes will be converted to polygons in the final Encord project. Defaults to False.
            timeout_seconds: Maximum time in seconds to wait for the import to complete. Defaults to 24 hours. The method polls the server periodically during this time.

        Returns:
            Union[CvatImporterSuccess, CvatImporterError]: The result of the import process.
            - CvatImporterSuccess: Contains project_hash, dataset_hash, and any issues if the import succeeded.
            - CvatImporterError: Contains any issues if the import failed.

        Raises:
            ValueError: If the CVAT directory has an invalid format, if a non-LocalImport method is used, or if the server returns an unexpected status.
        """
        return self.create_project_from_cvat_get_result(
            cvat_import_uuid=self.create_project_from_cvat_start(
                import_method=import_method,
                dataset_name=dataset_name,
                review_mode=review_mode,
                transform_bounding_boxes_to_polygons=transform_bounding_boxes_to_polygons,
            ),
            timeout_seconds=timeout_seconds,
        )

    def __get_images_paths(
        self,
        annotations_str: str,
        images_directory_path: Path,
    ) -> Tuple[List[Path], Path]:
        meta_tags = [x.tag for x in ET.fromstring(annotations_str).find("meta") or []]

        if CvatExportType.PROJECT.value in meta_tags:
            default_path = images_directory_path.joinpath("default")

            if default_path not in list(images_directory_path.iterdir()):
                raise ValueError("The expected directory 'default' was not found.")

            used_base_path = default_path
            # NOTE: it is possible that here we also need to use the __get_recursive_image_paths
            images = list(default_path.iterdir())

        elif CvatExportType.TASK.value in meta_tags:
            used_base_path = images_directory_path
            images = self.__get_recursive_image_paths(images_directory_path)

        else:
            raise ValueError(
                "Neither the 'project' nor the 'task' field was found in the CVAT annotations' 'meta' "
                "field. The annotation file is likely ill-formed."
            )

        if not images:
            raise ValueError("No images found in the provided data folder.")

        return images, used_base_path

    @staticmethod
    def __get_recursive_image_paths(images_directory_path: Path) -> List[Path]:
        """Recursively get all the images in all the sub folders."""
        return [file for file in images_directory_path.glob("**/*") if file.is_file()]

    def get_cloud_integrations(
        self,
        filter_integration_uuids: Optional[Union[List[UUID], List[str], List[Union[UUID, str]]]] = None,
        filter_integration_titles: Optional[List[str]] = None,
        include_org_access: bool = False,
    ) -> List[CloudIntegration]:
        """List either all (if called with no arguments) or matching cloud integrations the user has access to.

        If `filter_integration_uuids` and `filter_integration_titles` are both provided, the method returns
        the integrations that match both of the filters.

        Args:
            filter_integration_uuids: optional list of integration UUIDs to include.
            filter_integration_titles: optional list of integration titles to include (exact match).
            include_org_access: if set to true and the calling user is the organization admin, the
              method will return all cloud integrations in the organization.
        """
        if filter_integration_uuids is not None:
            filter_integration_uuids = [UUID(x) if isinstance(x, str) else x for x in filter_integration_uuids]
        return [
            CloudIntegration(
                id=str(x.integration_uuid),
                title=x.title,
            )
            for x in self._api_client.get(
                "cloud-integrations",
                params=GetCloudIntegrationsParams(
                    filter_integration_uuids=filter_integration_uuids,
                    filter_integration_titles=filter_integration_titles,
                    include_org_access=include_org_access,
                ),
                result_type=GetCloudIntegrationsResponse,
            ).result
        ]

    def get_ontologies(
        self,
        title_eq: Optional[str] = None,
        title_like: Optional[str] = None,
        desc_eq: Optional[str] = None,
        desc_like: Optional[str] = None,
        created_before: Optional[Union[str, datetime]] = None,
        created_after: Optional[Union[str, datetime]] = None,
        edited_before: Optional[Union[str, datetime]] = None,
        edited_after: Optional[Union[str, datetime]] = None,
        include_org_access: bool = False,
    ) -> List[Dict]:
        """List either all (if called with no arguments) or matching ontologies the user has access to.

        Args:
            title_eq: Optional exact title filter.
            title_like: Optional title pattern in SQL `LIKE` syntax, where `%` matches any characters. Matching is
                case-sensitive. For example, `"%cars%"` matches titles that contain "cars".
            desc_eq: Optional exact description filter.
            desc_like: Optional description pattern in SQL `LIKE` syntax, where `%` matches any characters. Matching
                is case-sensitive.
            created_before: Optional filter to only include results created on or before this date. Accepts a
                `datetime` or a date string.
            created_after: Optional filter to only include results created on or after this date. Accepts a
                `datetime` or a date string.
            edited_before: Optional filter to only include results last edited on or before this date. Accepts a
                `datetime` or a date string.
            edited_after: Optional filter to only include results last edited on or after this date. Accepts a
                `datetime` or a date string.
            include_org_access: if set to true and the calling user is the organization admin, the
              method will return all ontologies in the organization.

        Returns:
            list of ontologies matching filter conditions, with the roles that the current user has on them. Each item
            is a dictionary with `"ontology"` and `"user_role"` keys. If include_org_access is set to
            True, some of the ontologies may have a `None` value for the `"user_role"` key.
        """
        properties_filter = OntologiesFilterParams.from_dict(self.__validate_filter(locals()))
        properties_filter.include_org_access = include_org_access
        page = self._api_client.get("ontologies", params=properties_filter, result_type=Page[OntologyWithUserRole])

        # a hack to be able to share validation code without too much c&p
        retval: List[Dict] = []
        for row in page.results:
            retval.append(
                {
                    "ontology": Ontology._from_api_payload(row, self._api_client),
                    "user_role": row.user_role,
                }
            )
        return retval

    def create_ontology(
        self,
        title: str,
        description: str = "",
        structure: Optional[OntologyStructure] = None,
    ) -> Ontology:
        """Creates a new ontology with the given title, description, and structure.

        Args:
        title (str): The title of the ontology.
        description (str, optional): A brief description of the ontology. Defaults to an empty string.
        structure (Optional[OntologyStructure], optional): The structural definition of the ontology. If not provided, a default structure is used.

        Returns:
        Ontology: The newly created ontology object.

        Raises:
        ValueError: If the provided structure contains a classification without any attributes.
        """
        try:
            structure_dict = structure.to_dict() if structure else OntologyStructure().to_dict()
        except ValueError as e:
            raise ValueError("Can't create an Ontology containing a Classification without any attributes. " + str(e))

        payload = CreateOrUpdateOntologyPayload(
            title=title,
            description=description,
            editor=structure_dict,
        )

        ontology = self._api_client.post(
            "ontologies",
            payload=payload,
            params=None,
            result_type=OntologyWithUserRole,
            allow_retries=False,
        )

        return Ontology._from_api_payload(ontology, self._api_client)

    def __validate_filter(self, properties_filter: Dict) -> Dict:
        if not isinstance(properties_filter, dict):
            raise ValueError("Filter should be a dictionary")

        valid_filters = set([f.value for f in ListingFilter])

        ret = dict()

        # be relaxed with what we receive: translate raw strings to enum values
        for clause, val in properties_filter.items():
            if val is None:
                continue

            if isinstance(clause, str):
                if clause in valid_filters:
                    clause = ListingFilter(clause)
                else:
                    continue
            elif not isinstance(clause, ListingFilter):
                continue

            if clause.value.endswith("before") or clause.value.endswith("after"):
                if isinstance(val, str):
                    val = parse_datetime(val)
                if isinstance(val, datetime):
                    val = val.isoformat()
                else:
                    raise ValueError(f"Value for {clause.name} filter should be a datetime")

            ret[clause.value] = val

        return ret

    def list_groups(self) -> Iterator[Group]:
        """List all groups belonging to the user's current organization.

        Returns:
            Iterator[Group]: The groups in the organization. See
            :class:`encord.group.Group` for details.
        """
        return Group._list_groups(self._api_client)

    def create_group(self, name: str, description: str = "") -> Group:
        """Create a new group in the user's current organization.

        The calling user is automatically added as a manager of the new group.

        Args:
            name: The name of the group.
            description: An optional description of the group.

        Returns:
            Group: The newly created group. See :class:`encord.group.Group` for details.
        """
        return Group._create_group(self._api_client, name, description)

    def get_group(self, group_hash: Union[str, UUID]) -> Group:
        """Get a group by its unique identifier (UUID).

        Args:
            group_hash: The unique identifier of the group to retrieve.

        Returns:
            Group: The group. See :class:`encord.group.Group` for details.

        Raises:
            ValueError: If ``group_hash`` is a badly formed UUID.
            :class:`encord.exceptions.ResourceNotFoundError`: If no group with the given
                UUID exists in the organization.
        """
        if isinstance(group_hash, str):
            group_hash = UUID(group_hash)
        return Group._get_group(self._api_client, group_hash)

    def delete_group(self, group_hash: Union[str, UUID]) -> None:
        """Delete a group and revoke any access it granted to projects and other resources.

        Args:
            group_hash: The unique identifier of the group to delete.

        Returns:
            None

        Raises:
            ValueError: If ``group_hash`` is a badly formed UUID.
        """
        if isinstance(group_hash, str):
            group_hash = UUID(group_hash)
        Group._delete_group(self._api_client, group_hash)

    def list_organisation_users(self) -> List[OrganisationUser]:
        """List the users of the current organization.

        Results are scoped by your permissions and the organization's settings,
        so you may see a subset of the organization's members.

        Returns:
            List[OrganisationUser]: The organization's users, including their
            organization role and member type.
        """
        page = self._api_client.get(
            "organisation/users",
            params=None,
            result_type=Page[OrganisationUser],
        )
        return page.results

    def add_organisation_user(
        self,
        email: str,
        *,
        role_mnemonic_name: OrganisationUserRoleName,
        member_type: OrganisationMemberType,
    ) -> None:
        """Add a user to the current organization.

        The user is added to the organization immediately; there is no
        invitation acceptance step. If the email does not belong to an existing
        Encord account, the backend creates the account and sends the user an
        onboarding email to set their password. If the account already exists,
        no email is sent.

        Args:
            email: The email address of the user to add.
            role_mnemonic_name: Mnemonic name of the organization role to assign,
                one of ``"ADMIN"``, ``"MEMBER"``, ``"TASKER"`` or ``"WORKFORCE_MANAGER"``.
            member_type: Whether the user is an ``"internal"`` member of your
                organization or an ``"external"`` collaborator (e.g. from another
                company). Only internal members can hold the ``"ADMIN"`` role.

        Returns:
            None

        Raises:
            ResourceExistsError: If the user is already a member of the organization.
                Callers that only need to ensure the membership exists can treat this
                as a success.
        """
        payload = AddOrganisationUserPayload(
            email=email,
            role_mnemonic_name=role_mnemonic_name,
            member_type=member_type,
        )
        self._api_client.post(
            "organisation/users",
            params=None,
            payload=payload,
            result_type=None,
        )

    def remove_organisation_user(self, email: str) -> None:
        """Remove a user from the current organization.

        The user's organization membership is deleted immediately, and
        unassignment of the organization's resources from the user is scheduled.

        Args:
            email: The email address of the user to remove.

        Raises:
            ResourceNotFoundError: If no Encord account exists for the email.
        """
        self._api_client.delete(
            f"organisation/users/{urllib.parse.quote(email, safe='')}",
            params=None,
            result_type=None,
        )

    def deidentify_dicom_files_start(
        self,
        dicom_urls: List[str],
        integration_hash: str,
        redact_dicom_tags: bool = True,
        redact_pixels_mode: DeidentifyRedactTextMode = DeidentifyRedactTextMode.REDACT_NO_TEXT,
        save_conditions: Optional[List[SaveDeidentifiedDicomCondition]] = None,
        upload_dir: Optional[str] = None,
    ) -> UUID:
        """Initiate the DICOM files deidentification process.

        This method starts the deidentification job for the specified DICOM files and returns
        a UUID that can be used to track and retrieve the deidentification job results.

        Args:
            dicom_urls: A list of URLs pointing to DICOM files to be deidentified.
            integration_hash: Integration hash for the external storage integration.
            redact_dicom_tags: Flag to enable or disable DICOM tags redaction. Defaults to True.
            redact_pixels_mode: Policy for redacting text in pixel data.
                Defaults to DeidentifyRedactTextMode.REDACT_NO_TEXT.
            save_conditions: Optional list of conditions that must be met for
                a deidentified DICOM file to be saved.
            upload_dir: Optional directory for uploading deidentified files.
                If None, files will be uploaded to the same directory as source files.

        Returns:
            A UUID representing the initiated deidentification job,
            which can be used to retrieve job results.
        """
        if save_conditions is None:
            save_conditions_api = None
        else:
            save_conditions_api = [
                DicomDeIdSaveCondition(
                    value=x.value,
                    condition_type=DicomDeIdSaveConditionType[x.condition_type.value],
                    dicom_tag=x.dicom_tag,
                )
                for x in save_conditions
            ]

        dicom_deid_uuid = self._api_client.post(
            "dicom-deidentification",
            payload=DicomDeIdStartPayload(
                integration_uuid=uuid.UUID(integration_hash),
                dicom_urls=dicom_urls,
                redact_dicom_tags=redact_dicom_tags,
                redact_pixels_mode=DicomDeIdRedactTextMode[redact_pixels_mode.name],
                save_conditions=save_conditions_api,
                upload_dir=upload_dir,
            ),
            params=None,
            result_type=UUID,
            allow_retries=False,
        )

        return dicom_deid_uuid

    def deidentify_dicom_files_get_result(
        self,
        dicom_deid_uuid: UUID,
        *,
        timeout_seconds: int = 1 * 24 * 60 * 60,  # 1 day
    ) -> List[str]:
        """Retrieve the results of a DICOM deidentification job.

        This method polls the server to check the status of a previously initiated
        DICOM deidentification job and returns the URLs of deidentified files
        when the job is complete.

        Args:
            dicom_deid_uuid: The UUID of the deidentification job returned by deidentify_dicom_files_start(...).
            timeout_seconds: Maximum time to wait for job completion. Defaults to 1 day (86400 seconds).

        Returns:
            A list of URLs pointing to the deidentified DICOM files.
        """
        failed_requests_count = 0
        polling_start_timestamp = time.perf_counter()

        while True:
            try:
                polling_elapsed_seconds = ceil(time.perf_counter() - polling_start_timestamp)
                polling_available_seconds = max(0, timeout_seconds - polling_elapsed_seconds)

                log.info(f"deidentify_dicom_files_get_result started polling call {polling_elapsed_seconds=}")
                tmp_res = self._api_client.get(
                    f"dicom-deidentification/{dicom_deid_uuid}",
                    params=DicomDeIdGetResultParams(
                        timeout_seconds=min(
                            polling_available_seconds,
                            DICOM_DEID_LONG_POLLING_MAX_REQUEST_TIME_SECONDS,
                        ),
                    ),
                    result_type=DicomDeIdGetResultResponse,
                )

                if tmp_res.status == DicomDeIdGetResultLongPollingStatus.DONE:
                    log.info(f"dicom deidentification job completed with {dicom_deid_uuid=}.")

                polling_elapsed_seconds = ceil(time.perf_counter() - polling_start_timestamp)
                polling_available_seconds = max(0, timeout_seconds - polling_elapsed_seconds)

                if polling_available_seconds == 0 or tmp_res.status in [
                    DicomDeIdGetResultLongPollingStatus.DONE,
                    DicomDeIdGetResultLongPollingStatus.ERROR,
                ]:
                    res = tmp_res
                    break

                failed_requests_count = 0
            except (requests.exceptions.RequestException, encord.exceptions.RequestException):
                failed_requests_count += 1

                if failed_requests_count >= DICOM_DEID_LONG_POLLING_RESPONSE_RETRY_N:
                    raise

                time.sleep(DICOM_DEID_LONG_POLLING_SLEEP_ON_FAILURE_SECONDS)

        if res.status == DicomDeIdGetResultLongPollingStatus.DONE:
            if res.urls is None:
                raise ValueError(f"{type(res.urls)=}, res.urls should not be None with DONE status")

            return res.urls
        elif res.status == DicomDeIdGetResultLongPollingStatus.ERROR:
            raise ValueError(f"dicom deidentification job failed, {dicom_deid_uuid=}, please contact support")
        else:
            raise ValueError(f"{res.status=}, only DONE and ERROR status is expected after successful long polling")

    def deidentify_dicom_files(
        self,
        dicom_urls: List[str],
        integration_hash: str,
        redact_dicom_tags: bool = True,
        redact_pixels_mode: DeidentifyRedactTextMode = DeidentifyRedactTextMode.REDACT_NO_TEXT,
        save_conditions: Optional[List[SaveDeidentifiedDicomCondition]] = None,
        upload_dir: Optional[str] = None,
    ) -> List[str]:
        """Deidentify DICOM files in external storage.
        Given links to DICOM files pointing to AWS, GCP, AZURE or OTC, for example:
        [ "https://s3.region-code.amazonaws.com/bucket-name/dicom-file-input.dcm" ]
        Function executes deidentification on those files, it removes all
        DICOM tags (https://dicom.nema.org/medical/Dicom/2017e/output/chtml/part06/chapter_6.html)
        from metadata except for:

        * x00080018 SOPInstanceUID
        * x00100010 PatientName
        * x00180050 SliceThickness
        * x00180088 SpacingBetweenSlices
        * x0020000d StudyInstanceUID
        * x0020000e SeriesInstanceUID
        * x00200032 ImagePositionPatient
        * x00200037 ImageOrientationPatient
        * x00280008 NumberOfFrames
        * x00281050 WindowCenter
        * x00281051 WindowWidth
        * x00520014 ALinePixelSpacing

        Args:
            dicom_urls: a list of urls to DICOM files, for example: `[ "https://s3.region-code.amazonaws.com/bucket-name/dicom-file-input.dcm" ]`
            integration_hash: integration_hash parameter of Encord platform external storage integration
            redact_dicom_tags: Specifies if DICOM tags redaction should be enabled.
            redact_pixels_mode: Specifies which text redaction policy should be applied to pixel data.
            save_conditions: Specifies a list of conditions which all have to be true for DICOM deidentified file to be saved.
            upload_dir: Specifies a directory that files will be uploaded to. By default, set to None, deidentified files will be uploaded to the same directory as source files.

        Returns:
            Function returns list of links pointing to deidentified DICOM files,
            those will be saved to the same bucket and the same directory
            as original files with prefix ( deid_{timestamp}_ ).
            Example output:
            `[ "https://s3.region-code.amazonaws.com/bucket-name/deid_167294769118005312_dicom-file-input.dcm" ]`

        """
        return self.deidentify_dicom_files_get_result(
            dicom_deid_uuid=self.deidentify_dicom_files_start(
                dicom_urls=dicom_urls,
                integration_hash=integration_hash,
                redact_dicom_tags=redact_dicom_tags,
                redact_pixels_mode=redact_pixels_mode,
                save_conditions=save_conditions,
                upload_dir=upload_dir,
            )
        )

    def create_storage_folder(
        self,
        name: str,
        description: Optional[str] = None,
        client_metadata: Optional[Dict[str, Any]] = None,
        parent_folder: Optional[Union[StorageFolder, UUID]] = None,
        cloud_synced_folder_params: Optional[CloudSyncedFolderParams] = None,
    ) -> StorageFolder:
        """Create a new storage folder.

        Args:
            name: The name of the folder.
            description: The description of the folder.
            client_metadata: Optional arbitrary metadata to be associated with the folder. Should be a dictionary
                that is JSON-serializable.
            parent_folder: The parent folder of the folder; or `None` if the folder is to be created at the root level.
            cloud_synced_folder_params: Passing this will create cloud synced folder, leaving this a `None` will create
                a normal folder for further data uploads.

        Returns:
            The created storage folder. See :class:`encord.storage.StorageFolder` for details.
        """
        return StorageFolder._create_folder(
            api_client=self._api_client,
            name=name,
            description=description,
            client_metadata=client_metadata,
            parent_folder=parent_folder,
            cloud_synced_folder_params=cloud_synced_folder_params,
        )

    def get_storage_folder(self, folder_uuid: Union[UUID, str]) -> StorageFolder:
        """Get a storage folder by its UUID.

        Args:
            folder_uuid: The UUID of the folder to retrieve.

        Returns:
            The storage folder. See :class:`encord.storage.StorageFolder` for details.

        Raises:
            ValueError: If `folder_uuid` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the folder with the given UUID does not exist or
                the user does not have access to it.
        """
        if isinstance(folder_uuid, str):
            folder_uuid = UUID(folder_uuid)
        return StorageFolder._get_folder(self._api_client, folder_uuid)

    def get_storage_item(self, item_uuid: Union[UUID, str], sign_url: bool = False) -> StorageItem:
        """Get a storage item by its unique identifier.

        Args:
            item_uuid: The UUID of the item to retrieve.
            sign_url: If `True`, pre-fetch a signed URL for the item (otherwise the URL will be signed on demand).

        Returns:
            The storage item. See :class:`encord.storage.StorageItem` for details.

        Raises:
            ValueError: If `item_uuid` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the item with the given UUID does not exist or
                the user does not have access to it.
        """
        if isinstance(item_uuid, str):
            item_uuid = UUID(item_uuid)
        return StorageItem._get_item(self._api_client, item_uuid, sign_url)

    def get_storage_items(
        self,
        item_uuids: Sequence[Union[UUID, str]],
        sign_url: bool = False,
    ) -> List[StorageItem]:
        """Get storage items by their UUIDs, in bulk. Useful for retrieving multiple items at once, e.g. when getting
        items pointed to by :attr:`encord.orm.dataset.DataRow.backing_item_uuid` for all data rows of a dataset.

        Args:
            item_uuids: list of UUIDs of items to retrieve. Can be a list of strings or a list of UUID objects.
            sign_url: If `True`, pre-fetch a signed URLs for the items (otherwise the URLs will be signed on demand).

        Returns:
            A list of storage items. See :class:`encord.storage.StorageItem` for details. Items will be in the same order as `item_uuids` in the request

        Raises:
            ValueError: If any of the item uuids is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If some of the items with the given UUIDs do not exist or
                the user does not have access to them.
        """
        internal_item_uuids: List[UUID] = [UUID(item) if isinstance(item, str) else item for item in item_uuids]
        return StorageItem._get_items(self._api_client, internal_item_uuids, sign_url)

    def query_storage_items(
        self,
        query: CurationQuery,
        *,
        get_signed_urls: bool = False,
        include_client_metadata: bool = False,
        page_size: Optional[int] = None,
    ) -> Iterator[StorageItem]:
        """Lists the storage items that match a query, fetching a page at a time as you iterate.

        **Early access:** part of the Curation beta; it may change before general availability.

        Recently deleted files are left out, so this can yield fewer items than :meth:`count_storage_items` reports
        for the same query.

        Example:
            >>> # The 1,000 files most similar to a description, most similar first.
            >>> from encord.beta.curation_query import CurationQuery, RankBy, Scope
            >>> query = CurationQuery(scope=Scope.folder(folder_uuid), rank_by=RankBy.similar_to_text("a dog", top_k=1000))
            >>> items = list(user_client.query_storage_items(query))

        Args:
            query: The items to list. See :class:`encord.beta.curation_query.CurationQuery`.
            get_signed_urls: Whether to fill in each item's signed URL.
            include_client_metadata: Whether to fill in each item's ``client_metadata``, which is otherwise ``None``.
                It makes the search slower.
            page_size: Items per page, at least 1, or 100 if not given. Values above 1,000 are lowered to 1,000. A
                query with ``rank_by`` returns its ``top_k`` items in one page, so it takes no ``page_size``.

        Returns:
            Iterator[StorageItem]: The matching items.

        Raises:
            ValueError: If ``page_size`` is below 1, or is given for a query with ``rank_by``.
        """
        sent_page_size = _curation_search_page_size(query, page_size)
        include = [
            field
            for field, wanted in (("clientMetadata", include_client_metadata), ("signedUrl", get_signed_urls))
            if wanted
        ]
        params = _QueryStorageItemsParams(
            page_size=sent_page_size,
            include=",".join(include) or None,
        )
        orm_items = self._api_client.post_paged_iterator(
            "curation/items/search",
            params=params,
            payload=_CurationQueryPayload(query=query.to_dict()),
            result_type=OrmStorageItem,
        )
        # A generator expression rather than `yield`, so that a bad page_size raises here, not on the first item.
        return (StorageItem(self._api_client, item) for item in orm_items)

    def count_storage_items(self, query: CurationQuery) -> int:
        """Counts the storage items that match a query. The count can be up to five minutes old.

        **Early access:** part of the Curation beta; it may change before general availability.

        Args:
            query: The items to count. See :class:`encord.beta.curation_query.CurationQuery`.

        Returns:
            int: The number of matching items.
        """
        return self._api_client.post(
            "curation/items/count",
            params=None,
            payload=_CurationQueryPayload(query=query.to_dict()),
            result_type=_CurationCountResponse,
        ).count

    def query_frames(self, query: CurationQuery, *, page_size: Optional[int] = None) -> Iterator[CurationFrame]:
        """Lists the frames that match a query, fetching a page at a time as you iterate.

        **Early access:** part of the Curation beta; it may change before general availability.

        A frame matches when it meets every ``F.frame`` condition and its file meets the other conditions. Only the
        frames Index indexes can match, so files without frames, such as PDFs, are never listed. Frames of files deleted
        since indexing, or that you can't read, are left out, so this can yield fewer frames than :meth:`count_frames`
        reports for the same query.

        Example:
            >>> # The 100 frames most similar to a description, most similar first.
            >>> from encord.beta.curation_query import CurationQuery, RankBy, Scope
            >>> query = CurationQuery(scope=Scope.folder(folder_uuid), rank_by=RankBy.similar_to_text("a cyclist at night"))
            >>> frames = list(user_client.query_frames(query))

        Args:
            query: The frames to list. See :class:`encord.beta.curation_query.CurationQuery`.
            page_size: Frames per page, at least 1, or 100 if not given. Values above 1,000 are lowered to 1,000. A
                query with ``rank_by`` returns its ``top_k`` frames in one page, so it takes no ``page_size``.

        Returns:
            Iterator[CurationFrame]: The matching frames.

        Raises:
            ValueError: If ``page_size`` is below 1, or is given for a query with ``rank_by``.
        """
        return self._api_client.post_paged_iterator(
            "curation/frames/search",
            params=_QueryFramesParams(page_size=_curation_search_page_size(query, page_size)),
            payload=_CurationQueryPayload(query=query.to_dict()),
            result_type=CurationFrame,
        )

    def count_frames(self, query: CurationQuery) -> int:
        """Counts the frames that match a query. The count can be up to five minutes old.

        **Early access:** part of the Curation beta; it may change before general availability.

        The count includes frames of files deleted since indexing or that you can't read, which :meth:`query_frames`
        filters out. It can therefore exceed the number of retrievable frames.

        Args:
            query: The frames to count. See :class:`encord.beta.curation_query.CurationQuery`.

        Returns:
            int: The number of matching frames.
        """
        return self._api_client.post(
            "curation/frames/count",
            params=None,
            payload=_CurationQueryPayload(query=query.to_dict()),
            result_type=_CurationCountResponse,
        ).count

    def get_curation_fields(self, scope: FolderScope) -> CurationFields:
        """Lists the metadata keys and custom embeddings available in a folder and its subfolders.

        Needs premium access to Index.

        **Early access:** part of the Curation beta; it may change before general availability.

        `fields.custom_embeddings` and `fields.frame_custom_embeddings` list the custom embeddings you can rank files
        and frames by, each with its required vector length. Newly uploaded metadata keys and embeddings can take a
        few minutes to appear.

        Example:
            >>> from encord.beta.curation_query import Scope
            >>> fields = user_client.get_curation_fields(Scope.folder(folder_uuid))
            >>> print(fields)

        Args:
            scope: The scope of the queries. See :class:`encord.beta.curation_query.Scope`.

        Returns:
            CurationFields: The metadata keys and custom embeddings available in the scope.
        """
        return self._api_client.get(
            f"curation/folders/{scope.folder_uuid}/fields", params=None, result_type=CurationFields
        )

    def list_storage_folders(
        self,
        *,
        search: Optional[str] = None,
        dataset_synced: Optional[bool] = None,
        org_access: Optional[bool] = None,
        organisation_tags_allof: Optional[Union[List[str], List[OrganisationTag]]] = None,
        order: FoldersSortBy = FoldersSortBy.NAME,
        desc: bool = False,
        page_size: int = 100,
    ) -> Iterable[StorageFolder]:
        """List top-level storage folders.

        Args:
            search: Search string to filter folders by name (optional)
            dataset_synced: Include or exclude folders that are mirrored by a dataset. Optional; if `None`,
                no filtering is applied.
            org_access: If `True`, and if the caller is `ADMIN` of their organization, the results contain the
                folders belonging to the organization, instead of those accessible to the user. If enabled
                but the user is not an organization admin, the `AuthorisationError` is raised. Default value is `False`.
            organisation_tags_allof (Optional[Union[List[str], List[OrganisationTag]]]): Optional organisation-tag filter; matches only folders tagged with *all* of
                the given tags. Accepts either tag name strings or :class:`encord.orm.project.OrganisationTag`
                instances (as returned by :meth:`list_organisation_tags`). Tag names are matched exactly and are
                case-sensitive. The whole filter is a conjunction, so every name must resolve: if any string name
                is unknown, no folders are listed and a :class:`~encord.exceptions.ResourceNotFoundError` naming
                every unknown tag is raised before the folder is found.
            order: Sort order for the folders. See :class:`encord.orm.storage.FoldersSortBy` for available options.
            desc: If True, sort in descending order.
            page_size: Number of folders to return per page. Default if not specified is 100. Maximum value is 1000.

        Returns:
            Iterable of :class:`encord.storage.StorageFolder` objects.

        Raises:
            ResourceNotFoundError: One or more ``organisation_tags_allof`` names do not match any organization
                tag. The error lists every unknown name.
        """
        return StorageFolder._list_folders(
            self._api_client,
            "storage/folders",
            ListFoldersParams(
                search=search,
                dataset_synced=dataset_synced,
                include_org_access=org_access,
                organisation_tag_names_allof=resolve_organisation_tag_names(self._api_client, organisation_tags_allof),
                order=order,
                desc=desc,
                page_size=page_size,
            ),
        )

    def find_storage_folders(
        self,
        *,
        search: Optional[str] = None,
        dataset_synced: Optional[bool] = None,
        org_access: Optional[bool] = None,
        organisation_tags_allof: Optional[Union[List[str], List[OrganisationTag]]] = None,
        order: FoldersSortBy = FoldersSortBy.NAME,
        desc: bool = False,
        page_size: int = 100,
    ) -> Iterable[StorageFolder]:
        """Recursively search for storage folders, starting from the top level.

        Args:
            search: Search string to filter folders by name (optional)
            dataset_synced: Include or exclude folders that are mirrored by a dataset. Optional; if `None`,
                no filtering is applied.
            org_access: If `True`, and if the caller is `ADMIN` of their organization, the results contain the
                folders belonging to the organization, instead of those accessible to the user. If enabled
               but the user is not an organization admin, the `AuthorisationError` is raised. Default value is `False`.
            organisation_tags_allof (Optional[Union[List[str], List[OrganisationTag]]]): Optional organisation-tag filter; matches only folders tagged with *all* of
                the given tags. Accepts either tag name strings or :class:`encord.orm.project.OrganisationTag`
                instances (as returned by :meth:`list_organisation_tags`). Tag names are matched exactly and are
                case-sensitive. The whole filter is a conjunction, so every name must resolve: if any string name
                is unknown, no folders are listed and a :class:`~encord.exceptions.ResourceNotFoundError` naming
                every unknown tag is raised before the folder is found.
            order: Sort order for the folders. See :class:`encord.orm.storage.FoldersSortBy` for available options.
            desc: If True, sort in descending order.
            page_size: Number of folders to return per page. Default if not specified is 100. Maximum value is 1000.

        Returns:
            Iterable of :class:`encord.storage.StorageFolder` objects.

        Raises:
            ResourceNotFoundError: One or more ``organisation_tags_allof`` names do not match any organization
                tag. The error lists every unknown name.
        """
        return StorageFolder._list_folders(
            self._api_client,
            "storage/search/folders",
            ListFoldersParams(
                search=search,
                dataset_synced=dataset_synced,
                include_org_access=org_access,
                organisation_tag_names_allof=resolve_organisation_tag_names(self._api_client, organisation_tags_allof),
                order=order,
                desc=desc,
                page_size=page_size,
            ),
        )

    def patch_storage_items_client_metadata(
        self, patches: Dict[UUID, Dict[str, Any]], *, timeout_seconds: float = 600
    ) -> List[ClientMetadataPatchResult]:
        """Change some client metadata keys of each storage item, leaving all other keys as they are, and wait for
        the patches to be applied.

        Each patch is applied as with :meth:`encord.storage.StorageItem.patch_client_metadata`, by background jobs
        started as with :meth:`start_client_metadata_patch_jobs`.

        Example:
            >>> failures = user_client.patch_storage_items_client_metadata({item_uuid: {"reviewed": True}})

        Args:
            patches: Mapping from item UUID to the keys to add, change or remove for that item.
            timeout_seconds: How long to wait for all the patches to be applied.

        Returns:
            The patches that could not be confirmed as applied, with the reason where available.

        Raises:
            ValueError: A patch is too large to send; nothing is sent.
            :class:`encord.exceptions.AuthorisationError`: The first job has an item you cannot edit; nothing is started.
            :class:`encord.exceptions.ClientMetadataPatchPartiallyStartedError`: Some jobs started, then the next could
                not be (for example, it has an item you cannot edit). Raised without waiting for the started jobs,
                which keep running; the error lists them, and the items whose patches were not sent.
            :class:`encord.exceptions.ClientMetadataPatchTimeoutError`: Some jobs had not finished after
                ``timeout_seconds``. They were not cancelled; the error lists them, and the failures reported so far.
            :class:`encord.exceptions.ClientMetadataPatchWaitError`: Waiting for the jobs failed with another error.
                They were not cancelled; the error lists those not yet checked, and the failures reported so far.
        """
        return _wait_for_client_metadata_patch_jobs(
            self._api_client,
            ClientMetadataPatchJobs(
                item_uuids_by_job_uuid=_start_client_metadata_patch_jobs(self._api_client, patches)
            ),
            timeout_seconds,
        )

    def start_client_metadata_patch_jobs(self, patches: Dict[UUID, Dict[str, Any]]) -> ClientMetadataPatchJobs:
        """Start background jobs that change some client metadata keys of each storage item, leaving all other keys
        as they are, and return without waiting for them.

        Each patch is applied as with :meth:`encord.storage.StorageItem.patch_client_metadata`. Large requests may be
        split across several jobs. Check each job with :meth:`get_client_metadata_patch_job`, or use
        :meth:`patch_storage_items_client_metadata` to wait for the patches instead.

        Example:
            >>> jobs = user_client.start_client_metadata_patch_jobs({item_uuid: {"reviewed": True, "draft": None}})

        Args:
            patches: Mapping from item UUID to the keys to add, change or remove for that item.

        Returns:
            The jobs applying the patches, and the items each one patches.

        Raises:
            ValueError: A patch is too large to send; nothing is sent.
            :class:`encord.exceptions.AuthorisationError`: The first job has an item you cannot edit; nothing is started.
            :class:`encord.exceptions.ClientMetadataPatchPartiallyStartedError`: Some jobs started, then the next could
                not be (for example, it has an item you cannot edit). The error lists the started jobs, which keep
                running, and the items whose patches were not sent.
        """
        return ClientMetadataPatchJobs(
            item_uuids_by_job_uuid=_start_client_metadata_patch_jobs(self._api_client, patches)
        )

    def get_client_metadata_patch_job(self, job_uuid: UUID) -> ClientMetadataPatchJobResult:
        """Get the status of a background client metadata patch job, and once it is done, its failed patches.

        Args:
            job_uuid: The job, as returned by :meth:`start_client_metadata_patch_jobs`.

        Returns:
            The job's status and, once it is done, the patches that could not be confirmed as applied, with the reason
            where available.
        """
        return self._api_client.get(
            f"storage/items/client-metadata/patch-jobs/{job_uuid}",
            params=None,
            result_type=ClientMetadataPatchJobResult,
        )

    def patch_storage_items_client_metadata_by_url(
        self,
        patches: Dict[str, Dict[str, Any]],
        *,
        folders: Optional[Sequence[Union[UUID, StorageFolder]]] = None,
        timeout_seconds: float = 600,
    ) -> ClientMetadataPatchByUrlResult:
        """Change some client metadata keys of the storage items with each object URL, and wait for the patches to
        be applied.

        Items are found and patched as with :meth:`start_client_metadata_patch_jobs_by_url`, and waited for as with
        :meth:`patch_storage_items_client_metadata`.

        Example:
            >>> result = user_client.patch_storage_items_client_metadata_by_url({"gs://bucket/a.jpg": {"reviewed": True}})

        Args:
            patches: Mapping from object URL to the keys to add, change or remove for the items with that URL.
            folders: The folders to look in. Look in the whole organization if omitted.
            timeout_seconds: How long to wait for all the patches to be applied.

        Returns:
            The items found for each object URL (a URL that matches no item maps to an empty list), and the patches
            that could not be confirmed as applied, with the reason where available.

        Raises:
            ValueError: ``folders`` or an object URL is empty, or a patch is too large to send; nothing is sent.
            :class:`encord.exceptions.AuthorisationError`: You do not have access to one of the given ``folders``, or
                the first job has an item you cannot edit, or one deleted since it was found; nothing is started.
            :class:`encord.exceptions.ClientMetadataPatchPartiallyStartedError`: Some jobs started, then the next could
                not be (for example, it has an item you cannot edit). Raised without waiting for the started jobs,
                which keep running; the error lists them, with the items found for each URL, and the items whose
                patches were not sent.
            :class:`encord.exceptions.ClientMetadataPatchTimeoutError`: Some jobs had not finished after
                ``timeout_seconds``. They were not cancelled; the error lists them, with the items found for each URL,
                and the failures reported so far.
            :class:`encord.exceptions.ClientMetadataPatchWaitError`: Waiting for the jobs failed with another error.
                They were not cancelled; the error lists those not yet checked, with the items found for each URL, and
                the failures reported so far.
        """
        jobs = _start_client_metadata_patch_jobs_by_url(self._api_client, patches, self._storage_folder_uuids(folders))
        return ClientMetadataPatchByUrlResult(
            item_uuids_by_url=jobs.item_uuids_by_url,
            failures=_wait_for_client_metadata_patch_jobs(self._api_client, jobs, timeout_seconds),
        )

    def start_client_metadata_patch_jobs_by_url(
        self,
        patches: Dict[str, Dict[str, Any]],
        *,
        folders: Optional[Sequence[Union[UUID, StorageFolder]]] = None,
    ) -> ClientMetadataPatchJobsByUrl:
        """Start background jobs that change some client metadata keys of the storage items with each object URL,
        and return without waiting for them.

        Each patch is applied as with :meth:`encord.storage.StorageItem.patch_client_metadata` to every item with that
        URL, as the same file can be in storage several times. You need to be able to edit every item found.
        Items are looked up directly in ``folders`` (not their subfolders) or, without ``folders``, anywhere in your
        organization; items in cloud synced folders are left out, as their client metadata can't be patched. The
        patches are split into jobs as with :meth:`start_client_metadata_patch_jobs`; check each job with
        :meth:`get_client_metadata_patch_job`.

        Example:
            >>> jobs = user_client.start_client_metadata_patch_jobs_by_url({"gs://bucket/a.jpg": {"reviewed": True}})

        Args:
            patches: Mapping from object URL to the keys to add, change or remove for the items with that URL.
            folders: The folders to look in. Look in the whole organization if omitted.

        Returns:
            The items found for each object URL (a URL that matches no item maps to an empty list), and the jobs
            applying the patches.

        Raises:
            ValueError: ``folders`` or an object URL is empty, or a patch is too large to send; nothing is sent.
            :class:`encord.exceptions.AuthorisationError`: You do not have access to one of the given ``folders``, or
                the first job has an item you cannot edit, or one deleted since it was found; nothing is started.
            :class:`encord.exceptions.ClientMetadataPatchPartiallyStartedError`: Some jobs started, then the next could
                not be (for example, it has an item you cannot edit). The started jobs keep running; the error lists
                them, with the items found for each URL, and the items whose patches were not sent.
        """
        return _start_client_metadata_patch_jobs_by_url(self._api_client, patches, self._storage_folder_uuids(folders))

    @staticmethod
    def _storage_folder_uuids(folders: Optional[Sequence[Union[UUID, StorageFolder]]]) -> Optional[List[UUID]]:
        if folders is None:
            return None
        return [folder.uuid if isinstance(folder, StorageFolder) else folder for folder in folders]

    @deprecated("0.1.180", alternative="StorageFolder.find_items")
    def find_storage_items(
        self,
        *,
        search: Optional[str] = None,
        is_in_dataset: Optional[bool] = None,
        item_types: Optional[List[StorageItemType]] = None,
        org_access: Optional[bool] = None,
        order: FoldersSortBy = FoldersSortBy.NAME,
        desc: bool = False,
        get_signed_urls: bool = False,
        page_size: int = 100,
    ) -> Iterable[StorageItem]:
        """Recursively search for storage items, starting from the root level.

        **Warning:** This method is slow. Use :meth:`encord.storage.StorageFolder.find_items` to search a folder and
        its subfolders, :meth:`encord.storage.StorageFolder.list_items` to list a single folder, or
        :meth:`encord.user_client.EncordUserClient.get_storage_items` if you already know the item UUIDs.

        At least one of `search` or `item_types` must be provided.

        Args:
            search: Search string to filter items by name.
            is_in_dataset: Filter items by whether they are linked to any dataset. `True` and `False` select
                only linked and only unlinked items, respectively. `None` includes all items regardless of their
                dataset links.
            item_types: Filter items by type.
            org_access: If `True`, and if the caller is `ADMIN` of their organization, the results contain the
               items belonging to the organization, instead of those accessible to the user. If enabled
                but the user is not an organization admin, the `AuthorisationError` is raised. Default value is `False`.
            order: Sort order.
            desc: Sort in descending order.
            get_signed_urls: If True, return signed URLs for the items.
            page_size: Number of items to return per page. Default if not specified is 100. Maximum value is 1000.

        Returns:
            Iterable of items in the folder.
        """
        params = ListItemsParams(
            search=search,
            is_in_dataset=is_in_dataset,
            item_types=item_types or [],
            include_org_access=org_access,
            order=order,
            desc=desc,
            page_token=None,
            page_size=page_size,
            sign_urls=get_signed_urls,
        )

        return StorageFolder._list_items(self._api_client, "storage/search/items", params)

    @deprecated("0.1.132", ".metadata_schema()")
    def get_client_metadata_schema(self) -> Optional[Dict[str, ClientMetadataSchemaTypes]]:
        return get_client_metadata_schema(self._api_client)

    @deprecated("0.1.132", ".metadata_schema()")
    def set_client_metadata_schema_from_dict(self, json_dict: Dict[str, ClientMetadataSchemaTypes]):
        set_client_metadata_schema_from_dict(self._api_client, json_dict)

    def metadata_schema(self) -> MetadataSchema:
        """Get the client metadata schema of your organization, to view and edit it.

        Returns:
            MetadataSchema: The organization's metadata schema. See :class:`encord.metadata_schema.MetadataSchema`
                for details.
        """
        return MetadataSchema(self._api_client)

    def get_collection(self, collection_uuid: Union[str, UUID]) -> Collection:
        """Get a collection by its unique identifier (UUID).

        Args:
            collection_uuid: The unique identifier of the collection to retrieve.

        Returns:
            The collection. See :class:`encord.collection.Collection` for details.

        Raises:
            ValueError: If `collection_uuid` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the item with the given UUID does not exist or
                the user does not have access to it.
        """
        if isinstance(collection_uuid, str):
            collection_uuid = UUID(collection_uuid)

        return Collection._get_collection(self._api_client, collection_uuid=collection_uuid)

    def list_collections(
        self,
        top_level_folder_uuid: Union[str, UUID, None] = None,
        collection_uuids: Optional[List[Union[str, UUID]]] = None,
        page_size: Optional[int] = None,
    ) -> Iterator[Collection]:
        """Get collections by top level folder or list of collection IDs.
        If both `top_level_folder_uuid` and `collection_uuids` are provided, only collections that match both
        are returned.

        Args:
            top_level_folder_uuid: The unique identifier of the top level folder.
            collection_uuids: The unique identifiers (UUIDs) of the collections to retrieve.
            page_size (int): Number of items to return per page.  Default if not specified is 100. Maximum value is 1000.

        Returns:
            The list of collections which match the given criteria.

        Raises:
            ValueError: If `top_level_folder_uuid` or any of the collection uuids is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the user does not have access to it.
        """
        if isinstance(top_level_folder_uuid, str):
            top_level_folder_uuid = UUID(top_level_folder_uuid)
        collections = (
            [UUID(collection) if isinstance(collection, str) else collection for collection in collection_uuids]
            if collection_uuids is not None
            else None
        )
        return Collection._list_collections(
            self._api_client,
            top_level_folder_uuid=top_level_folder_uuid,
            collection_uuids=collections,
            page_size=page_size,
        )

    def delete_collection(self, collection_uuid: Union[str, UUID]) -> None:
        """Delete a collection by its UUID if it exists.

        Args:
            collection_uuid: The unique identifier (UUID) of the collection to delete.

        Returns:
            None

        Raises:
            ValueError: If `collection_uuid` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the user does not have access to it.
        """
        if isinstance(collection_uuid, str):
            collection_uuid = UUID(collection_uuid)
        Collection._delete_collection(self._api_client, collection_uuid)

    def create_collection(
        self, top_level_folder_uuid: Union[str, UUID], name: str, description: str = ""
    ) -> Collection:
        """Create a collection.

        Args:
            top_level_folder_uuid: The unique identifier (UUID) of the folder that the collection is created in.
            name: The name of the collection.
            description: The description of the collection.

        Returns:
            Collection: Newly created collection.

        Raises:
            ValueError: If `top_level_folder_uuid` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the user does not have access to the folder.
        """
        if isinstance(top_level_folder_uuid, str):
            top_level_folder_uuid = UUID(top_level_folder_uuid)
        new_uuid = Collection._create_collection(self._api_client, top_level_folder_uuid, name, description)
        return self.get_collection(new_uuid)

    def create_label_set(
        self,
        name: str,
        *,
        sources: Sequence[ProjectSource],
        description: str = "",
        origin: LabelSetOrigin = LabelSetOrigin.WORKFLOW,
    ) -> LabelSet:
        """Create a label set fed by a project branch.

        Creating a version captures the branch's labels into a frozen record. See :class:`encord.label_set.LabelSet`.

        Example:
            >>> label_set = user_client.create_label_set(
            ...     "Model 7",
            ...     sources=[ProjectSource(project_id=project_id, branch_name="preds/model-7")],
            ...     origin=LabelSetOrigin.IMPORT,
            ... )
            >>> job_id = label_set.create_version_job()

        Args:
            name: Name of the label set.
            sources: The project branches a version captures. The platform accepts one source today and refuses
                more. ``main`` holds the labels made in the project; any other branch holds labels written from
                outside, such as model predictions. Each source carries its own ``label_selection``:
                :class:`encord.orm.label_set.AllSelection`, the default, is every label on the branch, and a
                :class:`encord.orm.label_set.WorkflowStageSelection` captures the tasks at the given stages and
                applies to the ``main`` branch only.
            description: Description of the label set.
            origin: Where the branch's labels come from. ``IMPORT`` for predictions and other labels written to the
                branch from outside; such a set has no scheduled versions.

        Returns:
            LabelSet: The new label set.

        Raises:
            ValueError: ``origin`` is ``LabelSetOrigin.UNKNOWN``, which only appears on a set read from a platform
                newer than this SDK and cannot be sent.
            :class:`encord.exceptions.AuthorisationError`: Label sets are not enabled for your organization.
            :class:`encord.exceptions.AuthorisationError`: A source project does not exist in your organization, or
                you are not an admin or team manager on it.
            :class:`encord.exceptions.EncordException`: More sources were given than the platform supports, or a
                stage selection was given for a branch other than ``main``.
        """
        if origin == LabelSetOrigin.UNKNOWN:
            raise ValueError(
                "LabelSetOrigin.UNKNOWN cannot be sent. It stands for an origin this SDK version does not recognize; "
                "pass LabelSetOrigin.WORKFLOW or LabelSetOrigin.IMPORT."
            )
        return LabelSet._create_label_set(self._api_client, name, sources, description, origin)

    def get_label_set(self, label_set_id: Union[str, UUID]) -> LabelSet:
        """Get a label set.

        Args:
            label_set_id: The label set.

        Returns:
            LabelSet: The label set. See :class:`encord.label_set.LabelSet`.

        Raises:
            ValueError: ``label_set_id`` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: Label sets are not enabled for your organization.
            :class:`encord.exceptions.ResourceNotFoundError`: The label set does not exist, or you have no role on
                the project that feeds it.
        """
        if isinstance(label_set_id, str):
            label_set_id = UUID(label_set_id)
        return LabelSet._get_label_set(self._api_client, label_set_id)

    def list_label_sets(
        self, *, project_id: Union[str, UUID, None] = None, page_size: Optional[int] = None
    ) -> Iterator[LabelSet]:
        """List the label sets you can see, newest first.

        That is the sets fed by projects you have a role on, or every set in the organization if you manage all of
        its projects.

        Args:
            project_id: Only the sets this project feeds.
            page_size: Number of sets per page. Default 100, maximum 100.

        Returns:
            Iterator[LabelSet]: The label sets with their source IDs, projects and branches. Call
            :meth:`encord.label_set.LabelSet.refetch_data` on a listed set and read its sources again before
            accessing a source's ``label_selection``.

        Raises:
            ValueError: ``project_id`` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: Label sets are not enabled for your organization.
            :class:`encord.exceptions.AuthorisationError`: ``project_id`` does not exist in your organization, or
                you have no role on it.
        """
        if isinstance(project_id, str):
            project_id = UUID(project_id)
        return LabelSet._list_label_sets(self._api_client, project_id=project_id, page_size=page_size)

    def create_shared_class(
        self, definition: Union[Object, Classification], *, description: Optional[str] = None
    ) -> SharedClass:
        """Create a shared class: an object or classification defined once and reused across ontologies.

        Build the definition with the usual ontology builders, then pass it here. The shared class takes its name,
        shape, color, attributes and ``required`` flag from the definition.

        Example:
            ```python
            draft = OntologyStructure()
            car = draft.add_object("Car", Shape.BOUNDING_BOX)
            car.add_attribute(TextAttribute, "Make")
            shared_car = user_client.create_shared_class(car, description="Any passenger car")
            ```

        Args:
            definition: A new object or classification. A classification needs its attribute.
            description: A description of the shared class.

        Returns:
            SharedClass: The created shared class. See :class:`encord.shared_class.SharedClass`.

        Raises:
            ValueError: ``definition`` is already a shared class, or is a classification without an attribute.
            :class:`encord.exceptions.ResourceExistsError`: Another shared class already uses the definition's
                ``feature_node_hash``. This happens when the definition was copied from an ontology that already uses
                that shared class, or was passed here before. Build a fresh definition instead.
            :class:`encord.exceptions.InvalidArgumentsError`: The platform rejected the definition, for example
                because a ``feature_node_hash`` appears twice inside it.
            :class:`encord.exceptions.AuthorisationError`: You cannot manage your organization's ontologies.
        """
        return SharedClass._create_shared_class(self._api_client, definition, description)

    def get_shared_class(self, shared_class_id: Union[str, UUID]) -> SharedClass:
        """Get a shared class, archived or not.

        Args:
            shared_class_id: The shared class.

        Returns:
            SharedClass: The shared class. See :class:`encord.shared_class.SharedClass`.

        Raises:
            ValueError: ``shared_class_id`` is a badly formed UUID.
            :class:`encord.exceptions.ResourceNotFoundError`: No shared class with this ID exists in your
                organization.
            :class:`encord.exceptions.AuthorisationError`: You can neither create ontologies nor view all of your
                organization's ontologies.
        """
        if isinstance(shared_class_id, str):
            shared_class_id = UUID(shared_class_id)
        return SharedClass._get_shared_class(self._api_client, shared_class_id)

    def list_shared_classes(
        self,
        *,
        search: Optional[str] = None,
        feature_type: Optional[SharedClassType] = None,
        include_archived: bool = False,
        page_size: Optional[int] = None,
    ) -> Iterator[SharedClass]:
        """List your organization's shared classes, sorted by name.

        Args:
            search: Only classes whose name contains this text, ignoring case.
            feature_type: Only objects, or only classifications.
            include_archived: Include archived shared classes.
            page_size: Number of classes per page. Default 100, maximum 100.

        Returns:
            Iterator[SharedClass]: The shared classes. See :class:`encord.shared_class.SharedClass`.

        Raises:
            :class:`encord.exceptions.AuthorisationError`: You can neither create ontologies nor view all of your
                organization's ontologies.
        """
        return SharedClass._list_shared_classes(
            self._api_client,
            search=search,
            feature_type=feature_type,
            include_archived=include_archived,
            page_size=page_size,
        )

    def get_filter_preset(self, preset_uuid: Union[str, UUID]) -> FilterPreset:
        """Get a preset by its unique identifier (UUID).

        Args:
            preset_uuid: The unique identifier of the preset to retrieve.

        Returns:
            The preset. See :class:`encord.filter_preset.FilterPreset` for details.

        Raises:
            ValueError: If `preset_uuid` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the item with the given UUID does not exist or
                the user does not have access to it.
        """
        if isinstance(preset_uuid, str):
            preset_uuid = UUID(preset_uuid)
        return FilterPreset._get_preset(self._api_client, preset_uuid=preset_uuid)

    def get_filter_presets(
        self, preset_uuids: List[Union[str, UUID]] = [], page_size: Optional[int] = None
    ) -> Iterator[FilterPreset]:
        """Get presets by list of preset unique identifiers (UUIDs).

        Args:
            preset_uuids: The list of unique identifiers (UUIDs) to be retrieved.
            page_size (int): Number of items to return per page.  Default if not specified is 100. Maximum value is 1000.

        Returns:
            The list of presets which match the given criteria.

        Raises:
            ValueError: If any of the preset uuids is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the user does not have access to it.
        """
        internal_preset_uuids: List[UUID] = [
            UUID(collection) if isinstance(collection, str) else collection for collection in preset_uuids
        ]
        return FilterPreset._get_presets(self._api_client, internal_preset_uuids, page_size=page_size)

    def list_presets(
        self, top_level_folder_uuid: Union[str, UUID, None] = None, page_size: Optional[int] = None
    ) -> Iterator[FilterPreset]:
        """Get presets by top level folder.

        Args:
            top_level_folder_uuid: The unique identifier of the top level folder.
            page_size (int): Number of items to return per page.  Default if not specified is 100. Maximum value is 1000.

        Returns:
            The list of presets which match the given criteria.

        Raises:
            ValueError: If `top_level_folder_uuid` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the user does not have access to it.
        """
        if isinstance(top_level_folder_uuid, str):
            top_level_folder_uuid = UUID(top_level_folder_uuid)
        return FilterPreset._list_presets(self._api_client, top_level_folder_uuid, page_size=page_size)

    def create_preset(self, name: str, filter_preset_json: dict, description: str = "") -> FilterPreset:
        """Create a preset.

        Args:
            name: The name of the preset.
            description: The description of the preset.
            filter_preset_json: The filters for the preset in their raw json format.

        Returns:
            FilterPreset: The newly created preset.
        """
        new_uuid = FilterPreset._create_preset(
            self._api_client, name, description=description, filter_preset_json=filter_preset_json
        )
        return self.get_filter_preset(new_uuid)

    def delete_preset(self, preset_uuid: Union[str, UUID]) -> None:
        """Delete a preset by its unique identifier (UUID) if it exists.

        Args:
            preset_uuid: The uuid/id of the preset to delete.

        Returns:
            None

        Raises:
            ValueError: If `preset_uuid` is a badly formed UUID.
            :class:`encord.exceptions.AuthorisationError`: If the user does not have access to it.
        """
        if isinstance(preset_uuid, str):
            preset_uuid = UUID(preset_uuid)
        FilterPreset._delete_preset(self._api_client, preset_uuid)


class ListingFilter(Enum):
    """Available properties_filter keys for get_projects() and get_datasets().

    The values for `*_before` and `*_after` should be datetime objects.
    """

    TITLE_EQ = "title_eq"
    TITLE_LIKE = "title_like"
    DESC_EQ = "desc_eq"
    DESC_LIKE = "desc_like"
    CREATED_BEFORE = "created_before"
    CREATED_AFTER = "created_after"
    EDITED_BEFORE = "edited_before"
    EDITED_AFTER = "edited_after"
