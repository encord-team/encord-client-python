"""Queries for files and indexed frames in Curation.

A query is a scope plus a list of conditions, all of which must hold. Build one with :class:`Scope` and
:class:`F`, and rank a search's results by similarity with :class:`RankBy`. A query does nothing on its own: it's an
input to the methods that search or count files or frames, or link files.

```python
from datetime import datetime, timedelta, timezone

from encord.beta.curation_query import CurationQuery, F, Scope
from encord.orm.storage import StorageItemType

query = CurationQuery(
    scope=Scope.folder("5f8364e8-8ccd-4f9f-9066-91e055da920d"),  # or a StorageFolder
    filters=[
        F.data_type.eq(StorageItemType.IMAGE),
        F.uploaded_at.gte(datetime.now(timezone.utc) - timedelta(days=1)),
    ],
)
```

`to_dict` and `from_dict` convert a query to and from a JSON-compatible dict, so it can be kept in config.

Methods that act on the files a query matches, such as :meth:`encord.dataset.Dataset.link_query_items`, run as
jobs and report on them with :class:`QueryItemsJob`.
"""

from collections.abc import Mapping
from datetime import datetime
from enum import auto
from typing import TYPE_CHECKING, Any, ClassVar, List, Literal, Optional, Union
from uuid import UUID

from pydantic import AllowInfNan, BaseModel, BeforeValidator, Field, StrictFloat, StrictInt
from typing_extensions import Annotated

from encord.orm.analytics import CamelStrEnum
from encord.orm.base_dto import BaseDTO, dto_validator
from encord.orm.storage import StorageItemType

if TYPE_CHECKING:
    from pydantic import ConfigDict

    from encord.storage import StorageFolder, StorageItem

__all__ = [
    "CurationEmbeddingField",
    "CurationFields",
    "CurationFrame",
    "CurationMetadataField",
    "CurationQuery",
    "DataTypeCondition",
    "F",
    "FileNameCondition",
    "Filter",
    "FolderScope",
    "FrameMetadataCondition",
    "FrameMetricCondition",
    "FrameMetricName",
    "MetadataCondition",
    "MetricCondition",
    "MetricName",
    "MimeTypeCondition",
    "QueryItemsJob",
    "QueryItemsJobError",
    "QueryItemsJobFailure",
    "QueryItemsJobState",
    "Rank",
    "RankBy",
    "Scope",
    "SimilarToFilesRank",
    "SimilarToFramesRank",
    "SimilarToTextRank",
    "SimilarToVectorRank",
    "UploadedAtCondition",
]


class _QueryModel(BaseModel, extra="forbid"):
    """Base of the scope and conditions: plain `pydantic`, like the variants in `metadata_schema.py`.

    Not `BaseDTO`, because `pydantic` 2 rejects its `*` before-validator on a discriminator field. An unknown key is an
    error, because dropping it from a loaded query would widen the query.
    """


class FolderScope(_QueryModel):
    """The files in a folder and its subfolders. Create one with :meth:`Scope.folder`."""

    type: Literal["folder"] = "folder"
    folder_uuid: UUID = Field(alias="folderUuid")


class FileNameCondition(_QueryModel):
    """A condition on the file name. Create one with `F.file_name`."""

    type: Literal["fileName"] = "fileName"
    operator: Literal["eq", "in", "notIn", "containsText", "notContainsText"]
    value: Union[str, List[str]]


class DataTypeCondition(_QueryModel):
    """A condition on the file's data type. Create one with `F.data_type`."""

    type: Literal["dataType"] = "dataType"
    operator: Literal["eq", "in", "notIn"]
    value: Union[StorageItemType, List[StorageItemType]]


class MimeTypeCondition(_QueryModel):
    """A condition on the file's MIME type. Create one with `F.mime_type`."""

    type: Literal["mimeType"] = "mimeType"
    operator: Literal["eq", "in", "notIn"]
    value: Union[str, List[str]]


class UploadedAtCondition(_QueryModel):
    """A condition on when the file was uploaded. Create one with `F.uploaded_at`."""

    type: Literal["uploadedAt"] = "uploadedAt"
    operator: Literal["gte", "lte"]
    value: datetime


class MetadataCondition(_QueryModel):
    """A condition on a key in your organization's metadata schema. Create one with `F.metadata`."""

    type: Literal["metadata"] = "metadata"
    key: str
    operator: Literal["eq", "in", "notIn", "containsText", "notContainsText", "gte", "lte"]
    # Datetimes are sent as strings, so that a text value that looks like a date stays text.
    value: Union[bool, int, float, str, List[str]]


