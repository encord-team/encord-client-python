"""---
title: "Dataset"
slug: "sdk-ref-dataset"
hidden: false
metadata:
  title: "Dataset"
  description: "Encord SDK Dataset class"
category: "64e481b57b6027003f20aaa0"
---
"""

from datetime import datetime
from pathlib import Path
from typing import Collection, Dict, Iterable, List, Optional, TextIO, Union
from uuid import UUID

from encord.beta.curation_query import CurationQuery, QueryItemsJob, QueryItemsJobState
from encord.client import EncordClientDataset
from encord.common.deprecated import deprecated
from encord.constants.enums import DataType
from encord.exceptions import DatasetError, QueryItemsJobFailedError
from encord.http.utils import CloudUploadSettings
from encord.orm.cloud_integration import CloudIntegration
from encord.orm.dataset import (
    AddPrivateDataResponse,
    DataLinkDuplicatesBehavior,
    DataRow,
    DatasetAccessSettings,
    DatasetDataLongPolling,
    DatasetUser,
    DatasetUserRole,
    Image,
    ImageGroup,
    StorageLocation,
    Video,
)
from encord.orm.dataset import Dataset as OrmDataset
from encord.orm.group import DatasetGroup
from encord.storage import StorageFolder
from encord.utilities.hash_utilities import convert_to_uuid