MetricName = Literal["fileSize"]


class MetricCondition(_QueryModel):
    """A condition on a metric of the file. Create one with `F.metric`."""

    type: Literal["metric"] = "metric"
    key: MetricName
    operator: Literal["gte", "lte"]
    value: Union[StrictInt, StrictFloat]


class FrameMetadataCondition(_QueryModel):
    """A condition on a key of a frame's metadata. Create one with `F.frame.metadata`."""

    type: Literal["frameMetadata"] = "frameMetadata"
    key: str
    operator: Literal["eq", "in", "containsText", "gte", "lte"]
    value: Union[bool, int, float, str, List[str]]


FrameMetricName = Literal[
    "brightness",
    "contrast",
    "sharpness",
    "red",
    "green",
    "blue",
    "width",
    "height",
    "area",
    "aspectRatio",
    "uniqueness",
    "diversity",
]


class FrameMetricCondition(_QueryModel):
    """A condition on a metric of a frame. Create one with `F.frame.metric`."""

    type: Literal["frameMetric"] = "frameMetric"
    key: FrameMetricName
    operator: Literal["gte", "lte"]
    value: Union[StrictInt, StrictFloat]


Filter = Annotated[
    Union[
        FileNameCondition,
        DataTypeCondition,
        MimeTypeCondition,
        UploadedAtCondition,
        MetadataCondition,
        MetricCondition,
        FrameMetadataCondition,
        FrameMetricCondition,
    ],
    Field(discriminator="type"),
]


class CurationFrame(BaseDTO):
    """An immutable reference to a frame of a storage item, counting from 0.

    Frames can be used in sets and as dictionary keys.

    Only the frames Index indexes exist: an image's only frame is 0, the frames of an image group or image sequence are
    its images in order, and a video's are a sample of its frames plus its keyframes.
    """

    model_config: ClassVar["ConfigDict"] = {**BaseDTO.model_config, "frozen": True}

    item_uuid: UUID
    frame: int


class CurationMetadataField(BaseDTO):
    """A metadata key that queries can filter on, and its type in your organization's metadata schema."""

    key: str
    type: Literal["varchar", "text", "enum", "uuid", "number", "datetime", "boolean"]


class CurationEmbeddingField(BaseDTO):
    """A custom embedding that `RankBy.similar_to_vector` can rank by, and the vector length it requires."""

    key: str
    size: int


class CurationFields(BaseDTO):
    """The metadata keys and custom embeddings a query with a scope can use. Get it with
    :meth:`encord.user_client.EncordUserClient.get_curation_fields`.

    Not listed: the file name, data type, MIME type, upload time and file size, which every folder has, and frame
    metrics, which depend on how the scope's top-level folder is upgraded in Index. See :class:`F`.

    `F.collection.is_in` and `F.collection.not_in` accept file collections you can access in the scope's top-level
    folder or globally. Use :meth:`encord.user_client.EncordUserClient.list_collections` with `top_level_folder_uuid`
    to list that folder's collections. This listing excludes global collections. If you can list all folders,
    calling `list_collections()` without arguments includes global collections.

    `custom_embeddings` and `frame_custom_embeddings` cover custom embeddings only. You can rank by them with
    `RankBy.similar_to_vector` whether or not the folder has Encord's default embeddings, which the other `RankBy`
    methods use and which are not listed.
    """

    metadata: List[CurationMetadataField]
    """Keys for `F.metadata`: those found in the scope's files that your metadata schema lets queries filter on."""
    frame_metadata: List[CurationMetadataField]
    """Keys for `F.frame.metadata`: those found in the scope's frames that your metadata schema lets queries filter
    on. A key can be in both lists."""
    custom_embeddings: List[CurationEmbeddingField]
    """Custom embeddings for ranking files: those indexed on the scope's files that your metadata schema defines."""
    frame_custom_embeddings: List[CurationEmbeddingField]
    """Custom embeddings for ranking frames: those indexed on the scope's frames that your metadata schema defines.
    A key can be in both lists."""


_DEFAULT_TOP_K = 100


class _RankModel(_QueryModel):
    """Base of the rankings, which limit the query to its `top_k` most similar files or frames."""

    top_k: int = Field(_DEFAULT_TOP_K, alias="topK")


class SimilarToFilesRank(_RankModel):
    """Ranks files by similarity to other files. Create one with :meth:`RankBy.similar_to_files`."""

    type: Literal["similarToFiles"] = "similarToFiles"
    item_uuids: List[UUID] = Field(alias="itemUuids")


class SimilarToTextRank(_RankModel):
    """Ranks files or frames by similarity to a description. Create one with :meth:`RankBy.similar_to_text`."""

    type: Literal["similarToText"] = "similarToText"
    text: str


def _check_frame_reference_keys(value: object) -> object:
    # `CurationFrame` ignores keys it doesn't know, so that search results can gain fields. In a query, an unknown key
    # is an error, as for `_QueryModel`.
    if isinstance(value, Mapping):
        for key in value:
            if key not in ("itemUuid", "item_uuid", "frame"):
                raise ValueError(f"Unknown frame reference key: {key!r}")
    return value


class SimilarToFramesRank(_RankModel):
    """Ranks frames by similarity to other frames. Create one with :meth:`RankBy.similar_to_frames`."""

    type: Literal["similarToFrames"] = "similarToFrames"
    frames: List[Annotated[CurationFrame, BeforeValidator(_check_frame_reference_keys)]]


class SimilarToVectorRank(_RankModel):
    """Ranks files or frames by similarity to a vector. Create one with :meth:`RankBy.similar_to_vector`."""

    type: Literal["similarToVector"] = "similarToVector"
    vector: List[Annotated[StrictFloat, AllowInfNan(False)]]
    embedding: str


Rank = Annotated[
    Union[SimilarToFilesRank, SimilarToTextRank, SimilarToFramesRank, SimilarToVectorRank], Field(discriminator="type")
]


class CurationQuery(BaseDTO, extra="forbid"):
    """Selects files or indexed frames within `scope`, depending on the method called.

    All conditions in `filters` must hold. A query can have at most 64 filters. With no filters or `rank_by`,
    every file or indexed frame in scope matches.

    With `rank_by`, which needs premium access to Index, the query matches only its `top_k` most similar files or
    frames, and leaves out those without embeddings. :meth:`encord.user_client.EncordUserClient.query_storage_items`
    and :meth:`encord.user_client.EncordUserClient.query_frames` return them most similar first.
    """

    scope: FolderScope
    filters: List[Filter] = Field(default_factory=list)
    rank_by: Optional[Rank] = None


class Scope:
    """Creates the scope of a :class:`CurationQuery`."""

    @staticmethod
    def folder(folder: Union["StorageFolder", UUID, str]) -> FolderScope:
        """Returns the scope for a folder and its subfolders.

        Args:
            folder: The folder, or its UUID.

        Returns:
            FolderScope: The scope for that folder.
        """
        if isinstance(folder, UUID):
            folder_uuid = folder
        elif isinstance(folder, str):
            folder_uuid = UUID(folder)
        else:
            folder_uuid = folder.uuid
        return FolderScope(folderUuid=folder_uuid)


class RankBy:
    """Creates the ranking of a :class:`CurationQuery`, by similarity on the embeddings of files or frames.

    Ranking by files, frames or text uses Encord's embeddings, which the scope's top-level folder must be upgraded in
    Index to compute. Ranking by a vector uses one of your own embeddings.
    """

    @staticmethod
    def similar_to_files(
        files: List[Union["StorageItem", UUID, str]], top_k: int = _DEFAULT_TOP_K
    ) -> SimilarToFilesRank:
        """Ranks files by similarity to `files`, 1 to 100 files you can see, and leaves those files out. The query
        matches the `top_k` most similar files, 1 to 1,000. Only file searches, counts and links take it.

        Files without embeddings are ignored, so if none of `files` has one, the query matches no files.
        """
        return SimilarToFilesRank(itemUuids=[_file_uuid(file) for file in files], topK=top_k)

    @staticmethod
    def similar_to_text(text: str, top_k: int = _DEFAULT_TOP_K) -> SimilarToTextRank:
        """Ranks files or frames by similarity to a description, such as "a dog on a beach", of at most 75 tokens. The
        query matches the `top_k` most similar files or frames, 1 to 1,000.

        Searching, counting or linking raises :class:`encord.exceptions.InvalidArgumentsError` for longer text.
        """
        return SimilarToTextRank(text=text, topK=top_k)

    @staticmethod
    def similar_to_frames(frames: List[CurationFrame], top_k: int = _DEFAULT_TOP_K) -> SimilarToFramesRank:
        """Ranks frames by similarity to `frames`, 1 to 100 frames of files you can see, such as frames from
        :meth:`encord.user_client.EncordUserClient.query_frames`, and leaves those frames out. The query matches the
        `top_k` most similar frames, 1 to 1,000. Only frame searches and counts take it.

        Frames are ranked by similarity to the average embedding of `frames`. Frames without embeddings, such as frames
        Index doesn't index, are ignored, so if none of `frames` has one, the query matches no frames.
        """
        return SimilarToFramesRank(frames=frames, topK=top_k)

    @staticmethod
    def similar_to_vector(vector: List[float], embedding: str, top_k: int = _DEFAULT_TOP_K) -> SimilarToVectorRank:
        """Ranks files or frames by similarity to `vector` on `embedding`, the key of an embedding in your
        organization's metadata schema. The query matches the `top_k` most similar files or frames, 1 to 1,000.

        `vector` must contain only finite numbers and match the embedding's size. Compute it with the same model and
        normalization as the embeddings you uploaded.
        """
        return SimilarToVectorRank(vector=vector, embedding=embedding, topK=top_k)