class Dataset:
    """Access dataset-related data and manipulate the dataset."""

    def __init__(self, client: EncordClientDataset, orm_dataset: OrmDataset, *, data_rows_fetched: bool = True):
        self._client = client
        self._dataset_instance = orm_dataset
        self._data_rows_fetched = data_rows_fetched

    @property
    def dataset_hash(self) -> str:
        """Get the dataset hash (i.e. the Dataset ID).

        Returns:
            str: The dataset hash.
        """
        return self._dataset_instance.dataset_hash

    @property
    def title(self) -> str:
        """Get the title of the dataset.

        Returns:
            str: The title of the dataset.
        """
        return self._dataset_instance.title

    @property
    def description(self) -> str:
        """Get the description of the dataset.

        Returns:
            str: The description of the dataset.
        """
        return self._dataset_instance.description

    @property
    def storage_location(self) -> StorageLocation:
        """Get the storage location of the dataset.

        Returns:
            StorageLocation: The storage location of the dataset.
        """
        return self._dataset_instance.storage_location

    @property
    def backing_folder_uuid(self) -> Optional[UUID]:
        """Get the UUID of the backing folder.

        Returns:
            Optional[UUID]: The UUID of the backing folder, if any.
        """
        return self._dataset_instance.backing_folder_uuid

    @property
    def data_rows(self) -> List[DataRow]:
        """Get the data rows of the dataset.

        Part of the response of this function can be configured by the
        :meth:`encord.dataset.Dataset.set_access_settings` method.

        ```
            dataset.set_access_settings(DatasetAccessSettings(fetch_client_metadata=True))
            print(dataset.data_rows)
        ```

        Returns:
            List[DataRow]: A list of DataRow objects.

        Raises:
            DatasetError: If the dataset was fetched with ``include_data_rows=False``. In that case
                the data rows were never loaded, so returning an empty list here would be
                misleading. Use :meth:`encord.dataset.Dataset.list_data_rows` to page through rows,
                or refetch the dataset with ``include_data_rows=True``.
        """
        if not self._data_rows_fetched:
            raise DatasetError(
                "Data rows were not fetched for this dataset because it was retrieved with "
                "`include_data_rows=False`. Use `Dataset.list_data_rows()` to page through the rows, "
                "or call `EncordUserClient.get_dataset(..., include_data_rows=True)` to load them eagerly."
            )
        return self._dataset_instance.data_rows

    def list_data_rows(
        self,
        title_eq: Optional[str] = None,
        title_like: Optional[str] = None,
        created_before: Optional[Union[str, datetime]] = None,
        created_after: Optional[Union[str, datetime]] = None,
        data_types: Optional[List[DataType]] = None,
        data_hashes: Optional[List[str]] = None,
    ) -> List[DataRow]:
        """Retrieve dataset rows (pointers to data, labels).

        Args:
            title_eq: Optional exact title row filter.
            title_like: Optional fuzzy title row filter; SQL syntax.
            created_before: Optional datetime row filter.
            created_after: Optional datetime row filter.
            data_types: Optional data types row filter.
            data_hashes: Optional list of individual data unit hashes to include.

        Returns:
            List[DataRow]: A list of DataRow objects that match the filter.

        Raises:
            AuthorisationError: If the dataset API key is invalid.
            ResourceNotFoundError: If no dataset exists by the specified dataset EntityId.
            UnknownError: If an error occurs while retrieving the dataset.
        """
        return self._client.list_data_rows(title_eq, title_like, created_before, created_after, data_types, data_hashes)

    def refetch_data(self) -> None:
        """Refetch the dataset properties.

        The Dataset class will only fetch its properties once. Use this function if you suspect the state of those
        properties to be outdated.
        """
        self._dataset_instance = self._client.get_dataset()
        self._data_rows_fetched = True

    def get_dataset(self) -> OrmDataset:
        """Get the dataset instance.

        This function is exposed for convenience. You are encouraged to use the property accessors instead.

        Returns:
            OrmDataset: The dataset instance.
        """
        return self._client.get_dataset()

    def set_access_settings(self, dataset_access_settings: DatasetAccessSettings, *, refetch_data: bool = True) -> None:
        """Set access settings for the dataset.

        Args:
            dataset_access_settings: The access settings to use going forward.
            refetch_data: Whether a `refetch_data()` call should follow the update of the dataset access settings.
        """
        self._client.set_access_settings(dataset_access_settings)
        if refetch_data:
            self.refetch_data()

    def add_users(self, user_emails: List[str], user_role: DatasetUserRole) -> List[DatasetUser]:
        """Add users to the dataset.


        If the user already exists in the Dataset, this operation succeeds but the `user_role` remains unchanged. The
        existing `user_role` is reflected in the `DatasetUser` instance returned.

        Args:
            user_emails: List of user emails to be added.
            user_role: The user role to assign to all users.

        Returns:
            List[DatasetUser]: A list of DatasetUser instances reflecting the added users.
        """
        return self._client.add_users(user_emails, user_role)

    def list_users(self) -> Iterable[DatasetUser]:
        """List all users that have access to the dataset.

        Returns:
            Iterable[DatasetUser]: An iterable of DatasetUser instances.
        """
        dataset_hash = convert_to_uuid(self.dataset_hash)
        yield from self._client.list_users(dataset_hash)

    def remove_users(self, user_emails: List[str]) -> None:
        """Remove users from the dataset by email address.

        Emails that do not have access to the dataset are ignored.

        Args:
            user_emails: The email addresses of the users to remove.
        """
        dataset_hash = convert_to_uuid(self.dataset_hash)
        self._client.remove_users(dataset_hash, user_emails)

    def list_groups(self) -> Iterable[DatasetGroup]:
        """List all groups that have access to the dataset.

        Returns:
            Iterable[DatasetGroup]: An iterable of DatasetGroup instances.
        """
        dataset_hash = convert_to_uuid(self.dataset_hash)
        page = self._client.list_groups(dataset_hash)
        yield from page.results

    def add_group(self, group_hash: Union[List[UUID], UUID], user_role: DatasetUserRole) -> None:
        """Add a group to the dataset.

        Args:
            group_hash: List of group hashes to be added.
            user_role: The user role that the group will be given.

        Returns:
            None
        """
        if isinstance(group_hash, UUID):
            group_hash = [group_hash]
        self._client.add_groups(self.dataset_hash, group_hash, user_role)

    def remove_group(self, group_hash: Union[List[UUID], UUID]) -> None:
        """Remove a group from the dataset.

        Args:
            group_hash: List of group hashes to be removed.

        Returns:
            None
        """
        if isinstance(group_hash, UUID):
            group_hash = [group_hash]
        dataset_hash = convert_to_uuid(self.dataset_hash)
        self._client.remove_groups(dataset_hash, group_hash)

    def upload_video(
        self,
        file_path: Union[str, Path],
        cloud_upload_settings: CloudUploadSettings = CloudUploadSettings(),
        title: Optional[str] = None,
        folder: Optional[Union[UUID, StorageFolder]] = None,
    ) -> Video:
        """Upload a video to Encord storage.

        Args:
            file_path: Path to the video, e.g., '/home/user/data/video.mp4'.
            cloud_upload_settings: Settings for uploading data into the cloud. Change this object to overwrite the default values.
            title: The video title. If unspecified, this will be the file name. This title should include an extension. For example: "encord_video.mp4".
            folder: When uploading to a non-mirror dataset, you have to specify the folder to store the file in. This can be either a :class:`encord.storage.StorageFolder` instance or the UUID of the folder.

        Returns:
            Video: An object describing the created video, see :class:`encord.orm.dataset.Video`.

        Raises:
            UploadOperationNotSupportedError: If trying to upload to external datasets (e.g., S3/GPC/Azure).
        """
        folder_uuid = folder.uuid if isinstance(folder, StorageFolder) else folder

        return self._client.upload_video(
            file_path, cloud_upload_settings=cloud_upload_settings, title=title, folder_uuid=folder_uuid
        )

    def create_image_group(
        self,
        file_paths: Iterable[Union[str, Path]],
        max_workers: Optional[int] = None,
        cloud_upload_settings: CloudUploadSettings = CloudUploadSettings(),
        title: Optional[str] = None,
        *,
        create_video: bool = True,
        folder: Optional[Union[UUID, StorageFolder]] = None,
    ) -> List[ImageGroup]:
        """Create an image group in Encord storage.

        Choose this type of image upload for sequential images. Else, you can choose the :meth:`encord.dataset.Dataset.upload_image` function.

        Args:
            file_paths: A list of paths to images, e.g., ['/home/user/data/img1.png', '/home/user/data/img2.png'].
            max_workers: DEPRECATED: This argument will be ignored.
            cloud_upload_settings: Settings for uploading data into the cloud. Change this object to overwrite the default values.
            title: The title of the image group. If unspecified, this will be randomly generated for you. This title should NOT include an extension. For example, "encord_image_group".
            create_video: A flag specifying how image groups are stored. If `True`, a compressed video will be created from the image groups. `True` was the previous default support. If `False`, the images are saved as a sequence of images.
            folder: When uploading to a non-mirror dataset, you have to specify the folder to store the file in. This can be either a :class:`encord.storage.StorageFolder` instance or the UUID of the folder.

        Returns:
            List[ImageGroup]: A list containing the object(s) describing the created data unit(s). See :class:`encord.orm.dataset.ImageGroup`.

        Raises:
            UploadOperationNotSupportedError: If trying to upload to external datasets (e.g., S3/GPC/Azure).
            InvalidArgumentError: If the folder is specified, but the dataset is a mirror dataset.
        """
        return self._client.create_image_group(
            file_paths,
            cloud_upload_settings=cloud_upload_settings,
            title=title,
            create_video=create_video,
            folder_uuid=folder.uuid if isinstance(folder, StorageFolder) else folder,
        )

    def create_dicom_series(
        self,
        file_paths: Union[Collection[str], Collection[Path], Collection[Union[Path, str]]],
        cloud_upload_settings: CloudUploadSettings = CloudUploadSettings(),
        title: Optional[str] = None,
        folder: Optional[Union[UUID, StorageFolder]] = None,
    ) -> Dict:
        """Upload a DICOM series to Encord storage.

        Args:
            file_paths: A collection of paths to DICOM files. Example: ['/home/user/data/DICOM_1.dcm', '/home/user/data/DICOM_2.dcm']
            cloud_upload_settings: Settings for uploading data into the cloud. Change this object to overwrite the default values.
            title: The title of the DICOM series. If unspecified, a random title will be generated. This title should NOT include an extension. Example: "encord_image_group"
            folder: When uploading to a non-mirror dataset, specify the folder to store the file in. This can be either a `StorageFolder` instance or the UUID of the folder.

        Returns:
            A dictionary describing the created series.

        Raises:
            UploadOperationNotSupportedError: If trying to upload to external datasets (e.g., S3/GPC/Azure).
            InvalidArgumentError: If the folder is specified, but the dataset is a mirror dataset.
        """
        return self._client.create_dicom_series(
            file_paths,
            cloud_upload_settings=cloud_upload_settings,
            title=title,
            folder_uuid=folder.uuid if isinstance(folder, StorageFolder) else folder,
        )

    def upload_image(
        self,
        file_path: Union[Path, str],
        title: Optional[str] = None,
        cloud_upload_settings: CloudUploadSettings = CloudUploadSettings(),
        folder: Optional[Union[UUID, StorageFolder]] = None,
    ) -> Image:
        """Upload a single image to Encord storage. For sequential images, consider creating an image group
        using the :meth:`encord.dataset.Dataset.create_image_group` function.

        Args:
            file_path: The file path to the image.
            title: The image title. If unspecified, the file name will be used. This title should include an extension. Example: "encord_image.png"
            cloud_upload_settings: Settings for uploading data into the cloud. Change this object to overwrite the default values.
            folder: When uploading to a non-mirror dataset, specify the folder to store the file in. This can be either a `StorageFolder` instance or the UUID of the folder.

        Returns:
            Uploaded Image object.

        """
        folder_uuid = folder.uuid if isinstance(folder, StorageFolder) else folder
        return self._client.upload_image(file_path, title, cloud_upload_settings, folder_uuid)

    def link_items(
        self,
        item_uuids: List[UUID],
        duplicates_behavior: DataLinkDuplicatesBehavior = DataLinkDuplicatesBehavior.SKIP,
    ) -> List[DataRow]:
        """Link storage items to the dataset, creating new data rows.

        Args:
            item_uuids: List of item UUIDs to link to the dataset.
            duplicates_behavior: The behavior to follow when encountering duplicates. Defaults to `SKIP`. See also :class:`encord.orm.dataset.DataLinkDuplicatesBehavior`.

        Returns:
            List of DataRow objects representing linked items.

        """
        return self._client.link_items(item_uuids, duplicates_behavior)

    def link_query_items(
        self,
        query: CurationQuery,
        *,
        duplicates_behavior: DataLinkDuplicatesBehavior = DataLinkDuplicatesBehavior.SKIP,
        timeout_seconds: int = 1 * 24 * 60 * 60,  # 1 day
    ) -> QueryItemsJob:
        """Links every storage item that matches a query to the dataset, and waits for the job to end.

        **Early access:** part of the Curation beta; it may change before general availability.

        Linking creates tasks in every project attached to the dataset. If the job fails, the items it linked stay
        linked, and running the same query again with ``SKIP`` links the rest. A query with ``rank_by`` that matches
        no items raises :class:`encord.exceptions.InvalidArgumentsError`.

        Example:
            >>> # Link the 1,000 files most similar to a description.
            >>> from encord.beta.curation_query import CurationQuery, RankBy, Scope
            >>> rank_by = RankBy.similar_to_text("a dog", top_k=1000)
            >>> dataset.link_query_items(CurationQuery(scope=Scope.folder(folder_uuid), rank_by=rank_by))

        Args:
            query: The items to link. See :class:`encord.beta.curation_query.CurationQuery`.
            duplicates_behavior: What to do with items already in the dataset: ``SKIP`` or ``DUPLICATE``.
            timeout_seconds: How long to wait. A job still running then is returned as ``PENDING``.

        Returns:
            QueryItemsJob: The job.

        Raises:
            ValueError: If ``duplicates_behavior`` is ``FAIL``.
            :class:`encord.exceptions.InvalidArgumentsError`: If the query matches more than 25,000 items.
            :class:`encord.exceptions.QueryItemsJobFailedError`: If the job failed. Its ``job`` says how far it got.
        """
        job = self.link_query_items_get_result(
            self.link_query_items_start(query, duplicates_behavior=duplicates_behavior),
            timeout_seconds=timeout_seconds,
        )
        if job.state == QueryItemsJobState.FAILED:
            raise QueryItemsJobFailedError(job)
        return job

    def link_query_items_start(
        self,
        query: CurationQuery,
        *,
        duplicates_behavior: DataLinkDuplicatesBehavior = DataLinkDuplicatesBehavior.SKIP,
    ) -> UUID:
        """Starts the job that :meth:`link_query_items` runs, and returns its ID without waiting for it.

        **Early access:** part of the Curation beta; it may change before general availability.

        Takes the same arguments as :meth:`link_query_items`, apart from ``timeout_seconds``, and raises the same
        ``ValueError``. Follow the job with :meth:`link_query_items_get_result`.

        Returns:
            UUID: The job's ID.
        """
        return self._client.link_query_items_start(convert_to_uuid(self.dataset_hash), query, duplicates_behavior)

    def link_query_items_get_result(
        self,
        job_id: UUID,
        *,
        timeout_seconds: int = 1 * 24 * 60 * 60,  # 1 day
    ) -> QueryItemsJob:
        """Gets a job from :meth:`link_query_items_start`, waiting up to ``timeout_seconds`` for it to end.

        **Early access:** part of the Curation beta; it may change before general availability.

        Returns as soon as the job ends. Pass ``timeout_seconds=0`` to check it once. Unlike :meth:`link_query_items`,
        it doesn't raise if the job failed: check its ``state``.

        Returns:
            QueryItemsJob: The job, as it was when it ended or the wait ran out.
        """
        return self._client.link_query_items_get_result(convert_to_uuid(self.dataset_hash), job_id, timeout_seconds)

    def delete_data(self, data_hashes: Union[List[str], str]):
        """Delete a video/image group from a dataset.

        Args:
            data_hashes: List of hashes of the videos/image_groups you'd like to delete. All should belong to the same dataset.

        """
        return self._client.delete_data(data_hashes)

    def add_private_data_to_dataset(
        self,
        integration_id: str,
        private_files: Union[str, Dict, Path, TextIO],
        ignore_errors: bool = False,
    ) -> AddPrivateDataResponse:
        """Append data hosted on a private cloud to an existing dataset.

        For a more complete example of safe uploads, please follow the guide found in our docs under
        `documentation on registering cloud data <https://docs.encord.com/sdk-documentation/index-sdk/sdk-upload-data#register-cloud-data>`_

        Args:
            integration_id: The `EntityId` of the cloud integration you wish to use.
            private_files: A path to a JSON file, JSON string, Python dictionary, or a `Path` object containing the files you wish to add.
            ignore_errors: When set to `True`, prevent individual errors from stopping the upload process.

        Returns:
            List of DatasetDataInfo objects containing data_hash and title.

        """
        return self._client.add_private_data_to_dataset(integration_id, private_files, ignore_errors)

    def add_private_data_to_dataset_start(
        self,
        integration_id: str,
        private_files: Union[str, Dict, Path, TextIO],
        ignore_errors: bool = False,
        *,
        folder: Optional[Union[StorageFolder, UUID]] = None,
    ) -> str:
        """Append data hosted on a private cloud to an existing dataset.

        This method initializes the upload in Encord's backend.
        Once the upload ID has been returned, you can exit the terminal
        while the job continues uninterrupted.

        You can check upload job status at any point using
        the :meth:`encord.dataset.Dataset.add_private_data_to_dataset_get_result` method.
        This can be done in a separate Python session to the one
        where the upload was initialized.

        Args:
            integration_id: The `EntityId` of the cloud integration you wish to use.
            private_files:A path to a JSON file, JSON string, Python dictionary, or a `Path` object containing the files you wish to add.
            ignore_errors: When set to `True`, prevent individual errors from stopping the upload process.
            folder: When uploading to a non-mirror dataset, specify the folder to store the file in. This can be either a `StorageFolder` instance or the UUID of the folder.

        Returns:
            UUID Identifier of the upload job.
            This ID enables the user to track the job progress via SDK or web app.

        """
        folder_uuid = folder.uuid if isinstance(folder, StorageFolder) else folder
        return self._client.add_private_data_to_dataset_start(integration_id, private_files, ignore_errors, folder_uuid)

    def add_private_data_to_dataset_get_result(
        self,
        upload_job_id: str,
        timeout_seconds: int = 7 * 24 * 60 * 60,  # 7 days
    ) -> DatasetDataLongPolling:
        """Fetch data upload status, perform long polling process for `timeout_seconds`.

        Args:
            upload_job_id: UUID Identifier of the upload job. This ID enables the user to track the job progress via SDK or web app.
            timeout_seconds: Number of seconds the method will wait while waiting for a response. If `timeout_seconds == 0`, only a single checking request is performed. Response will be immediately returned.

        Returns:
            Response containing details about job status, errors, and progress.

        """
        return self._client.add_private_data_to_dataset_get_result(upload_job_id, timeout_seconds)

    @deprecated(version="0.1.192", alternative="encord.storage.StorageItem.update")
    def update_data_item(self, data_hash: str, new_title: str) -> bool:
        """DEPRECATED: Use :meth:`encord.storage.StorageItem.update` to update the
        :attr:`encord.storage.StorageItem.name` of the underlying :class:`encord.orm.storage.StorageItem`.

        Update a data item.

        Args:
            data_hash: Data hash of the item being updated.
            new_title: New title of the data item being updated.

        Returns:
            Boolean indicating whether the update was successful.

        """
        return self._client.update_data_item(data_hash, new_title)

    def re_encode_data(self, data_hashes: List[str]):
        """Launch an async task that can re-encode a list of videos.

        Args:
            data_hashes: List of hashes of the videos you'd like to re-encode. All should belong to the same dataset.

        Returns:
            Entity ID of the async task launched.

        """
        return self._client.re_encode_data(data_hashes)

    def re_encode_data_status(self, job_id: int):
        """Returns the status of an existing async task aimed at re-encoding videos.

        Args:
            job_id: ID of the async task that was launched to re-encode the videos.

        Returns:
            Object containing the status of the task, along with info about the new encoded videos
            in case the task has been completed.

        """
        return self._client.re_encode_data_status(job_id)

    @deprecated(version="0.1.154", alternative="EncordUserClient.get_cloud_integrations")
    def get_cloud_integrations(self) -> List[CloudIntegration]:
        """Retrieve a list of cloud integrations configured in Encord.

        Returns:
            List of CloudIntegration objects representing configured cloud integrations.

        """
        return self._client.get_cloud_integrations()