def _file_uuid(file: Union["StorageItem", UUID, str]) -> UUID:
    if isinstance(file, UUID):
        return file
    elif isinstance(file, str):
        return UUID(file)
    else:
        return file.uuid


class _FileNameField:
    def eq(self, name: str) -> FileNameCondition:
        """Matches files with exactly this name."""
        return FileNameCondition(operator="eq", value=name)

    def is_in(self, names: List[str]) -> FileNameCondition:
        """Matches files whose name is one of `names`."""
        return FileNameCondition(operator="in", value=names)

    def not_in(self, names: List[str]) -> FileNameCondition:
        """Matches files whose name is none of `names`."""
        return FileNameCondition(operator="notIn", value=names)

    def contains_text(self, text: str) -> FileNameCondition:
        """Matches files whose name contains `text`, ignoring case."""
        return FileNameCondition(operator="containsText", value=text)

    def not_contains_text(self, text: str) -> FileNameCondition:
        """Matches files whose name doesn't contain `text`, ignoring case."""
        return FileNameCondition(operator="notContainsText", value=text)


class _DataTypeField:
    def eq(self, data_type: StorageItemType) -> DataTypeCondition:
        """Matches files of this type."""
        return DataTypeCondition(operator="eq", value=data_type)

    def is_in(self, data_types: List[StorageItemType]) -> DataTypeCondition:
        """Matches files of any of these types."""
        return DataTypeCondition(operator="in", value=data_types)

    def not_in(self, data_types: List[StorageItemType]) -> DataTypeCondition:
        """Matches files of none of these types."""
        return DataTypeCondition(operator="notIn", value=data_types)


class _MimeTypeField:
    def eq(self, mime_type: str) -> MimeTypeCondition:
        """Matches files with this MIME type, such as `image/jpeg`."""
        return MimeTypeCondition(operator="eq", value=mime_type)

    def is_in(self, mime_types: List[str]) -> MimeTypeCondition:
        """Matches files with any of these MIME types."""
        return MimeTypeCondition(operator="in", value=mime_types)

    def not_in(self, mime_types: List[str]) -> MimeTypeCondition:
        """Matches files with none of these MIME types."""
        return MimeTypeCondition(operator="notIn", value=mime_types)


class _UploadedAtField:
    def gte(self, time: datetime) -> UploadedAtCondition:
        """Matches files uploaded at or after `time`, which must have a timezone."""
        return UploadedAtCondition(operator="gte", value=time)

    def lte(self, time: datetime) -> UploadedAtCondition:
        """Matches files uploaded at or before `time`, which must have a timezone."""
        return UploadedAtCondition(operator="lte", value=time)


class _MetadataField:
    def __init__(self, key: str) -> None:
        self._key = key

    def eq(self, value: Union[str, float, bool]) -> MetadataCondition:
        """Matches files whose value for the key is `value`."""
        return MetadataCondition(key=self._key, operator="eq", value=value)

    def is_in(self, values: List[str]) -> MetadataCondition:
        """Matches files whose value for the key is one of `values`."""
        return MetadataCondition(key=self._key, operator="in", value=values)

    def not_in(self, values: List[str]) -> MetadataCondition:
        """Matches files whose value for the key is none of `values`."""
        return MetadataCondition(key=self._key, operator="notIn", value=values)

    def contains_text(self, text: str) -> MetadataCondition:
        """Matches files whose value for the key contains `text`, ignoring case."""
        return MetadataCondition(key=self._key, operator="containsText", value=text)

    def not_contains_text(self, text: str) -> MetadataCondition:
        """Matches files whose value for the key doesn't contain `text`, ignoring case."""
        return MetadataCondition(key=self._key, operator="notContainsText", value=text)

    def gte(self, bound: Union[float, datetime]) -> MetadataCondition:
        """Matches files whose value for the key is `bound` or more: a number, or a datetime with a timezone."""
        return MetadataCondition(key=self._key, operator="gte", value=_metadata_bound(bound))

    def lte(self, bound: Union[float, datetime]) -> MetadataCondition:
        """Matches files whose value for the key is `bound` or less: a number, or a datetime with a timezone."""
        return MetadataCondition(key=self._key, operator="lte", value=_metadata_bound(bound))


class _MetricField:
    def __init__(self, name: MetricName) -> None:
        self._name = name

    def gte(self, bound: float) -> MetricCondition:
        """Matches files whose metric is `bound` or more."""
        return MetricCondition(key=self._name, operator="gte", value=bound)

    def lte(self, bound: float) -> MetricCondition:
        """Matches files whose metric is `bound` or less."""
        return MetricCondition(key=self._name, operator="lte", value=bound)


class _FrameMetadataField:
    def __init__(self, key: str) -> None:
        self._key = key

    def eq(self, value: Union[str, float, bool]) -> FrameMetadataCondition:
        """Matches frames whose value for the key is `value`."""
        return FrameMetadataCondition(key=self._key, operator="eq", value=value)

    def is_in(self, values: List[str]) -> FrameMetadataCondition:
        """Matches frames whose value for the key is one of `values`."""
        return FrameMetadataCondition(key=self._key, operator="in", value=values)

    def contains_text(self, text: str) -> FrameMetadataCondition:
        """Matches frames whose value for the key contains `text`, ignoring case."""
        return FrameMetadataCondition(key=self._key, operator="containsText", value=text)

    def gte(self, bound: Union[float, datetime]) -> FrameMetadataCondition:
        """Matches frames whose value for the key is `bound` or more: a number, or a datetime with a timezone."""
        return FrameMetadataCondition(key=self._key, operator="gte", value=_metadata_bound(bound))

    def lte(self, bound: Union[float, datetime]) -> FrameMetadataCondition:
        """Matches frames whose value for the key is `bound` or less: a number, or a datetime with a timezone."""
        return FrameMetadataCondition(key=self._key, operator="lte", value=_metadata_bound(bound))


def _metadata_bound(bound: Union[float, datetime]) -> Union[float, str]:
    return bound.isoformat() if isinstance(bound, datetime) else bound


class _FrameMetricField:
    def __init__(self, name: FrameMetricName) -> None:
        self._name = name

    def gte(self, bound: float) -> FrameMetricCondition:
        """Matches frames whose metric is `bound` or more."""
        return FrameMetricCondition(key=self._name, operator="gte", value=bound)

    def lte(self, bound: float) -> FrameMetricCondition:
        """Matches frames whose metric is `bound` or less."""
        return FrameMetricCondition(key=self._name, operator="lte", value=bound)


class _FrameFields:
    def metadata(self, key: str) -> _FrameMetadataField:
        """A key in your organization's metadata schema, on a frame."""
        return _FrameMetadataField(key)

    def metric(self, name: FrameMetricName) -> _FrameMetricField:
        """A metric of a frame."""
        return _FrameMetricField(name)


class F:
    """The fields a query can filter on. Each operator returns a condition for :attr:`CurationQuery.filters`.

    - `F.file_name`: `eq`, `is_in` and `not_in` match the whole name. `contains_text` and `not_contains_text` match
      part of it, ignoring case.
    - `F.data_type`: `eq`, `is_in` and `not_in`, with any :class:`encord.orm.storage.StorageItemType` except
      `DICOM_FILE`.
    - `F.mime_type`: `eq`, `is_in` and `not_in`, with values such as `image/jpeg`.
    - `F.uploaded_at`: `gte` and `lte`, each including its bound. Times must have a timezone.
    - `F.metadata(key)`: a key in your organization's metadata schema, which needs premium access to Index. The key's
      type decides its operators: text takes `eq`, `is_in`, `not_in`, `contains_text` and `not_contains_text`; enum
      and uuid take `eq`, `is_in` and `not_in`; number takes `eq`, `gte` and `lte`; datetime takes `gte` and `lte`;
      boolean takes `eq`. It matches only files that have the key. To filter on a key outside the schema, add it with
      :meth:`encord.metadata_schema.MetadataSchema.add_scalar` first.
    - `F.metric(name)`: the file's size, `fileSize`, in bytes, with `gte` and `lte`. It needs premium access to Index.
    - `F.frame.metadata(key)`: like `F.metadata(key)`, on a frame, without `not_in` and `not_contains_text`.
    - `F.frame.metric(name)`: a metric of a frame, with `gte` and `lte`. `width`, `height` and `area` are in pixels,
      and they and `aspectRatio` are always available. `brightness`, `contrast`, `sharpness`, `red`, `green` and `blue`
      run from 0 to 1 and need the scope's top-level folder to be upgraded in Index to compute quality metrics.
      `uniqueness` and `diversity` run from 0 to 1 and need it to compute advanced quality metrics.

    A file matches the `F.frame` conditions when one of its frames meets all of them, and they need premium access to
    Index. In :meth:`encord.user_client.EncordUserClient.query_frames`, a frame matches when it meets them all. An
    image's only frame is the image itself, and files without frames, such as audio files, never match them.

    Lists must contain between 1 and 1,000 values. Conditions on one field combine, so `gte` and `lte` together give
    a range.
    """

    file_name = _FileNameField()
    data_type = _DataTypeField()
    mime_type = _MimeTypeField()
    uploaded_at = _UploadedAtField()
    frame = _FrameFields()

    @staticmethod
    def metadata(key: str) -> _MetadataField:
        """A key in your organization's metadata schema."""
        return _MetadataField(key)

    @staticmethod
    def metric(name: MetricName) -> _MetricField:
        """A metric of the file."""
        return _MetricField(name)


class QueryItemsJobState(CamelStrEnum):
    """State of a :class:`QueryItemsJob`.

    **Values:**

    - **PENDING:** The job hasn't ended yet. Its ``processed`` and ``total`` say how far it has got.
    - **SUCCEEDED:** The job finished, and processed every file.
    - **FAILED:** The job failed. Files it had already processed stay processed; its ``error`` says why.
    - **CANCELLED:** The job was cancelled before it finished. Files it had already processed stay processed.
    - **UNKNOWN:** A state this SDK version does not recognize. Upgrade the SDK to see it.
    """

    PENDING = auto()
    SUCCEEDED = auto()
    FAILED = auto()
    CANCELLED = auto()

    UNKNOWN = "_UNKNOWN_"

    @classmethod
    def _missing_(cls, value: Any) -> "QueryItemsJobState":
        """Return UNKNOWN for any state added to the platform after this SDK version."""
        return cls.UNKNOWN


class QueryItemsJobFailure(BaseDTO):
    """A file that a :class:`QueryItemsJob` couldn't process."""

    item_uuid: UUID
    reason: str
    """Why, as a code such as ``link_failed``."""


class QueryItemsJobError(BaseDTO):
    """Why a :class:`QueryItemsJob` failed."""

    code: str
    """A code such as ``link_failed``."""
    message: str


class QueryItemsJob(BaseDTO):
    """A job that acts on the files a query matches, such as linking them to a dataset. Counts are in files."""

    job_id: UUID = Field(alias="id")
    state: QueryItemsJobState
    created_at: datetime
    finished_at: Optional[datetime] = None
    """When the job ended, or None until its state is final."""
    processed: int
    """Files the job has processed so far, whether or not it succeeded with them."""
    total: Optional[int] = None
    """Files the job will process, or None until it has worked that out."""
    applied: int
    """Files the job processed successfully."""
    skipped: Optional[int] = None
    """Files the job left as they were, or None for jobs that don't report them, such as dataset links."""
    failed: int
    """Files the job couldn't process."""
    failures: List[QueryItemsJobFailure] = Field(default_factory=list)
    """The first 100 files the job couldn't process."""
    error: Optional[QueryItemsJobError] = None
    """Why the job failed, once its state is ``FAILED``."""

    @dto_validator(mode="before")
    def _flatten_progress_and_result(cls, values: Any) -> Any:
        # The API nests the counts in `progress`, and the counts and failures in `result`. They're lifted to the top
        # level, where a key already there wins, so a nested key can't replace a field such as `state`.
        if not isinstance(values, dict):
            return values
        values = dict(values)
        for nested in ("progress", "result"):
            for key, value in (values.pop(nested, None) or {}).items():
                values.setdefault(key, value)
        return values
