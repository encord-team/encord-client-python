"""---
title: "Objects - Ontology Labels"
slug: "sdk-ref-objects-ont-labels"
hidden: false
metadata:
  title: "Objects - Ontology Labels"
  description: "Encord SDK Objects - Ontology Labels."
category: "64e481b57b6027003f20aaa0"
---
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Iterable,
    List,
    Literal,
    Optional,
    Sequence,
    Set,
    Tuple,
    Type,
    Union,
    cast,
    overload,
)

from typing_extensions import TypedDict

if TYPE_CHECKING:
    from encord.project import Project
from math import ceil
from uuid import UUID

from encord.client import EncordClientProject
from encord.client import LabelRow as OrmLabelRow
from encord.common.deprecated import deprecated
from encord.common.range_manager import RangeManager
from encord.common.time_parser import (
    format_datetime_to_long_string,
    format_datetime_to_long_string_optional,
    parse_datetime_optional,
)
from encord.constants.enums import DataType, SpaceType, is_geometric
from encord.exceptions import LabelRowError, WrongProjectTypeError
from encord.http.bundle import Bundle, BundleResultHandler, BundleResultMapper, bundled_operation
from encord.http.limits import (
    LABEL_ROW_BUNDLE_CREATE_LIMIT,
    LABEL_ROW_BUNDLE_GET_LIMIT,
)
from encord.objects import Shape
from encord.objects.bundled_operations import (
    BundledCreateRowsPayload,
    BundledGetRowsPayload,
    BundledGetStorageItemPayload,
    BundledSaveRowsPayload,
    BundledSetPriorityPayload,
    BundledWorkflowCompletePayload,
    BundledWorkflowReopenPayload,
)
from encord.objects.classification import Classification
from encord.objects.classification_instance import (
    ClassificationInstance,
)
from encord.objects.classification_ranges import resolve_classification_ranges
from encord.objects.constants import (  # pylint: disable=unused-import # for backward compatibility
    DEFAULT_CONFIDENCE,
    DEFAULT_MANUAL_ANNOTATION,
    ROOT_SPACE_ID,
)
from encord.objects.coordinates import (
    EVENT_SHAPES,
    AudioCoordinates,
    BitmaskCoordinates,
    BoundingBoxCoordinates,
    CircleCoordinates,
    Coordinates,
    Cuboid2DIsometricCoordinates,
    Cuboid2DPerspectiveCoordinates,
    CuboidCoordinates,
    EllipseCoordinates,
    HtmlCoordinates,
    PointCoordinate,
    PointCoordinate3D,
    PolygonCoordinates,
    PolygonCoordsToDict,
    PolylineCoordinates,
    RotatableBoundingBoxCoordinates,
    SkeletonCoordinates,
    TextCoordinates,
    TimeRangeCoordinates,
    frame_object_coordinates,
)
from encord.objects.events import event_ranges
from encord.objects.frames import (
    Frames,
    Range,
    Ranges,
    frames_class_to_frames_list,
    frames_class_to_ranges,
    ranges_to_list,
)
from encord.objects.html_node import HtmlRange
from encord.objects.metadata import DataGroupMetadata, DICOMSeriesMetadata, DICOMSliceMetadata
from encord.objects.ontology_object import Object
from encord.objects.ontology_object_instance import ObjectInstance
from encord.objects.ontology_structure import OntologyStructure
from encord.objects.spaces.annotation.base_annotation import (
    _AnnotationMetadata,
    _ClassificationAnnotation,
    _ObjectAnnotation,
)
from encord.objects.spaces.base_space import Space
from encord.objects.spaces.html_space import HTMLSpace
from encord.objects.spaces.image_space import ImageSpace
from encord.objects.spaces.mcap_spaces import McapSpaceManager
from encord.objects.spaces.multiframe_space.medical_space import MedicalSpace
from encord.objects.spaces.multiframe_space.pdf_space import PdfSpace
from encord.objects.spaces.multiframe_space.video_space import VideoSpace
from encord.objects.spaces.range_space.audio_space import AudioSpace
from encord.objects.spaces.range_space.point_cloud_space import PointCloudFileSpace
from encord.objects.spaces.range_space.text_space import TextSpace
from encord.objects.spaces.range_space.time_series_space import TimeSeriesSpace
from encord.objects.spaces.types import (
    ChildInfo,
    SceneMetadata,
    SpaceInfo,
)
from encord.objects.types import (
    AttributeDict,
    BaseFrameObject,
    ClassificationAnswer,
    DynamicAttributeObject,
    FrameObject,
    ObjectAction,
    ObjectAnswer,
    ObjectAnswerForGeometric,
    ObjectAnswerForHtml,
    ObjectAnswerForNonGeometric,
)
from encord.objects.utils import _lower_snake_case
from encord.ontology import Ontology
from encord.orm import storage as orm_storage
from encord.orm.label_row import (
    AnnotationTaskStatus,
    LabelRowMetadata,
    LabelStatus,
    WorkflowGraphNode,
)
from encord.storage import STORAGE_BUNDLE_CREATE_LIMIT, StorageItem
from encord.utilities.type_utilities import exhaustive_guard

log = logging.getLogger(__name__)

OntologyTypes = Union[Type[Object], Type[Classification]]
OntologyClasses = Union[Object, Classification]

# Placeholder UUID for detached (offline) label rows
_ZERO_UUID = str(UUID(int=0))


class _ParsedMediaMetadata(TypedDict):
    data_type: DataType
    number_of_frames: int
    fps: Optional[float]
    duration: Optional[float]
    width: Optional[int]
    height: Optional[int]
    audio_codec: Optional[str]
    audio_sample_rate: Optional[int]
    audio_bit_depth: Optional[int]
    audio_num_channels: Optional[int]
    file_type: Optional[str]


def _parse_custom_media_metadata(
    media_metadata: Union[
        orm_storage.CustomerProvidedImageMetadata,
        orm_storage.CustomerProvidedVideoMetadata,
        orm_storage.CustomerProvidedAudioMetadata,
        orm_storage.CustomerProvidedTextMetadata,
        orm_storage.CustomerProvidedPdfMetadata,
        List[orm_storage.CustomerProvidedImageMetadata],
    ],
) -> _ParsedMediaMetadata:
    """Infer DataType and compute metadata fields from customer-provided media metadata."""
    if isinstance(media_metadata, list):
        if not media_metadata:
            raise LabelRowError("Cannot create an IMG_GROUP label row from an empty list of images.")
        for item in media_metadata:
            if not isinstance(item, orm_storage.CustomerProvidedImageMetadata):
                raise LabelRowError(
                    f"IMG_GROUP metadata list must contain CustomerProvidedImageMetadata, got {type(item).__name__}"
                )
        return _ParsedMediaMetadata(
            data_type=DataType.IMG_GROUP,
            number_of_frames=len(media_metadata),
            fps=None,
            duration=None,
            width=None,
            height=None,
            audio_codec=None,
            audio_sample_rate=None,
            audio_bit_depth=None,
            audio_num_channels=None,
            file_type=media_metadata[0].mime_type,
        )
    elif isinstance(media_metadata, orm_storage.CustomerProvidedVideoMetadata):
        return _ParsedMediaMetadata(
            data_type=DataType.VIDEO,
            number_of_frames=ceil(media_metadata.fps * media_metadata.duration),
            fps=media_metadata.fps,
            duration=media_metadata.duration,
            width=media_metadata.width,
            height=media_metadata.height,
            audio_codec=None,
            audio_sample_rate=None,
            audio_bit_depth=None,
            audio_num_channels=None,
            file_type=media_metadata.mime_type,
        )
    elif isinstance(media_metadata, orm_storage.CustomerProvidedImageMetadata):
        return _ParsedMediaMetadata(
            data_type=DataType.IMAGE,
            number_of_frames=1,
            fps=None,
            duration=None,
            width=media_metadata.width,
            height=media_metadata.height,
            audio_codec=None,
            audio_sample_rate=None,
            audio_bit_depth=None,
            audio_num_channels=None,
            file_type=media_metadata.mime_type,
        )
    elif isinstance(media_metadata, orm_storage.CustomerProvidedAudioMetadata):
        return _ParsedMediaMetadata(
            data_type=DataType.AUDIO,
            number_of_frames=ceil(media_metadata.duration * media_metadata.sample_rate),
            fps=float(media_metadata.sample_rate),
            duration=media_metadata.duration,
            width=None,
            height=None,
            audio_codec=media_metadata.codec,
            audio_sample_rate=media_metadata.sample_rate,
            audio_bit_depth=media_metadata.bit_depth,
            audio_num_channels=media_metadata.num_channels,
            file_type=media_metadata.mime_type,
        )
    elif isinstance(media_metadata, orm_storage.CustomerProvidedTextMetadata):
        return _ParsedMediaMetadata(
            data_type=DataType.PLAIN_TEXT,
            number_of_frames=1,
            fps=None,
            duration=None,
            width=None,
            height=None,
            audio_codec=None,
            audio_sample_rate=None,
            audio_bit_depth=None,
            audio_num_channels=None,
            file_type=media_metadata.mime_type,
        )
    elif isinstance(media_metadata, orm_storage.CustomerProvidedPdfMetadata):
        return _ParsedMediaMetadata(
            data_type=DataType.PDF,
            number_of_frames=media_metadata.num_pages,
            fps=None,
            duration=None,
            width=None,
            height=None,
            audio_codec=None,
            audio_sample_rate=None,
            audio_bit_depth=None,
            audio_num_channels=None,
            file_type="application/pdf",
        )
    else:
        raise LabelRowError(f"Unsupported media metadata type: {type(media_metadata)}")


# Error message for uninitialized labelling
LABELLING_NOT_INITIALISED_ERROR_MESSAGE = (
    "For this operation you will need to initialize labelling first. Call the `.initialise_labels()` to do so first."
)


# Type mapping for runtime validation in get_space
SpaceLiteral = Literal[
    "video",
    "image",
    "image_sequence",
    "audio",
    "time_series",
    "text",
    "html",
    "medical",
    "pdf",
    "point_cloud",
]
SpaceClass = Union[
    VideoSpace,
    ImageSpace,
    AudioSpace,
    TimeSeriesSpace,
    TextSpace,
    HTMLSpace,
    MedicalSpace,
    PdfSpace,
    PointCloudFileSpace,
]


# Mainly here to allow type checking to ensure SpaceLiteral and SpaceEnum are in sync
def _get_space_literal_from_space_enum(space_enum: SpaceType) -> SpaceLiteral:
    if space_enum == SpaceType.VIDEO:
        return "video"
    elif space_enum == SpaceType.IMAGE:
        return "image"
    elif space_enum == SpaceType.IMAGE_SEQUENCE:
        return "image_sequence"
    elif space_enum == SpaceType.AUDIO:
        return "audio"
    elif space_enum == SpaceType.TIME_SERIES:
        return "time_series"
    elif space_enum == SpaceType.TEXT:
        return "text"
    elif space_enum == SpaceType.HTML:
        return "html"
    elif space_enum == SpaceType.MEDICAL_FILE or space_enum == SpaceType.MEDICAL_STACK:
        return "medical"
    elif space_enum == SpaceType.PDF:
        return "pdf"
    elif space_enum == SpaceType.SCENE_IMAGE:
        return "image"
    elif space_enum == SpaceType.POINT_CLOUD:
        raise LabelRowError(f"Space {space_enum} not yet implemented.")
    else:
        exhaustive_guard(space_enum, message=f"Missing space literal for space enum {space_enum}")


def _get_space_class_from_space_literal(space_literal: SpaceLiteral) -> Type[SpaceClass]:
    if space_literal == "video":
        return VideoSpace
    elif space_literal == "image":
        return ImageSpace
    elif space_literal == "image_sequence":
        return VideoSpace
    elif space_literal == "audio":
        return AudioSpace
    elif space_literal == "time_series":
        return TimeSeriesSpace
    elif space_literal == "text":
        return TextSpace
    elif space_literal == "html":
        return HTMLSpace
    elif space_literal == "medical":
        return MedicalSpace
    elif space_literal == "pdf":
        return PdfSpace
    elif space_literal == "point_cloud":
        return PointCloudFileSpace
    else:
        exhaustive_guard(space_literal, message=f"Missing space class for space type {space_literal}")


def _strip_object_numbers(node: Any) -> None:
    """Recursively delete every `objectNumber` key from an already-built `to_encord_dict()` export, in place."""
    if isinstance(node, dict):
        node.pop("objectNumber", None)
        for value in node.values():
            _strip_object_numbers(value)
    elif isinstance(node, list):
        for item in node:
            _strip_object_numbers(item)


class LabelRowV2:
    """This class represents a single label row. It corresponds to exactly one data row within a project and holds all
    the labels for that data row.

    You can access many metadata fields with this class directly. To read or write labels, you need to call
    :meth:`encord.objects.ontology_labels_impl.LabelRowV2.initialise_labels` first. To upload your added labels, call :meth:`encord.objects.ontology_labels_impl.LabelRowV2.save`.
    """

    def __init__(
        self,
        label_row_metadata: LabelRowMetadata,
        project_client: EncordClientProject,
        ontology: Ontology,
        *,
        _project_has_workflow_v3: bool = False,
    ) -> None:
        self._project_client = project_client
        self._ontology = ontology
        self._project_has_workflow_v3 = _project_has_workflow_v3
        self._label_row_read_only_data: LabelRowV2.LabelRowReadOnlyData = self._parse_label_row_metadata(
            label_row_metadata
        )

        self._is_labelling_initialised = False
        self._is_detached = False

        self._frame_to_hashes: defaultdict[int, Set[str]] = defaultdict(set)
        # ^ frames to object and classification hashes

        self._metadata: Optional[Union[DICOMSeriesMetadata, DataGroupMetadata]] = None
        self._frame_metadata: defaultdict[int, Optional[DICOMSliceMetadata]] = defaultdict(lambda: None)

        self._layout_key_to_space_id: dict[str, str] = {}
        self._space_map: dict[str, Space] = self._initiate_spaces(
            spaces_info=label_row_metadata.spaces,
        )
        self._space_objects_map: dict[str, ObjectInstance] = {}
        self._space_classifications_map: dict[str, ClassificationInstance] = {}
        self._mcap_spaces = McapSpaceManager(self, self._space_map)
        # Enriched MCAP rows are continuous scenes with an explicitly empty top-level `spaces` map. Keep this
        # separate from `is_event_based` so other continuous scene formats cannot opt into inferred spaces.
        self._mcap_trust_mode = False

        self._classifications_to_frames: defaultdict[Classification, Set[int]] = defaultdict(set)
        self._classifications_to_ranges: defaultdict[Classification, RangeManager] = defaultdict(RangeManager)

        self._objects_map: Dict[str, ObjectInstance] = dict()
        self._classifications_map: Dict[str, ClassificationInstance] = dict()
        # ^ conveniently a dict is ordered in Python. Use this to our advantage to keep the labels in order
        # at least at the final objects_index/classifications_index level.

        self._storage_item: Optional[StorageItem] = None

        # Enriched scene metadata from the label row response, the source of `is_event_based`. `_event_based` is a
        # test-only override that forces it either way.
        self._scene_metadata: dict[str, Any] = {}
        self._event_based: Optional[bool] = None

    def _check_not_event_based(self, method: str, reason: str) -> None:
        """Internal. Refuse a per-frame API on a row whose labels are sparse events on a continuous timeline.

        These rows have no frame grid: positions are nanosecond offsets and there is no image behind one.
        """
        if self.is_event_based:
            raise LabelRowError(
                f"`{method}` is not available on an event-based label row. {reason} Use `get_object_instances` "
                f"and `ObjectInstance.get_ranges` instead."
            )

    @property
    def is_event_based(self) -> bool:
        """Whether this label row is on a continuous timeline instead of a frame grid.

        This is `True` for scenes from self-contained (MCAP) recordings, and `False` for all other label rows. On an
        event-based label row, frame numbers are nanosecond offsets from the start of the recording, and classifications
        are stored as ranges instead of one entry per frame.

        Geometric objects on an event-based label row are stored as keyframe events. Per-frame reads on an
        :class:`encord.objects.ontology_object_instance.ObjectInstance` return read-only views, and per-frame writes
        raise an error. Use `ObjectInstance.upsert_event` and `ObjectInstance.delete_event` to write them instead.

        Returns:
            bool: `True` if the label row is event-based, `False` otherwise.

        Raises:
            LabelRowError: If labels have not been initialized.
        """
        if self._event_based is not None:
            return self._event_based
        self._check_labelling_is_initalised()
        return self.data_type == DataType.SCENE and bool(self._scene_metadata.get("isContinuous"))

    @classmethod
    def from_media_metadata(
        cls,
        ontology: Ontology,
        media_metadata: Union[
            orm_storage.CustomerProvidedImageMetadata,
            orm_storage.CustomerProvidedVideoMetadata,
            orm_storage.CustomerProvidedAudioMetadata,
            orm_storage.CustomerProvidedTextMetadata,
            orm_storage.CustomerProvidedPdfMetadata,
            List[orm_storage.CustomerProvidedImageMetadata],
        ],
        *,
        branch_name: str = "main",
    ) -> "LabelRowV2":
        """Create a detached label row from media metadata, without connecting to the Encord platform.

        Detached label rows can be used to generate labels programmatically for media files
        before they're uploaded. Labels can be serialized via ``to_encord_dict()`` for later
        bulk ingestion.

        Server-dependent operations (``save()``, ``initialise_labels()``, ``workflow_reopen()``,
        ``workflow_complete()``, etc.) will raise :class:`~encord.exceptions.LabelRowError` on
        a detached label row. Use :meth:`attach_to_project` to connect to a real project.

        The serialized dict from ``to_encord_dict()`` contains placeholder (zero) UUIDs for
        identity fields (``label_hash``, ``data_hash``, ``dataset_hash``). These are replaced
        with real server-side values when attached to a project.

        Args:
            ontology: The ontology to use for label creation.
            media_metadata: Metadata describing the media file. The data type is inferred
                from the metadata class:

                - :class:`~encord.orm.storage.CustomerProvidedImageMetadata` -> IMAGE
                - :class:`~encord.orm.storage.CustomerProvidedVideoMetadata` -> VIDEO
                - :class:`~encord.orm.storage.CustomerProvidedAudioMetadata` -> AUDIO
                - :class:`~encord.orm.storage.CustomerProvidedTextMetadata` -> PLAIN_TEXT
                - :class:`~encord.orm.storage.CustomerProvidedPdfMetadata` -> PDF
                - ``List[CustomerProvidedImageMetadata]`` -> IMG_GROUP
            branch_name: Branch name for the label row. Defaults to ``"main"``.

        Returns:
            A detached :class:`LabelRowV2` instance with labels initialized.
        """
        data_hash = _ZERO_UUID
        label_hash = _ZERO_UUID
        now = datetime.now()

        parsed = _parse_custom_media_metadata(media_metadata)

        label_row_metadata = LabelRowMetadata(
            label_hash=label_hash,
            branch_name=branch_name,
            created_at=now,
            last_edited_at=now,
            file_type=parsed["file_type"],
            data_hash=data_hash,
            dataset_hash=_ZERO_UUID,
            dataset_title="",
            data_title="",
            data_type=parsed["data_type"].to_upper_case_string(),
            data_link=None,
            label_status=LabelStatus.LABEL_IN_PROGRESS,
            annotation_task_status=AnnotationTaskStatus.QUEUED,
            workflow_graph_node=None,
            is_shadow_data=False,
            frames_per_second=parsed["fps"],
            number_of_frames=parsed["number_of_frames"],
            duration=parsed["duration"],
            height=parsed["height"],
            width=parsed["width"],
            audio_codec=parsed["audio_codec"],
            audio_sample_rate=parsed["audio_sample_rate"],
            audio_bit_depth=parsed["audio_bit_depth"],
            audio_num_channels=parsed["audio_num_channels"],
            spaces={},
        )

        # Build the empty labels dict for from_labels_dict()
        labels_dict = cls._build_empty_labels_dict(
            label_hash=label_hash,
            data_hash=data_hash,
            branch_name=branch_name,
            data_type=parsed["data_type"],
            media_metadata=media_metadata,
            now=now,
        )

        instance = cls(label_row_metadata, None, ontology)  # type: ignore[arg-type]
        instance.from_labels_dict(labels_dict)
        instance._is_detached = True
        return instance

    @staticmethod
    def _build_empty_labels_dict(
        *,
        label_hash: str,
        data_hash: str,
        branch_name: str,
        data_type: DataType,
        media_metadata: Union[
            orm_storage.CustomerProvidedImageMetadata,
            orm_storage.CustomerProvidedVideoMetadata,
            orm_storage.CustomerProvidedAudioMetadata,
            orm_storage.CustomerProvidedTextMetadata,
            orm_storage.CustomerProvidedPdfMetadata,
            List[orm_storage.CustomerProvidedImageMetadata],
        ],
        now: datetime,
    ) -> dict:
        """Construct the minimal valid labels dict for from_labels_dict()."""
        now_str = format_datetime_to_long_string(now)

        base: Dict[str, Any] = {
            "label_hash": label_hash,
            "branch_name": branch_name,
            "created_at": now_str,
            "last_edited_at": now_str,
            "data_hash": data_hash,
            "dataset_hash": str(UUID(int=0)),
            "dataset_title": "",
            "data_title": "",
            "data_type": data_type.value,
            "annotation_task_status": "QUEUED",
            "is_shadow_data": False,
            "object_answers": {},
            "classification_answers": {},
            "object_actions": {},
            "label_status": "LABEL_IN_PROGRESS",
            "spaces": {},
        }

        data_units: Dict[str, Any] = {}

        if isinstance(media_metadata, list):
            # IMG_GROUP: one data unit per image
            for idx, img_meta in enumerate(media_metadata):
                frame_hash = str(UUID(int=idx))
                data_units[frame_hash] = {
                    "data_hash": frame_hash,
                    "data_title": f"frame_{idx}",
                    "data_link": "",
                    "data_type": img_meta.mime_type,
                    "data_sequence": str(idx),
                    "width": img_meta.width,
                    "height": img_meta.height,
                    "labels": {},
                }
        elif isinstance(media_metadata, orm_storage.CustomerProvidedVideoMetadata):
            data_units[data_hash] = {
                "data_hash": data_hash,
                "data_title": "",
                "data_link": "",
                "data_type": media_metadata.mime_type,
                "data_sequence": 0,
                "width": media_metadata.width,
                "height": media_metadata.height,
                "labels": {},
                "data_duration": media_metadata.duration,
                "data_fps": media_metadata.fps,
            }
        elif isinstance(media_metadata, orm_storage.CustomerProvidedImageMetadata):
            data_units[data_hash] = {
                "data_hash": data_hash,
                "data_title": "",
                "data_link": "",
                "data_type": media_metadata.mime_type,
                "data_sequence": 0,
                "width": media_metadata.width,
                "height": media_metadata.height,
                "labels": {},
            }
        elif isinstance(media_metadata, orm_storage.CustomerProvidedAudioMetadata):
            data_units[data_hash] = {
                "data_hash": data_hash,
                "data_title": "",
                "data_link": "",
                "data_type": media_metadata.mime_type,
                "data_sequence": 0,
                "labels": {},
                "data_duration": media_metadata.duration,
                "audio_codec": media_metadata.codec,
                "audio_sample_rate": media_metadata.sample_rate,
                "audio_bit_depth": media_metadata.bit_depth,
                "audio_num_channels": media_metadata.num_channels,
            }
        elif isinstance(media_metadata, orm_storage.CustomerProvidedTextMetadata):
            data_units[data_hash] = {
                "data_hash": data_hash,
                "data_title": "",
                "data_link": "",
                "data_type": media_metadata.mime_type,
                "data_sequence": 0,
                "labels": {},
            }
        elif isinstance(media_metadata, orm_storage.CustomerProvidedPdfMetadata):
            data_units[data_hash] = {
                "data_hash": data_hash,
                "data_title": "",
                "data_link": "",
                "data_type": "application/pdf",
                "data_sequence": 0,
                "labels": {},
            }

        base["data_units"] = data_units
        return base

    @property
    def label_hash(self) -> Optional[str]:
        """Returns the hash of the label row.

        Returns:
            Optional[str]: The label row hash or None if not set.
        """
        return self._label_row_read_only_data.label_hash

    @property
    def branch_name(self) -> str:
        """Returns the branch name of the label row.

        Returns:
            str: The branch name.
        """
        return self._label_row_read_only_data.branch_name

    @property
    def data_hash(self) -> str:
        """Returns the hash of the data row.

        Returns:
            str: The data row hash.
        """
        return self._label_row_read_only_data.data_hash

    @property
    def group_hash(self) -> Optional[str]:
        """Returns the hash of the data group that this data unit belongs to.

        Only set if this label row is a child of a data group.

        Returns:
            Optional[str]: The data group hash, or `None` if the data unit is not part of a data group.
        """
        return self._label_row_read_only_data.group_hash

    @property
    def dataset_hash(self) -> str:
        """Returns the hash of the dataset.

        Returns:
            str: The dataset hash.
        """
        return self._label_row_read_only_data.dataset_hash

    @property
    def dataset_title(self) -> str:
        """Returns the title of the dataset.

        Returns:
            str: The dataset title.
        """
        return self._label_row_read_only_data.dataset_title

    @property
    def data_title(self) -> str:
        """Returns the title of the data row.

        Returns:
            str: The data row title.
        """
        return self._label_row_read_only_data.data_title

    @property
    def data_type(self) -> DataType:
        """Returns the data type of the label row.

        Returns:
            DataType: The data type.
        """
        return self._label_row_read_only_data.data_type

    @property
    def file_type(self) -> Optional[str]:
        """Returns the MIME type of the file, for example `image/jpeg`, `video/mp4`, or `text/html`.

        This is `None` for image groups once labels are initialized, because an image group has no single underlying
        file. Use :meth:`encord.objects.ontology_labels_impl.LabelRowV2.get_frames_metadata` to get the file type of
        each image.

        Returns:
            Optional[str]: The MIME type, or `None` if not set.
        """
        return self._label_row_read_only_data.file_type

    @property
    def client_metadata(self) -> Optional[dict]:
        """Returns the client metadata of the data unit.

        This is only populated if the label row was listed with `include_client_metadata=True`, for example
        `project.list_label_rows_v2(include_client_metadata=True)`. Otherwise, it is `None`.

        Returns:
            Optional[dict]: The client metadata, or `None` if it was not requested or is not set.
        """
        return self._label_row_read_only_data.client_metadata

    @property
    def label_status(self) -> LabelStatus:
        """Returns the current labeling status of the label row.

        Only supported for projects that don't use workflows. For workflow projects, use
        :class:`encord.objects.ontology_labels_impl.LabelRowV2.workflow_graph_node` instead.

        For more details, see the
        `workflow documentation <https://docs.encord.com/sdk-documentation/projects-sdk/sdk-workflows-stages>`_.

        Returns:
            LabelStatus: The current labeling status.

        Raises:
            WrongProjectTypeError: If the project uses workflows, including Workflow V3.
                On Workflow V3 projects, use the task's `status` instead.
        """
        self._check_not_workflow_v3("label_status", "Use `status` on the task from `project.workflow_v3`.")
        if self.__is_tms2_project:
            raise WrongProjectTypeError(
                '"label_status" property returns incorrect results for workflow-based projects.\
             Please use "workflow_graph_node" property instead.'
            )

        return self._label_row_read_only_data.label_status

    @property
    def annotation_task_status(self) -> AnnotationTaskStatus:
        """Returns the current annotation task status of the label row.

        Only supported for projects that don't use workflows. For workflow projects, use
        :class:`encord.objects.ontology_labels_impl.LabelRowV2.workflow_graph_node` instead.

        For more details, see the
        :ref:`workflow documentation <https://docs.encord.com/sdk-documentation/projects-sdk/sdk-workflows-stages>`.

        Returns:
            AnnotationTaskStatus: The current annotation task status.

        Raises:
            WrongProjectTypeError: If the project uses workflows, including Workflow V3.
                On Workflow V3 projects, use the task's `status` instead.
        """
        self._check_not_workflow_v3("annotation_task_status", "Use `status` on the task from `project.workflow_v3`.")
        if self.__is_tms2_project:
            raise WrongProjectTypeError(
                '"annotation_task_status" property returns incorrect results for workflow-based projects.\
             Please use "workflow_graph_node" property instead.'
            )

        assert self._label_row_read_only_data.annotation_task_status is not None  # Never None for Workflow projects

        return self._label_row_read_only_data.annotation_task_status

    @property
    def workflow_graph_node(self) -> Optional[WorkflowGraphNode]:
        """Returns the workflow graph node associated with the label row.

        Returns:
            Optional[WorkflowGraphNode]: The workflow graph node or None if not set.
        """
        return self._label_row_read_only_data.workflow_graph_node

    @property
    def is_shadow_data(self) -> bool:
        """Indicates whether the data unit is shadow data.

        Shadow data is a per-user copy of a data unit. Encord creates shadow data when a project is linked to a source
        project for Benchmark QA or annotator training.

        Returns:
            bool: `True` if the data unit is shadow data, `False` otherwise.
        """
        return self._label_row_read_only_data.is_shadow_data

    @property
    def created_at(self) -> Optional[datetime]:
        """Returns the creation date of the label row.

        Returns:
            Optional[datetime]: The creation date or None if not yet created.
        """
        return self._label_row_read_only_data.created_at

    @property
    def last_edited_at(self) -> Optional[datetime]:
        """Returns the last edited date of the label row.

        Returns:
            Optional[datetime]: The last edited date or None if not yet edited.
        """
        return self._label_row_read_only_data.last_edited_at

    @property
    def number_of_frames(self) -> int:
        """Returns the number of frames in the label row.

        Returns:
            int: The number of frames.
        """
        return self._label_row_read_only_data.number_of_frames

    @property
    def duration(self) -> Optional[float]:
        """Returns the duration of the video data type.

        Returns:
            Optional[float]: The duration or None if not applicable.
        """
        return self._label_row_read_only_data.duration

    @property
    def fps(self) -> Optional[float]:
        """Returns the frames per second (fps) of the video data type.

        Returns:
            Optional[float]: The fps or None if not applicable.
        """
        return self._label_row_read_only_data.fps

    @property
    def data_link(self) -> Optional[str]:
        """Returns the data link to the underlying object in either cloud storage or Encord storage. This will be `None`
        for DICOM series or image groups created without performance optimizations, as there is no single underlying
        file for these data types.

        This property will contain a signed URL if :meth:`encord.objects.ontology_labels_impl.LabelRowV2.initialise_labels` was called with `include_signed_url=True`.

        Returns:
            Optional[str]: The data link or None if not applicable.
        """
        return self._label_row_read_only_data.data_link

    @property
    def width(self) -> Optional[int]:
        """Returns the width of the image data type.

        This is `None` for image groups without performance optimization, as there is no single underlying width
        for this data type.

        Returns:
            Optional[int]: The width or None if not applicable.
        """
        return self._label_row_read_only_data.width

    @property
    def height(self) -> Optional[int]:
        """Returns the height of the image data type.

        This is `None` for image groups without performance optimization, as there is no single underlying height
        for this data type.

        Returns:
            Optional[int]: The height or None if not applicable.
        """
        return self._label_row_read_only_data.height

    @property
    def audio_codec(self) -> Optional[str]:
        """Returns the codec of the audio data type.

        This only applies to audio data types, and returns None for all other data types.

        Returns:
            Optional[str]: The codec or None if not applicable.
        """
        return self._label_row_read_only_data.audio_codec

    @property
    def audio_sample_rate(self) -> Optional[int]:
        """Returns the sample rate of the audio data type.

        This only applies to audio data types, and returns None for all other data types.

        Returns:
            Optional[int]: The sample rate or None if not applicable.
        """
        return self._label_row_read_only_data.audio_sample_rate

    @property
    def audio_bit_depth(self) -> Optional[int]:
        """Returns the bit depth of the audio data type.

        This only applies to audio data types, and returns None for all other data types.

        Returns:
            Optional[int]: The bit depth or None if not applicable.
        """
        return self._label_row_read_only_data.audio_bit_depth

    @property
    def audio_num_channels(self) -> Optional[int]:
        """Returns the number of channels of the audio data type.

        This only applies to audio data types, and returns None for all other data types.

        Returns:
            Optional[int]: The number of channels or None if not applicable.
        """
        return self._label_row_read_only_data.audio_num_channels

    @property
    def backing_item_uuid(self) -> Optional[UUID]:
        """Returns the unique identifier (UUID) for the backing storage item associated with this label row.

        While it is always included in server responses, it is marked as optional for backward compatibility with earlier versions.

        Returns:
            Optional[UUID]: The backing storage item id or None if not found.
        """
        # TODO: Mark required in 0.2 release
        return self._label_row_read_only_data.backing_item_uuid

    @property
    def task_uuid(self) -> Optional[UUID]:
        """Returns the UUID of the workflow task for this data unit.

        Only works for workflow projects. The task belongs to the data unit's current stage, so the UUID
        changes when the data unit moves to another stage.

        Returns:
            Optional[UUID]: The workflow task UUID. On projects that use Workflow V3
                (`project.has_workflow_v3`), `None` if the row has no task visible to you.

        Raises:
            WrongProjectTypeError: If used with a project that doesn't use workflows.
        """
        if not self._project_has_workflow_v3 and not self.__is_tms2_project:
            raise WrongProjectTypeError('"task_uuid" property only works with workflow-based projects.')

        return self._label_row_read_only_data.task_uuid

    @property
    def priority(self) -> Optional[float]:
        """Returns the priority of the workflow task for this data unit.

        Only works for workflow projects. This is `None` for label rows in the Complete stage.

        Returns:
            Optional[float]: The task priority, from 0.0 to 1.0, or `None` if not applicable.

        Raises:
            WrongProjectTypeError: If the project doesn't use workflows, or uses Workflow V3.
                On Workflow V3 projects, use the task's `priority` instead.
        """
        self._check_not_workflow_v3("priority", "Use `priority` on the task from `project.workflow_v3`.")
        if not self.__is_tms2_project:
            raise WrongProjectTypeError('"priority" property only works with workflow-based projects.')

        return self._label_row_read_only_data.priority

    @property
    def is_valid(self) -> bool:
        """Indicates if the labels are valid.

        For labels uploaded via the SDK, a check is run to ensure that the labels are valid.
        This property returns `True` if the labels have correct structure and match the project ontology.

        If it is `False`, then loading the labels via `LabelRowV2` will raise an error, and the label editor
        will not be able to load the labels.

        You can call :meth:`encord.objects.ontology_labels_impl.LabelRowV2.get_validation_errors` to get the validation error messages.

        Returns:
            bool: True if the labels are valid, False otherwise.
        """
        return self._label_row_read_only_data.is_valid

    @property
    def ontology_structure(self) -> OntologyStructure:
        """Returns the ontology structure of the project that this label row belongs to.

        Use it to find the ontology objects and classifications that you need to create object and classification
        instances, for example with `label_row.ontology_structure.get_child_by_title("Car", type_=Object)`.

        Returns:
            OntologyStructure: The ontology structure.
        """
        return self._ontology.structure

    @property
    def is_labelling_initialised(self) -> bool:
        """Checks whether labels have been initialized.

        If this is `False`, call :meth:`encord.objects.ontology_labels_impl.LabelRowV2.initialise_labels` before you
        read or write object or classification instances.

        Returns:
            bool: `True` if labels are initialized, `False` otherwise.
        """
        return self._is_labelling_initialised

    @property
    def is_detached(self) -> bool:
        """Checks whether this label row is detached (not connected to Encord).

        Detached label rows are created with :meth:`encord.objects.ontology_labels_impl.LabelRowV2.from_media_metadata`
        and can't perform server operations until you attach them to a project with
        :meth:`encord.objects.ontology_labels_impl.LabelRowV2.attach_to_project`.

        Returns:
            bool: `True` if the label row is detached, `False` otherwise.
        """
        return self._is_detached

    @property
    def __is_tms2_project(self) -> bool:
        return self.workflow_graph_node is not None

    @property
    def assigned_user_email(self) -> Optional[str]:
        """Returns the email of the user assigned to the current annotation or review task.

        Only applies to workflow projects. This is `None` when the task is complete or nobody is assigned.
        Always `None` on projects that use Workflow V3 (`project.has_workflow_v3`); use the task's
        `assignment` instead.

        Returns:
            Optional[str]: The email of the assigned user, or `None`.
        """
        return self._label_row_read_only_data.assigned_user_email

    @property
    def last_actioned_by_user_email(self) -> Optional[str]:
        """Returns the email of the user who last acted on the task for this data unit.

        Always `None` on projects that use Workflow V3 (`project.has_workflow_v3`).

        Returns:
            Optional[str]: The email of the user who last acted on the task, or `None`.
        """
        return self._label_row_read_only_data.last_actioned_by_user_email

    def get_storage_item(self, get_signed_urls: bool = False) -> StorageItem:
        """Returns the storage item that backs this label row.

        Use the storage item to get details such as the storage folder, signed URL, creation date, item type, and client
        metadata.

        The storage item is fetched on the first call (or by
        :meth:`encord.objects.ontology_labels_impl.LabelRowV2.initialise_storage_item`) and then cached, so
        `get_signed_urls` only takes effect if the item has not been fetched yet. `StorageItem.get_signed_url()` fetches
        a signed URL on demand if the cached item doesn't have one.

        Args:
            get_signed_urls: If `True`, request a signed URL when fetching the storage item.

        Returns:
            StorageItem: The storage item.

        Raises:
            LabelRowError: If the label row is detached or has no backing storage item.
        """
        self._check_not_detached("get_storage_item")
        if self._label_row_read_only_data.backing_item_uuid is None:
            raise LabelRowError("Storage item is not found for the label row")

        if not self._storage_item:
            self._storage_item = StorageItem._get_item(
                self._project_client._api_client,
                self._label_row_read_only_data.backing_item_uuid,
                get_signed_url=get_signed_urls,
            )

        return self._storage_item

    def initialise_storage_item(self, get_signed_url: bool = False, bundle: Optional[Bundle] = None) -> None:
        """Fetches the storage item that backs this label row from Encord and caches it.

        After this call, :meth:`encord.objects.ontology_labels_impl.LabelRowV2.get_storage_item` returns the cached item
        without making another request. Pass a bundle to fetch the storage items of many label rows in fewer requests.

        Args:
            get_signed_url: If `True`, request a signed URL for the item. You can then read it with
                `label_row.get_storage_item().get_signed_url()`.
            bundle: If not provided, the storage item is fetched immediately. If provided, the fetch is deferred and
                performed together with the other operations in the bundle.

        Raises:
            LabelRowError: If the label row is detached or has no backing storage item.
        """
        self._check_not_detached("initialise_storage_item")

        if self._label_row_read_only_data.backing_item_uuid is None:
            raise LabelRowError("Storage item is not found for the label row")

        bundled_operation(
            bundle,
            operation=self._project_client._api_client.get_bound_operation(StorageItem._get_items_bulk),
            payload=BundledGetStorageItemPayload(
                item_uuids=[str(self._label_row_read_only_data.backing_item_uuid)],
                get_signed_url=get_signed_url,
            ),
            result_mapper=BundleResultMapper[orm_storage.StorageItem](
                result_mapping_predicate=lambda r: str(r.uuid),
                result_handler=BundleResultHandler(
                    predicate=str(self._label_row_read_only_data.backing_item_uuid), handler=self._set_orm_item
                ),
            ),
            limit=STORAGE_BUNDLE_CREATE_LIMIT,
        )

    def _set_orm_item(self, orm_storage_item: orm_storage.StorageItem) -> None:
        self._storage_item = StorageItem(self._project_client._api_client, orm_storage_item)

    def initialise_labels(
        self,
        include_object_feature_hashes: Optional[Set[str]] = None,
        include_classification_feature_hashes: Optional[Set[str]] = None,
        include_reviews: bool = False,
        include_archived: bool = False,
        overwrite: bool = False,
        bundle: Optional[Bundle] = None,
        *,
        include_signed_url: bool = False,
    ) -> None:
        """Downloads the labels for this label row from Encord so that you can read and edit them.

        Call this method (or :meth:`encord.objects.ontology_labels_impl.LabelRowV2.from_labels_dict`) before you read or
        write object and classification instances. If the label row doesn't exist on Encord yet (`label_hash` is
        `None`), this method creates it.

        To download only some labels, filter by feature hash. Only use filters to read labels. If you save a label row
        that was initialized with a filter, the labels that were filtered out are deleted from Encord.

        Pass a bundle to initialize many label rows in fewer requests.

        Args:
            include_object_feature_hashes: If `None`, all objects are included. Otherwise, only objects with these
                feature hashes are included. Saving a label row initialized with this filter deletes all other objects
                from Encord.
            include_classification_feature_hashes: If `None`, all classifications are included. Otherwise, only
                classifications with these feature hashes are included. Saving a label row initialized with this filter
                deletes all other classifications from Encord.
            include_reviews: If `True`, also download read-only information about the reviews of the label row.
            include_archived: If `True`, also include labels whose ontology features are archived.
            overwrite: If `True`, replace any labels already held in this object with the labels stored on Encord. If
                `False` and labels are already initialized, an error is raised.
            bundle: If not provided, labels are downloaded immediately. If provided, the download is deferred and
                performed together with the other operations in the bundle.
            include_signed_url: If `True`, :class:`encord.objects.ontology_labels_impl.LabelRowV2.data_link` contains a
                signed URL.

        Raises:
            LabelRowError: If labels are already initialized and `overwrite` is `False`, or if the label row is
                detached.

        Example:
            >>> label_row = project.list_label_rows_v2(data_title_eq="my_image.jpg")[0]
            >>> label_row.initialise_labels()
            >>> for object_instance in label_row.get_object_instances():
            ...     print(object_instance.object_name)
        """
        self._check_not_detached("initialise_labels")
        if self.is_labelling_initialised and not overwrite:
            raise LabelRowError(
                "You are trying to re-initialize a label row that has already been initialized. This would overwrite "
                "current labels. If this is your intend, set the `overwrite` flag to `True`."
            )

        if not self.label_hash:
            # If label_hash is None, it means we need to explicitly create the label row first
            bundled_operation(
                bundle,
                operation=self._project_client.create_label_rows,
                payload=BundledCreateRowsPayload(
                    uids=[self.data_hash], get_signed_url=include_signed_url, branch_name=self.branch_name
                ),
                result_mapper=BundleResultMapper[OrmLabelRow](
                    result_mapping_predicate=lambda r: r["data_hash"],
                    result_handler=BundleResultHandler(predicate=self.data_hash, handler=self.from_labels_dict),
                ),
                limit=LABEL_ROW_BUNDLE_CREATE_LIMIT,
            )
        else:
            bundled_operation(
                bundle,
                operation=self._project_client.get_label_rows,
                payload=BundledGetRowsPayload(
                    uids=[self.label_hash],
                    get_signed_url=include_signed_url,
                    include_object_feature_hashes=include_object_feature_hashes,
                    include_classification_feature_hashes=include_classification_feature_hashes,
                    include_reviews=include_reviews,
                    include_archived=include_archived,
                ),
                result_mapper=BundleResultMapper[OrmLabelRow](
                    result_mapping_predicate=lambda r: r["label_hash"],
                    result_handler=BundleResultHandler(predicate=self.label_hash, handler=self.from_labels_dict),
                ),
                limit=LABEL_ROW_BUNDLE_GET_LIMIT,
            )

    def from_labels_dict(self, label_row_dict: dict, *, preserve_identity: bool = False) -> None:
        """Initialize the LabelRow from a label row dictionary.

        This function also initializes the label row. It resets all the labels currently
        stored within this class.

        Args:
            label_row_dict: The dictionary of all labels in the Encord format.
            preserve_identity: If True, the current row's identity fields (label_hash,
                data_hash, dataset_hash, branch_name, and IMG_GROUP frame hashes) are
                preserved instead of being overwritten from the dict.
        """
        if preserve_identity:
            saved_identity = self._extract_identity()

        self._is_labelling_initialised = True
        self._scene_metadata = label_row_dict.get("scene") or {}

        self._label_row_read_only_data = self._parse_label_row_dict(label_row_dict)
        self._mcap_trust_mode = self.is_event_based and label_row_dict.get("spaces") == {}
        self._mcap_spaces.reset()
        self._frame_to_hashes = defaultdict(set)
        self._classifications_to_frames = defaultdict(set)
        self._classifications_to_ranges = defaultdict(RangeManager)

        self._metadata = None
        self._frame_metadata = defaultdict(lambda: None)

        self._objects_map = dict()
        self._classifications_map = dict()

        self._space_objects_map = {}
        self._space_classifications_map = {}
        for space in self._space_map.values():
            space._reset_labels()

        # We need to do below three in order:
        # 1. Parse labels on root
        # 2. Parse labels on spaces
        # 3. Add dynamic attributes to objects on root & spaces
        self._parse_labels_from_dict(label_row_dict)
        spaces_dict = label_row_dict.get("spaces", {})
        if label_row_dict.get("data_type") == DataType.SCENE.value:
            spaces_dict = self._add_scene_image_labels_to_spaces(label_row_dict, spaces_dict)
            if self._mcap_trust_mode:
                spaces_dict = self._mcap_spaces.add_labels_to_spaces(
                    label_row_dict,
                    spaces_dict,
                    object_answers=label_row_dict["object_answers"],
                    classification_answers=label_row_dict["classification_answers"],
                )
        self._parse_space_labels(
            spaces_info=spaces_dict,
            object_answers=label_row_dict["object_answers"],
            classification_answers=label_row_dict["classification_answers"],
        )
        self._add_action_answers(label_row_dict)

        if preserve_identity:
            self._apply_identity(**saved_identity)

    def get_image_hash(self, frame_number: int) -> Optional[str]:
        """Returns the image hash for a frame number.

        Args:
            frame_number: The frame number.

        Returns:
            Optional[str]: The image hash if the frame number is within bounds, `None` otherwise.

        Raises:
            LabelRowError: If labels have not been initialized, or if the data type is not an image or image group.
        """
        self._check_labelling_is_initalised()

        if self.data_type not in (DataType.IMAGE, DataType.IMG_GROUP):
            raise LabelRowError("This function is only supported for label rows of image or image group data types.")

        return self._label_row_read_only_data.frame_to_image_hash.get(frame_number)

    def _add_scene_image_labels_to_spaces(
        self, label_row_dict: dict, spaces_dict: dict[str, SpaceInfo]
    ) -> dict[str, SpaceInfo]:
        ret = dict(spaces_dict)
        scene_image_key_to_space_id: dict[tuple[str, str], str] = {}
        for space_id, space_info in spaces_dict.items():
            if space_info["space_type"] != SpaceType.SCENE_IMAGE:
                continue
            full_space_info = self._space_map[space_id]._space_info if "scene_info" not in space_info else space_info
            scene_info = full_space_info["scene_info"]
            start_frame = scene_info.get("start_frame")
            if start_frame is not None:
                scene_image_key_to_space_id[(scene_info["stream_id"], str(start_frame))] = space_id
            scene_image_key_to_space_id.setdefault((scene_info["stream_id"], str(scene_info["event_index"])), space_id)

        for data_unit in label_row_dict.get("data_units", {}).values():
            for label_key, labels in data_unit.get("labels", {}).items():
                space_id = label_key
                label_space_info: Optional[SpaceInfo] = ret.get(space_id)
                if label_space_info is None:
                    scene_key = label_key.split("#", maxsplit=1)
                    if len(scene_key) == 2:
                        space_id = scene_image_key_to_space_id.get((scene_key[0], scene_key[1]), label_key)
                        label_space_info = ret.get(space_id)
                if label_space_info is not None and label_space_info["space_type"] == SpaceType.SCENE_IMAGE:
                    ret[space_id] = {**label_space_info, "labels": labels}
        return ret

    def get_frame_number(self, image_hash: str) -> Optional[int]:
        """Returns the frame number for an image hash.

        Args:
            image_hash: The image hash.

        Returns:
            Optional[int]: The frame number of the image.

        Raises:
            LabelRowError: If labels have not been initialized, or if the data type is not an image or image group.
            KeyError: If the image hash is not in the label row.
        """
        self._check_labelling_is_initalised()

        if self.data_type not in (DataType.IMAGE, DataType.IMG_GROUP):
            raise LabelRowError("This function is only supported for label rows of image or image group data types.")
        return self._label_row_read_only_data.image_hash_to_frame[image_hash]

    def get_spaces(self) -> list[Space]:
        """Returns all spaces in the label row.

        Use this to see which spaces are available. To work with a specific space, use
        :meth:`encord.objects.ontology_labels_impl.LabelRowV2.get_space`.

        On a scene from a self-contained (MCAP) recording, the label row has no space metadata, so this method only
        lists the spaces it can infer. These are point clouds that have labels stored under a `stream@timestamp_ns` key,
        time series channels referenced by labels, and spaces that you already requested by ID. The list can be empty
        and is not a full inventory of the recording. Use `get_space(id=..., type_=...)` to get the space you want.

        Returns:
            list[Space]: All spaces in the label row.
        """
        return list(self._space_map.values())

    @overload
    def get_space(self, *, id: str, type_: Literal["video"]) -> VideoSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["image"]) -> ImageSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["image_sequence"]) -> VideoSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["audio"]) -> AudioSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["time_series"]) -> TimeSeriesSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["text"]) -> TextSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["html"]) -> HTMLSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["medical"]) -> MedicalSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["pdf"]) -> PdfSpace:
        pass

    @overload
    def get_space(self, *, id: str, type_: Literal["point_cloud"]) -> PointCloudFileSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["video"]) -> VideoSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["image"]) -> ImageSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["image_sequence"]) -> VideoSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["audio"]) -> AudioSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["time_series"]) -> TimeSeriesSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["text"]) -> TextSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["html"]) -> HTMLSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["medical"]) -> MedicalSpace:
        pass

    @overload
    def get_space(self, *, layout_key: str, type_: Literal["pdf"]) -> PdfSpace:
        pass

    @overload
    def get_space(self, *, file_name: str, type_: Literal["point_cloud"]) -> PointCloudFileSpace:
        pass

    @overload
    def get_space(self, *, file_name: str, type_: Literal["image"]) -> ImageSpace:
        pass

    @overload
    def get_space(self, *, stream_id: str, event_index: int = 0, type_: Literal["point_cloud"]) -> PointCloudFileSpace:
        pass

    @overload
    def get_space(self, *, stream_id: str, event_index: int = 0, type_: Literal["image"]) -> ImageSpace:
        pass

    @overload
    def get_space(self, *, stream_id: str, start_frame: int, type_: Literal["image"]) -> ImageSpace:
        pass

    def get_space(
        self,
        *,
        id: Optional[str] = None,
        layout_key: Optional[str] = None,
        type_: SpaceLiteral,
        stream_id: Optional[str] = None,
        event_index: int = 0,
        start_frame: Optional[int] = None,
        file_name: Optional[str] = None,
    ) -> Space:
        """Returns the space that matches the given identifier and type.

        Identify the space with one of `id`, `layout_key`, `stream_id`, or `file_name`. You can't pass both `id` and
        `layout_key`.

        On a scene from a self-contained (MCAP) recording, requesting `type_="point_cloud"` with an `id` of the form
        `stream@timestamp_ns` that has no labels yet creates an empty space, so that you can add segmentations to it.
        Requesting `type_="time_series"` with a non-empty channel ID does the same for time range labels. The label row
        has no metadata for these spaces, so the ID and type that you pass are used as given.

        Args:
            id: The ID of the space.
            layout_key: The layout key of the data unit within its data group layout.
            type_: The expected space type, for example `"image"`, `"video"`, or `"point_cloud"`. The space that is
                found must be of this type.
            stream_id: For scenes, the name of the stream.
            event_index: For scenes, the event index within `stream_id`. Defaults to 0.
            start_frame: For scene images, the frame where the image event starts. Used instead of `event_index` if set.
            file_name: The name of the file associated with the space.

        Returns:
            Space: The matching space, as the space class that matches `type_`.

        Raises:
            LabelRowError: If both `id` and `layout_key` are passed, if no matching space is found, or if the matching
                space is not of the type given in `type_`.
        """
        if id is not None and layout_key is not None:
            raise LabelRowError("Only one of id and layout_key can be specified.")

        expected_class = _get_space_class_from_space_literal(type_)
        space = None
        if id is not None:
            for element in self._space_map.values():
                if element.space_id == id:
                    space = element
                    break

        if space is None and id is not None and self._mcap_trust_mode:
            if type_ == "point_cloud":
                space = self._mcap_spaces.get_or_create_point_cloud_space(id)
            elif type_ == "time_series":
                space = self._mcap_spaces.get_or_create_time_series_space(id)

        if space is None and layout_key is not None:
            space_id = self._layout_key_to_space_id.get(layout_key)
            if space_id is not None:
                space = self._space_map[space_id]

        if stream_id is not None:
            for element in self._space_map.values():
                if (
                    isinstance(element, expected_class)
                    and isinstance(element, (ImageSpace, PointCloudFileSpace))
                    and isinstance(element.metadata, SceneMetadata)
                    and element.metadata.stream_id == stream_id
                    and (
                        element.metadata.start_frame == start_frame
                        if start_frame is not None
                        else element.metadata.event_index == event_index
                    )
                ):
                    space = element
                    break
            if space is None:
                if start_frame is not None:
                    raise LabelRowError(
                        f"Could not find space with given stream_id '{stream_id}' and start_frame '{start_frame}'."
                    )
                raise LabelRowError(
                    f"Could not find space with given stream_id '{stream_id}' and event_index '{event_index}'."
                )

        if file_name is not None:
            for element in self._space_map.values():
                if (
                    isinstance(element, expected_class)
                    and isinstance(element, (ImageSpace, PointCloudFileSpace))
                    and element.metadata.file_name == file_name
                ):
                    space = element
                    break
            if space is None:
                raise LabelRowError(f"Could not find space with given file_name '{file_name}'.")

        if space is None:
            space_identifier_error_message = ""
            if id is not None:
                available_ids = list(self._space_map.keys())
                space_identifier_error_message = (
                    f"Could not find space with given id '{id}'. Available space ids: {available_ids}"
                )
            elif layout_key is not None:
                available_layout_keys = list(self._layout_key_to_space_id.keys())
                space_identifier_error_message = (
                    f"Could not find space with given layout key '{layout_key}'. "
                    f"Available layout keys: {available_layout_keys}"
                )
            raise LabelRowError(space_identifier_error_message)

        # Runtime type validation
        if not isinstance(space, expected_class):
            space_identifier = id if id is not None else layout_key
            raise LabelRowError(
                f"Space with {'id' if id is not None else 'layout_key'} '{space_identifier}' is not of expected type '{type_}'. "
                f"Found {type(space).__name__} instead of {expected_class.__name__}."
            )

        return space

    def save(
        self,
        bundle: Optional[Bundle] = None,
        validate_before_saving: bool = False,
        renumber_objects: bool = False,
    ) -> None:
        """Uploads the labels in this label row to Encord.

        This overwrites the labels stored on Encord, including any changes that someone else made after you called
        :meth:`encord.objects.ontology_labels_impl.LabelRowV2.initialise_labels`.

        Args:
            bundle: If not provided, labels are saved immediately. If provided, the save is deferred and performed
                together with the other operations in the bundle.
            validate_before_saving: If `True`, Encord validates the labels against the project ontology and rejects the
                save if they are invalid. If `False` (default), the labels are saved without this check. You can check
                them afterwards with :class:`encord.objects.ontology_labels_impl.LabelRowV2.is_valid` and
                :meth:`encord.objects.ontology_labels_impl.LabelRowV2.get_validation_errors`.
            renumber_objects: If `True`, recompute the number of every object when saving, ignoring any `object_number`
                values that are set, including values read from Encord. If `False` (default), existing numbers are kept.

        Raises:
            LabelRowError: If labels have not been initialized, if the label row is detached, or if two objects of the
                same ontology object have the same `object_number`. Object numbers are only checked when
                `renumber_objects` is `False`.
            CorruptedLabelError: If `validate_before_saving` is `True` and the labels are invalid.

        Example:
            >>> label_row.initialise_labels()
            >>> # Add, change, or remove labels here.
            >>> label_row.save()
        """
        self._check_not_detached("save")
        self._check_labelling_is_initalised()
        assert self.label_hash is not None  # Checked earlier, assert is just to silence mypy
        if not renumber_objects:
            self._validate_object_numbers()

        bundled_operation(
            bundle,
            self._project_client.save_label_rows,
            payload=BundledSaveRowsPayload(
                uids=[self.label_hash],
                payload=[self.to_encord_dict(renumber_objects=renumber_objects)],
                validate_before_saving=validate_before_saving,
            ),
        )

    @property
    def metadata(self) -> Optional[Union[DICOMSeriesMetadata, DataGroupMetadata]]:
        """Returns the metadata of DICOM series and data groups.

        Returns:
            Optional[Union[DICOMSeriesMetadata, DataGroupMetadata]]: `DICOMSeriesMetadata` for DICOM data,
                `DataGroupMetadata` for data groups, or `None` for other data types.

        Raises:
            LabelRowError: If labels have not been initialized.
        """
        self._check_labelling_is_initalised()
        return self._metadata

    def get_frame_view(self, frame: Union[int, str] = 0) -> FrameView:
        """Returns a view of a single frame, which you can use to read and write the labels on that frame.

        On an event-based label row, `frame` is a nanosecond offset. Object reads on the view return every object whose
        range covers that offset, not only the objects with a keyframe at that offset. Adding objects through the view
        raises an error.

        Args:
            frame: The frame number, or the image hash for image and image group data. Defaults to the first frame.

        Returns:
            FrameView: A view of the frame.

        Raises:
            LabelRowError: If labels have not been initialized, or if the data type is audio or time series.
            KeyError: If `frame` is an image hash that is not in the label row.
        """
        self._method_not_supported_for_range_data_type()

        self._check_labelling_is_initalised()
        if isinstance(frame, str):
            frame_num = self.get_frame_number(frame)
            if frame_num is None:
                raise LabelRowError(f"Image hash {frame} not found in the label row")
        else:
            frame_num = frame

        return self.FrameView(self, self._label_row_read_only_data, frame_num)

    def _get_frame_metadata_list(self) -> List[LabelRowReadOnlyDataImagesDataEntry]:
        if self._label_row_read_only_data.data_type in [DataType.IMAGE, DataType.VIDEO]:
            return [
                self.LabelRowReadOnlyDataImagesDataEntry(
                    index=0,
                    title=self._label_row_read_only_data.data_title,
                    file_type=self._label_row_read_only_data.file_type or "",
                    height=self._label_row_read_only_data.height or 0,
                    width=self._label_row_read_only_data.width or 0,
                    image_hash=self._label_row_read_only_data.data_hash,
                )
            ]

        images_data = self._label_row_read_only_data.images_data
        if images_data is None:
            raise LabelRowError("Image data is not present in the label row")
        return images_data

    def get_frame_metadata(self, frame: Union[int, str] = 0) -> FrameViewMetadata:
        """Returns metadata for a single frame, such as its title, file type, and dimensions.

        Works for images, videos, and image groups, and doesn't require labels to be initialized. For image groups, the
        label row must have been listed with `include_images_data=True`.

        Args:
            frame: The frame number or the image hash. Defaults to the first frame.

        Returns:
            FrameViewMetadata: Metadata for the frame.

        Raises:
            LabelRowError: If the frame or image hash is not found, if the data type is not supported, or if image data
                is missing for an image group.
        """
        self._method_not_supported_for_range_data_type()

        images_data = self._get_frame_metadata_list()
        if isinstance(frame, str):
            data_meta = None
            for data in images_data:
                if data.image_hash == frame:
                    data_meta = data
                    break
            if data_meta is None:
                raise LabelRowError(f"Image hash {frame} not found in the label row")
        else:
            data_meta = None
            for data in images_data:
                if data.index == frame:
                    data_meta = data
                    break
            if data_meta is None:
                raise LabelRowError(f"Frame {frame} not found in the label row")

        return self.FrameViewMetadata(data_meta)

    def get_frames_metadata(self) -> List[FrameViewMetadata]:
        """Returns metadata for all frames, such as their titles, file types, and dimensions.

        Works for images, videos, and image groups, and doesn't require labels to be initialized. For images and videos,
        the list has one entry. For image groups, the label row must have been listed with `include_images_data=True`.

        Returns:
            List[FrameViewMetadata]: Metadata for each frame.

        Raises:
            LabelRowError: If the data type is not supported, or if image data is missing for an image group.
        """
        views = []

        images_data = self._get_frame_metadata_list()

        for data in images_data:
            views.append(self.FrameViewMetadata(data))
        return views

    def get_frame_views(self) -> List[FrameView]:
        """Returns views of all frames.

        Returns:
            List[FrameView]: A list of frame views, in frame order.

        Raises:
            LabelRowError: If labels have not been initialized, or if the label row is event-based.
        """
        self._check_labelling_is_initalised()
        self._check_not_event_based(
            "get_frame_views",
            "There is no frame grid to enumerate: the timeline is continuous and `number_of_frames` is `0`, so "
            "this would silently return an empty list for a row that does hold labels.",
        )
        ret = []
        for frame in range(self.number_of_frames):
            ret.append(self.get_frame_view(frame))
        return ret

    def get_object_instances(
        self, filter_ontology_object: Optional[Object] = None, filter_frames: Optional[Frames] = None
    ) -> List[ObjectInstance]:
        """Returns all object instances on the label row that match the given filters.

        Only objects on the label row itself are returned. Objects placed on a space, for example in a data group, are
        not included. To get those, use :meth:`encord.objects.ontology_labels_impl.LabelRowV2.get_space` and the space's
        `get_object_instances()` method.

        Args:
            filter_ontology_object: Optionally, only return instances of this ontology object.
            filter_frames: Optionally, only return objects that appear on these frames.

        Returns:
            List[ObjectInstance]: The object instances that match the filters.

        Raises:
            LabelRowError: If labels have not been initialized.

        Example:
            >>> from encord.objects import Object
            >>> label_row.initialise_labels()
            >>> car = label_row.ontology_structure.get_child_by_title("Car", type_=Object)
            >>> cars = label_row.get_object_instances(filter_ontology_object=car)
        """
        self._check_labelling_is_initalised()

        return self._get_object_instances(
            include_spaces=False, filter_ontology_object=filter_ontology_object, filter_frames=filter_frames
        )

    def _get_object_instances(
        self,
        include_spaces: bool,
        filter_ontology_object: Optional[Object] = None,
        filter_frames: Optional[Frames] = None,
    ) -> List[ObjectInstance]:
        """
        Internal method for getting all object instances that match the given filters.
        Also allows filtering by spaces, which the public method does not yet support.
        """
        self._check_labelling_is_initalised()

        ret: List[ObjectInstance] = list()

        # Ranges, not a frame list: on an event-based row a frame is a nanosecond offset, so expanding a range
        # would materialise billions of entries. Presence there is range containment, resolved per object below.
        filter_ranges = frames_class_to_ranges(filter_frames) if filter_frames is not None else []
        filtered_frames_list = (
            frames_class_to_frames_list(filter_frames)
            if filter_frames is not None and not self.is_event_based
            else list()
        )

        # Objects on label row
        for object_ in self._objects_map.values():
            # filter by ontology object
            if not (
                filter_ontology_object is None
                or object_.ontology_item.feature_node_hash == filter_ontology_object.feature_node_hash
            ):
                continue

            # filter by frame
            if filter_frames is None:
                append = True
            elif object_._is_event_based():
                append = object_._is_present_over(filter_ranges)
            else:
                append = False
                for frame in filtered_frames_list:
                    hashes = self._frame_to_hashes.get(frame, set())
                    if object_.object_hash in hashes:
                        append = True
                        break

            if append:
                ret.append(object_)

        # Objects in space
        if include_spaces:
            object_hashes: set[str] = (
                set()
            )  # Needed to filter out duplicate object instances that exist on multiple spaces
            for space in self._space_map.values():
                for object_ in space._objects_map.values():
                    if object_.object_hash in object_hashes:
                        continue

                    # filter by ontology object
                    if not (
                        filter_ontology_object is None
                        or object_.ontology_item.feature_node_hash == filter_ontology_object.feature_node_hash
                    ):
                        continue

                    # filter by frame
                    if filter_frames is None:
                        append = True
                    else:
                        append = False
                    for frame in filtered_frames_list:
                        if isinstance(space, VideoSpace):
                            object_hash_map_on_frame = space._frames_to_object_hash_to_annotation_data.get(frame, {})
                            if object_.object_hash in object_hash_map_on_frame:
                                append = True
                                break
                        elif isinstance(space, ImageSpace):
                            if frame != 0:
                                continue
                            if object_.object_hash in space._objects_map:
                                append = True
                                break
                        elif (
                            isinstance(space, AudioSpace)
                            or isinstance(space, TimeSeriesSpace)
                            or isinstance(space, TextSpace)
                        ):
                            # For backwards compatibility, range spaces are treated as being on frame=0
                            if frame != 0:
                                continue

                            if object_.object_hash in space._objects_map:
                                append = True
                                break

                    if append:
                        object_hashes.add(object_.object_hash)
                        ret.append(object_)

        return ret

    def _validate_object_numbers(self) -> None:
        """
        Calculate numbers being claimed by each object, and ensure there are no collisions within
        an ontology feature.
        """

        claimed: Dict[tuple, str] = {}

        def _check(object_hash: str, instance: ObjectInstance) -> None:
            object_number = instance.object_number
            if object_number is None:
                return
            key = (instance.feature_hash, object_number)
            claimant = claimed.get(key)
            if claimant is not None and claimant != object_hash:
                raise LabelRowError(
                    f"Cannot save: objects '{claimant}' and '{object_hash}' both claim "
                    f"object_number={object_number} for the same ontology feature ({instance.feature_hash}). "
                    "Each object_number must be unique per ontology object within a label row."
                )
            claimed[key] = object_hash

        for object_hash, instance in self._objects_map.items():
            _check(object_hash, instance)

        for space in self._space_map.values():
            for object_hash, instance in space._objects_map.items():
                _check(object_hash, instance)

    def add_object_instance(self, object_instance: ObjectInstance, force: bool = True) -> None:
        """Adds an object instance to the label row.

        Create the object instance from an ontology object, set its coordinates on one or more frames, and then add it
        to the label row. Call :meth:`encord.objects.ontology_labels_impl.LabelRowV2.save` to upload it.

        On an event-based label row, you can add an empty geometric object and then write its keyframes with
        `ObjectInstance.upsert_event`. Saving the label row raises an error until the object has at least one event, or
        until you remove the object.

        Args:
            object_instance: The object instance to add.
            force: If `True` (default), an object instance with the same object hash that is already on the label row is
                replaced. If `False`, an error is raised instead.

        Raises:
            LabelRowError: If labels have not been initialized, if the object instance is already on a label row or a
                space, if an object instance with the same object hash exists and `force` is `False`, if the object
                instance is not on any frames, or if the object instance doesn't fit the data type. For example, audio
                and time series data need range-only objects, and HTML files need objects with HTML coordinates.

        Example:
            >>> from encord.objects import Object
            >>> from encord.objects.coordinates import BoundingBoxCoordinates
            >>> label_row.initialise_labels()
            >>> car = label_row.ontology_structure.get_child_by_title("Car", type_=Object)
            >>> car_instance = car.create_instance()
            >>> car_instance.set_for_frames(
            ...     coordinates=BoundingBoxCoordinates(height=0.2, width=0.3, top_left_x=0.1, top_left_y=0.1),
            ...     frames=0,
            ... )
            >>> label_row.add_object_instance(car_instance)
            >>> label_row.save()
        """
        self._method_not_supported_for_range_data_type(range_only=object_instance.is_range_only())

        self._check_labelling_is_initalised()

        if object_instance._is_assigned_to_space():
            raise LabelRowError(
                "Object instance already exists on a space. It cannot be placed directly onto the label row. Please use Space.place_object instead."
            )

        if self.is_event_based and not object_instance.is_range_only():
            if object_instance.ontology_item.shape not in EVENT_SHAPES:
                raise LabelRowError(
                    f"Objects of shape `{object_instance.ontology_item.shape}` cannot be placed on an event-based "
                    f"label row; only {sorted(s.value for s in EVENT_SHAPES)} are supported."
                )

            # Two shapes of object are admissible: an empty one, to be authored with `upsert_event`, and one
            # whose stored entries are terminated events (a `copy()` of a saved object). Anything else is dense
            # authoring — `set_for_frames` never writes a delete marker — and its entries would be reinterpreted
            # as events, ending on a dangling upsert.
            events = object_instance._sorted_events()
            if events and events[-1].kind != "delete":
                raise LabelRowError(
                    "An event-based label row cannot accept an object with per-frame coordinates: they would be "
                    "reinterpreted as events, ending on an upsert with no closing `delete`. Add an empty object, "
                    "then write its keyframes with `ObjectInstance.upsert_event` and end it with `delete_event`."
                )
            object_instance._check_dynamic_answers_within(event_ranges(events))
        else:
            object_instance.is_valid()

        object_hash = object_instance.object_hash

        # We want to ensure that we are only adding the object_instance to a label_row
        # IF AND ONLY IF the file type is text/html and the object_instance has range_html set
        if self.file_type == "text/html" and object_instance.range_html is None:
            raise LabelRowError(
                "Unable to assign object instance without a html range to a html file. "
                f"Please ensure the object instance exists on frame=0, and has coordinates of type {HtmlCoordinates}."
            )
        elif self.file_type != "text/html" and object_instance.range_html is not None:
            raise LabelRowError(
                "Unable to assign object instance with a html range to a non-html file. "
                f"Please ensure the object instance does not have coordinates of type {HtmlCoordinates}."
            )

        if object_instance.is_assigned_to_label_row():
            raise LabelRowError(
                "The supplied ObjectInstance is already part of a LabelRowV2. You can only add a ObjectInstance to one "
                "LabelRowV2. You can do a ObjectInstance.copy() to create an identical ObjectInstance which is not part of "
                "any LabelRowV2."
            )

        if object_hash in self._objects_map and not force:
            raise LabelRowError(
                "The supplied ObjectInstance was already previously added. (the object_hash is the same)."
            )
        elif object_hash in self._objects_map and force:
            if self._objects_map[object_hash]._is_event_based():
                self.remove_object(self._objects_map[object_hash])
            else:
                self._objects_map.pop(object_hash)

        self._objects_map[object_hash] = object_instance
        object_instance._parent = self

        self._add_to_frame_to_hashes_map(object_instance, object_instance._stored_frames())

    def add_classification_instance(self, classification_instance: ClassificationInstance, force: bool = False) -> None:
        """Adds a classification instance to the label row.

        For images, videos, image groups, DICOM, NIfTI, PDF, and data groups, set the frames of the classification
        instance with `ClassificationInstance.set_for_frames` before you add it. For audio, text, and time series data,
        and for event-based label rows, create the classification instance with `range_only=True`.

        Args:
            classification_instance: The classification instance to add.
            force: If `False` (default), an error is raised if the label row already has a classification instance with
                the same classification hash, or an instance of the same classification on any of the same frames. If
                `True`, the instance is added anyway. An instance with the same classification hash is replaced, and for
                a global classification, all other instances of the same classification are removed.

        Raises:
            LabelRowError: If labels have not been initialized, if the classification instance is already on a label row
                or a space, if it conflicts with an existing instance and `force` is `False`, if it is not on any
                frames, or if it was not created with `range_only=True` on data that requires it.

        Example:
            >>> from encord.objects import Classification
            >>> label_row.initialise_labels()
            >>> notes = label_row.ontology_structure.get_child_by_title("Notes", type_=Classification)
            >>> notes_instance = notes.create_instance()
            >>> notes_instance.set_answer("Taken at night")
            >>> notes_instance.set_for_frames(frames=0)
            >>> label_row.add_classification_instance(notes_instance)
            >>> label_row.save()
        """
        self._check_labelling_is_initalised()

        if classification_instance._is_assigned_to_space():
            raise LabelRowError(
                "Classification instance already exists on a space. It cannot be placed directly onto the label row. Please use Space.place_classification instead."
            )

        classification_instance.is_valid()
        classification_hash = classification_instance.classification_hash

        if not classification_instance.is_range_only() and not is_geometric(self.data_type):
            raise LabelRowError(
                f"To add a ClassificationInstance object to a label row where data_type = {self.data_type},"
                "the ClassificationInstance object needs to be created with the "
                "range_only property set to True."
                "You can do ClassificationInstance(range_only=True) or "
                "Classification.create_instance(range_only=True) to achieve this."
            )
        elif not classification_instance.is_range_only() and self.is_event_based:
            # A frame-based classification stores an entry per frame. On a nanosecond timeline that is a billion
            # entries per second, and the row has no frame grid for them to sit on anyway.
            raise LabelRowError(
                "To add a ClassificationInstance to an event-based label row, the ClassificationInstance needs to "
                "be created with the range_only property set to True: its frames are nanosecond offsets, so it is "
                "held as ranges rather than per-frame entries. You can do ClassificationInstance(range_only=True) "
                "or Classification.create_instance(range_only=True) to achieve this."
            )
        elif classification_instance.is_assigned_to_label_row():
            raise LabelRowError(
                "Provided ClassificationInstance object is already attached to a different LabelRowV2 object. "
                "You can only add a ClassificationInstance to one label row. "
                "You can do a ClassificationInstance.copy() to create an identical ClassificationInstance which is not part of any label row."
            )
        elif classification_hash in self._classifications_map and not force:
            raise LabelRowError(
                f"A ClassificationInstance for classification hash '{classification_hash}' already exists on the label row object. "
                f"Pass 'force=True' to override it."
            )
        elif is_geometric(self.data_type) and not classification_instance.is_range_only():
            frames = set(_frame_views_to_frame_numbers(classification_instance.get_annotations()))
            is_present, already_present_ranges = self._is_classification_present_on_frames(
                classification_instance.ontology_item,
                frames,
            )

            if is_present and not force:
                location_msg = (
                    "globally"
                    if classification_instance.is_global()
                    else f"and has overlapping frames on the ranges {already_present_ranges}"
                )
                raise LabelRowError(
                    f"A ClassificationInstance '{classification_hash}' was already added {location_msg}."
                    f"Make sure that you only add classifications which are on frames where the same type of "
                    f"classification does not yet exist."
                )

            self._classifications_to_frames[classification_instance.ontology_item].update(frames)
            self._add_to_frame_to_hashes_map(classification_instance, frames)

        self._add_classification_instance_for_range(
            classification_instance=classification_instance,
            force=force,
        )
        self._classifications_map[classification_hash] = classification_instance

    def _add_classification_instance_for_range(
        self,
        classification_instance: ClassificationInstance,
        force: bool,
    ):
        classification_hash = classification_instance.classification_hash
        ranges_to_add = classification_instance.range_list

        is_present, already_present_ranges = self._is_classification_present_on_frames(
            classification_instance.ontology_item, ranges_to_add
        )

        if is_present and not force:
            location_msg = (
                "globally"
                if classification_instance.is_global()
                else f"and has overlapping frames on the ranges {already_present_ranges}"
            )
            raise LabelRowError(
                f"A ClassificationInstance '{classification_hash}' was already added {location_msg}."
                f"Make sure that you only add classifications which are on frames where the same type of "
                f"classification does not yet exist."
            )

        if force:
            # If it's a global classification, make sure to remove all other instances of the same ontology feature
            if classification_instance.is_global():
                for c_instance in list(self._classifications_map.values()):
                    if c_instance.feature_hash == classification_instance.feature_hash:
                        self._classifications_map.pop(c_instance.classification_hash)

        classification_instance._parent = self
        self._classifications_to_ranges[classification_instance.ontology_item].add_ranges(ranges_to_add)

    def remove_classification(self, classification_instance: ClassificationInstance):
        """Removes a classification instance from the label row.

        Args:
            classification_instance: The classification instance to remove.

        Raises:
            LabelRowError: If labels have not been initialized, or if the classification instance is on a space. Use the
                space's own methods to remove it.
            KeyError: If the classification instance is not on the label row.
        """
        self._check_labelling_is_initalised()

        if classification_instance._is_assigned_to_space():
            raise LabelRowError(
                "Classification instance already exists on a space. It cannot be removed directly from the label row. Please use Space.remove_classification instead."
            )

        classification_hash = classification_instance.classification_hash
        self._classifications_map.pop(classification_hash)

        range_manager = self._classifications_to_ranges[classification_instance.ontology_item]
        ranges_to_remove = classification_instance.range_list
        range_manager.remove_ranges(ranges_to_remove)

        if len(range_manager.ranges) == 0:
            del self._classifications_to_ranges[classification_instance.ontology_item]

        all_frames = self._classifications_to_frames[classification_instance.ontology_item]
        actual_frames = _frame_views_to_frame_numbers(classification_instance.get_annotations())
        for actual_frame in actual_frames:
            all_frames.remove(actual_frame)
        if len(all_frames) == 0:
            del self._classifications_to_frames[classification_instance.ontology_item]

        # The instance no longer has a parent
        classification_instance._parent = None

    def add_to_single_frame_to_hashes_map(
        self, label_item: Union[ObjectInstance, ClassificationInstance], frame: int
    ) -> None:
        # This is an internal function, it is not meant to be called by the SDK user.
        self._check_labelling_is_initalised()

        if isinstance(label_item, ObjectInstance):
            self._frame_to_hashes[frame].add(label_item.object_hash)
        elif isinstance(label_item, ClassificationInstance):
            self._frame_to_hashes[frame].add(label_item.classification_hash)
        else:
            raise NotImplementedError(f"Got an unexpected label item class `{type(label_item)}`")

    def get_classification_instances(
        self, filter_ontology_classification: Optional[Classification] = None, filter_frames: Optional[Frames] = None
    ) -> List[ClassificationInstance]:
        """Returns all classification instances on the label row that match the given filters.

        Only classifications on the label row itself are returned. Classifications placed on a space, for example in a
        data group, are not included. To get those, use :meth:`encord.objects.ontology_labels_impl.LabelRowV2.get_space`
        and the space's `get_classification_instances()` method.

        Args:
            filter_ontology_classification: Optionally, only return instances of this ontology classification.
            filter_frames: Optionally, only return classifications that appear on these frames.

        Returns:
            List[ClassificationInstance]: The classification instances that match the filters.

        Raises:
            LabelRowError: If labels have not been initialized.
        """
        self._check_labelling_is_initalised()

        return self._get_classification_instances(
            include_spaces=False,
            filter_ontology_classification=filter_ontology_classification,
            filter_frames=filter_frames,
        )

    def _get_classification_instances(
        self,
        include_spaces: bool,
        filter_ontology_classification: Optional[Classification] = None,
        filter_frames: Optional[Frames] = None,
    ) -> List[ClassificationInstance]:
        """
        Internal method for getting classification instances. Can choose whether to include classification instances on spaces in this.
        """
        self._check_labelling_is_initalised()

        ret: List[ClassificationInstance] = list()

        for classification in self._classifications_map.values():
            # filter by ontology object
            if not (
                filter_ontology_classification is None
                or classification.ontology_item.feature_node_hash == filter_ontology_classification.feature_node_hash
            ):
                continue

            # Filter by frame as a range intersection, never by expanding the filter: on an event-based row a
            # frame is a nanosecond offset and a `Range` filter can span billions of them.
            if filter_frames is None or classification.is_on_frame(filter_frames):
                ret.append(classification)

        if include_spaces:
            filtered_frames_list = frames_class_to_frames_list(filter_frames) if filter_frames is not None else []
            # Needed to remove filter out duplicate classification instances across spaces
            classification_hashes: set[str] = set()
            for space in self._space_map.values():
                for classification in space.get_classification_instances():
                    if classification.classification_hash in classification_hashes:
                        continue

                    if not (
                        filter_ontology_classification is None
                        or classification.ontology_item.feature_node_hash
                        == filter_ontology_classification.feature_node_hash
                    ):
                        continue

                    # filter by frame
                    if filter_frames is None:
                        append = True
                    else:
                        append = False

                    for frame in filtered_frames_list:
                        if isinstance(space, VideoSpace):
                            # TODO: In VideoSpace, track classificationHash to ranges to improve performance here.
                            classifications_on_frames = space._frames_to_classification_hash_to_annotation_data.get(
                                frame, {}
                            )
                            if classification.classification_hash in classifications_on_frames:
                                append = True
                                break
                        elif isinstance(space, ImageSpace):
                            if frame != 0:
                                continue

                            if classification.classification_hash in space._classifications_map:
                                append = True
                                break
                        elif isinstance(space, AudioSpace) or isinstance(space, TimeSeriesSpace):
                            # For backwards compatibility, range classifications are treated as being on frame 0
                            if frame != 0:
                                continue

                            if classification.classification_hash in space._classifications_map:
                                append = True
                                break
                        elif isinstance(space, TextSpace):
                            # For backwards compatibility, all text classifications are treated as being on frame 0
                            if frame != 0:
                                continue

                            if classification.classification_hash in space._classifications_map:
                                append = True
                                break

                    if append:
                        classification_hashes.add(classification.classification_hash)
                        ret.append(classification)

        return ret

    def remove_object(self, object_instance: ObjectInstance):
        """Removes an object instance from the label row.

        Does nothing if the object instance is not on the label row.

        Args:
            object_instance: The object instance to remove.

        Raises:
            LabelRowError: If labels have not been initialized, or if the object instance is on a space. Use the space's
                own methods to remove it.
        """
        self._check_labelling_is_initalised()

        if object_instance._is_assigned_to_space():
            raise LabelRowError(
                "Object instance already exists on a space. It cannot be removed directly from the label row. Please use Space.remove_object instead."
            )

        self._objects_map.pop(object_instance.object_hash, None)

        if not object_instance.is_range_only():
            self._remove_from_frame_to_hashes_map(object_instance._stored_frames(), object_instance.object_hash)
        object_instance._parent = None

    def to_encord_dict(self, renumber_objects: bool = False) -> Dict[str, Any]:
        """Returns the labels in this label row as a dictionary in the Encord label format.

        Use this to export labels, for example to write them to a JSON file. To upload labels to Encord, use
        :meth:`encord.objects.ontology_labels_impl.LabelRowV2.save` instead.

        Classifications are written only to `classification_answers`, with their ranges and metadata.

        Args:
            renumber_objects: If `True`, leave out the `objectNumber` of every object so that Encord recomputes the
                numbers when the labels are uploaded. Defaults to `False`.

        Returns:
            Dict[str, Any]: The label row in the Encord label format.

        Raises:
            LabelRowError: If labels have not been initialized.
        """
        self._check_labelling_is_initalised()
        self._check_event_labels_consistent()

        ret: Dict[str, Any] = {}
        read_only_data = self._label_row_read_only_data

        ret["label_hash"] = read_only_data.label_hash
        ret["branch_name"] = read_only_data.branch_name
        ret["created_at"] = format_datetime_to_long_string_optional(read_only_data.created_at)
        ret["last_edited_at"] = format_datetime_to_long_string_optional(read_only_data.last_edited_at)
        ret["data_hash"] = read_only_data.data_hash
        ret["dataset_hash"] = read_only_data.dataset_hash
        ret["dataset_title"] = read_only_data.dataset_title
        ret["data_title"] = read_only_data.data_title
        ret["data_type"] = read_only_data.data_type.value
        ret["annotation_task_status"] = read_only_data.annotation_task_status
        ret["is_shadow_data"] = read_only_data.is_shadow_data
        ret["object_answers"] = self._to_object_answers()
        ret["classification_answers"] = self._to_classification_answers()
        ret["object_actions"] = self._to_object_actions()
        ret["label_status"] = read_only_data.label_status.value
        ret["data_units"] = self._to_encord_data_units()
        ret["spaces"] = self._to_encord_spaces()
        if read_only_data.data_type == DataType.SCENE:
            if self._scene_metadata:
                # Round-trip the enriched scene metadata
                ret["scene"] = dict(self._scene_metadata)
            self._move_scene_image_space_labels_to_data_units(ret)
            if self._mcap_trust_mode:
                self._mcap_spaces.prepare_export(ret)

        if renumber_objects:
            _strip_object_numbers(ret)

        return ret

    @staticmethod
    def _scene_image_label_key(space_info: SpaceInfo) -> str:
        scene_info = cast(Any, space_info)["scene_info"]
        start_frame = scene_info.get("start_frame", scene_info["event_index"])
        return f"{scene_info['stream_id']}#{start_frame}"

    def _move_scene_image_space_labels_to_data_units(self, label_row_dict: dict[str, Any]) -> None:
        data_unit = label_row_dict["data_units"].get(self.data_hash)
        if data_unit is None:
            return

        data_unit_labels = data_unit.setdefault("labels", {})
        for space_info in label_row_dict["spaces"].values():
            if space_info["space_type"] != SpaceType.SCENE_IMAGE:
                continue
            labels = space_info.get("labels") or {"objects": [], "classifications": []}
            if labels.get("objects") or labels.get("classifications"):
                data_unit_labels[self._scene_image_label_key(space_info)] = labels
            space_info["labels"] = {"objects": [], "classifications": []}

    def workflow_reopen(self, bundle: Optional[Bundle] = None) -> None:
        """Returns the task for this label row to the first annotation stage of the workflow.

        No labels are lost. Only works for workflow projects. If the label row has no `label_hash` yet, this method does
        nothing.

        This method acts on the `main` branch and doesn't update this object. To see the new workflow stage, list the
        label row again with `project.list_label_rows_v2()`.

        For more details, see the
        :ref:`workflow documentation <https://docs.encord.com/sdk-documentation/projects-sdk/sdk-workflows-stages>`.

        Args:
            bundle: If not provided, the task is moved immediately. If provided, the operation is deferred and performed
                together with the other operations in the bundle.

        Raises:
            LabelRowError: If the label row is detached.
            WrongProjectTypeError: If the project doesn't use workflows or uses Workflow V3.
            InvalidArgumentsError: If the first annotation stage of the workflow is a consensus stage.
        """
        self._check_not_detached("workflow_reopen")
        self._check_not_workflow_v3("workflow_reopen")
        if self.label_hash is None:
            # Label has not yet moved from the initial state, nothing to do
            return

        bundled_operation(
            bundle,
            self._project_client.workflow_reopen,
            payload=BundledWorkflowReopenPayload(label_hashes=[self.label_hash]),
        )

    def workflow_complete(self, bundle: Optional[Bundle] = None) -> None:
        """Moves the task for this label row to the Complete stage of the workflow.

        The task skips any remaining annotation and review stages. Only works for workflow projects.

        Labels must have been initialized at least once, so that `label_hash` is set. You don't need to initialize them
        each time you call this method.

        This method acts on the `main` branch and doesn't update this object. To see the new workflow stage, list the
        label row again with `project.list_label_rows_v2()`.

        For more details, see the
        :ref:`workflow documentation <https://docs.encord.com/sdk-documentation/projects-sdk/sdk-workflows-stages>`.

        Args:
            bundle: If not provided, the task is moved immediately. If provided, the operation is deferred and performed
                together with the other operations in the bundle.

        Raises:
            LabelRowError: If `label_hash` is `None`, or if the label row is detached.
            WrongProjectTypeError: If the project doesn't use workflows or uses Workflow V3.
        """
        self._check_not_detached("workflow_complete")
        self._check_not_workflow_v3("workflow_complete")
        if self.label_hash is None:
            raise LabelRowError(
                "For this operation you need to initialize labelling first. Call the .initialise_labels() "
                "to do so first."
            )

        bundled_operation(
            bundle,
            self._project_client.workflow_complete,
            payload=BundledWorkflowCompletePayload(label_hashes=[self.label_hash]),
        )

    def set_priority(self, priority: float, bundle: Optional[Bundle] = None) -> None:
        """Sets the priority of the task for this label row in a workflow project.

        You need the Admin or Team Manager role on the project.

        Args:
            priority: A value from 0.0 to 1.0, where 1.0 is the highest priority. Encord rejects values outside this
                range.
            bundle: If not provided, the priority is set immediately. If provided, the operation is deferred and
                performed together with the other operations in the bundle.

        Raises:
            LabelRowError: If the label row is detached.
            WrongProjectTypeError: If the project doesn't use workflows or uses Workflow V3.
        """
        self._check_not_detached("set_priority")
        self._check_not_workflow_v3("set_priority")
        if not self.__is_tms2_project:
            raise WrongProjectTypeError("Setting priority only possible for workflow-based projects")

        bundled_operation(
            bundle,
            self._project_client.workflow_set_priority,
            payload=BundledSetPriorityPayload(priorities=[(self.data_hash, priority)]),
        )

    def get_validation_errors(self) -> Optional[List[str]]:
        """Returns the validation errors for the label row.

        Returns:
            Optional[List[str]]: The error messages if the labels are invalid, or `None` if the labels are valid or the
                label row has no `label_hash` yet.

        Raises:
            LabelRowError: If the label row is detached.
        """
        self._check_not_detached("get_validation_errors")
        if not self.label_hash or self.is_valid:
            return None

        return self._project_client.get_label_validation_errors(self.label_hash)

    def attach_to_project(self, project: "Project", data_hash: str) -> None:
        """Attach a detached label row to a data unit in a project.

        Fetches the identity of the data unit's label row (such as `label_hash`, `data_hash`, and `dataset_hash`) from
        the project and applies it to this label row, keeping its labels. If the label row doesn't exist on Encord yet,
        it is created. After this call, you can upload the labels with
        :meth:`encord.objects.ontology_labels_impl.LabelRowV2.save`.

        The ontology used to create the detached label row must match the project's ontology (the same feature hashes),
        or Encord rejects the save. Labels on frames beyond the data unit's frame count may also be rejected.

        Args:
            project: The project to attach to.
            data_hash: The data hash of the data unit in the project.

        Raises:
            LabelRowError: If the project has no label row for `data_hash`.
        """
        matching_rows = project.list_label_rows_v2(
            data_hashes=[data_hash],
            include_images_data=True,
        )
        if not matching_rows:
            raise LabelRowError(f"No label row found in project for data_hash={data_hash}")
        real_row = matching_rows[0]

        if real_row.label_hash is None:
            real_row.initialise_labels()

        self._apply_identity(**real_row._extract_identity())
        self._project_client = project._client  # type: ignore[assignment]
        self._project_has_workflow_v3 = real_row._project_has_workflow_v3
        self._is_detached = False

    class FrameViewMetadata:
        """Class to inspect metadata for a frame view."""

        def __init__(self, images_data: LabelRowV2.LabelRowReadOnlyDataImagesDataEntry):
            self._image_data = images_data

        @property
        def title(self) -> str:
            """Returns the title of the image or data unit.

            Returns:
                str: The title.
            """
            return self._image_data.title

        @property
        def file_type(self) -> str:
            """Returns the MIME type of the image, for example `image/jpeg`.

            Returns:
                str: The MIME type, or an empty string if it is not known.
            """
            return self._image_data.file_type

        @property
        def width(self) -> int:
            """Returns the width of the image in pixels.

            Returns:
                int: The width, or 0 if it is not known.
            """
            return self._image_data.width

        @property
        def height(self) -> int:
            """Returns the height of the image in pixels.

            Returns:
                int: The height, or 0 if it is not known.
            """
            return self._image_data.height

        @property
        def image_hash(self) -> str:
            """Returns the image hash. For images and videos, this is the data hash.

            Returns:
                str: The image hash.
            """
            return self._image_data.image_hash

        @property
        def frame_number(self) -> int:
            """Returns the position of the image in the image group. This is 0 for images and videos.

            Returns:
                int: The frame number.
            """
            return self._image_data.index

    class FrameView:
        """This class can be used to inspect object or classification instances on a given frame,
        or metadata such as image file size for a given frame.
        """

        def __init__(
            self, label_row: LabelRowV2, label_row_read_only_data: LabelRowV2.LabelRowReadOnlyData, frame: int
        ):
            self._label_row = label_row
            self._label_row_read_only_data = label_row_read_only_data
            self._frame = frame

        @property
        def image_hash(self) -> str:
            """Get the image hash for the current frame.

            Returns:
                str: The image hash.

            Raises:
                LabelRowError: If the data type is not IMAGE or IMG_GROUP.
            """
            if self._label_row.data_type not in [DataType.IMAGE, DataType.IMG_GROUP]:
                raise LabelRowError("Image hash can only be retrieved for DataType.IMAGE or DataType.IMG_GROUP")
            return self._frame_level_data().image_hash

        @property
        def image_title(self) -> str:
            """Get the image title for the current frame.

            Returns:
                str: The image title.

            Raises:
                LabelRowError: If the data type is not IMAGE or IMG_GROUP.
            """
            if self._label_row.data_type not in [DataType.IMAGE, DataType.IMG_GROUP]:
                raise LabelRowError("Image title can only be retrieved for DataType.IMAGE or DataType.IMG_GROUP")
            return self._frame_level_data().image_title

        @property
        def file_type(self) -> str:
            """Get the file type for the current frame.

            Returns:
                str: The file type.

            Raises:
                LabelRowError: If the data type is not IMAGE or IMG_GROUP.
            """
            if self._label_row.data_type not in [DataType.IMAGE, DataType.IMG_GROUP]:
                raise LabelRowError("File type can only be retrieved for DataType.IMAGE or DataType.IMG_GROUP")
            return self._frame_level_data().file_type

        @property
        def frame(self) -> int:
            """Get the frame number.

            Returns:
                int: The frame number.
            """
            return self._frame

        @property
        def width(self) -> int:
            """Returns the width of the frame in pixels.

            Returns:
                int: The width.

            Raises:
                LabelRowError: If the width is not set for this data type.
            """
            if self._label_row.data_type == DataType.IMG_GROUP:
                return self._frame_level_data().width
            elif self._label_row.data_type == DataType.DICOM:
                frame_metadata = self._label_row._frame_metadata[self._frame]
                if frame_metadata is not None:
                    return frame_metadata.width
                elif self._label_row_read_only_data.width is not None:
                    return self._label_row_read_only_data.width
                else:
                    raise LabelRowError(f"Width is expected but not set for the data type {self._label_row.data_type}")
            elif self._label_row_read_only_data.width is not None:
                return self._label_row_read_only_data.width
            else:
                raise LabelRowError(f"Width is expected but not set for the data type {self._label_row.data_type}")

        @property
        def height(self) -> int:
            """Returns the height of the frame in pixels.

            Returns:
                int: The height.

            Raises:
                LabelRowError: If the height is not set for this data type.
            """
            if self._label_row.data_type == DataType.IMG_GROUP:
                return self._frame_level_data().height
            elif self._label_row.data_type == DataType.DICOM:
                frame_metadata = self._label_row._frame_metadata[self._frame]
                if frame_metadata is not None:
                    return frame_metadata.height
                elif self._label_row_read_only_data.height is not None:
                    return self._label_row_read_only_data.height
                else:
                    raise LabelRowError(f"Height is expected but not set for the data type {self._label_row.data_type}")
            elif self._label_row_read_only_data.height is not None:
                return self._label_row_read_only_data.height
            else:
                raise LabelRowError(f"Height is expected but not set for the data type {self._label_row.data_type}")

        @property
        def data_link(self) -> Optional[str]:
            """Get the data link for the current frame.

            Returns:
                Optional[str]: The data link, or `None` if not available.

            Raises:
                LabelRowError: If the data type is not IMAGE or IMG_GROUP.
            """
            if self._label_row.data_type not in [DataType.IMAGE, DataType.IMG_GROUP]:
                raise LabelRowError("Data link can only be retrieved for DataType.IMAGE or DataType.IMG_GROUP")
            return self._frame_level_data().data_link

        @property
        def metadata(self) -> Optional[DICOMSliceMetadata]:
            """Returns the DICOM metadata of the current slice.

            Returns:
                Optional[DICOMSliceMetadata]: The slice metadata, or `None` for data types other than DICOM.
            """
            return self._label_row._frame_metadata[self._frame]

        def add_object_instance(
            self,
            object_instance: ObjectInstance,
            coordinates: Coordinates,
            *,
            overwrite: bool = False,
            created_at: Optional[datetime] = None,
            created_by: Optional[str] = None,
            last_edited_at: Optional[datetime] = None,
            last_edited_by: Optional[str] = None,
            confidence: Optional[float] = None,
            manual_annotation: Optional[bool] = None,
        ) -> None:
            """Add an object instance to the current frame.

            Args:
                object_instance: The object instance to add.
                coordinates: The coordinates for the object instance.
                overwrite: Whether to overwrite existing instance data (default is False).
                created_at: Optional creation timestamp.
                created_by: Optional creator identifier.
                last_edited_at: Optional last edited timestamp.
                last_edited_by: Optional last editor identifier.
                confidence: Optional confidence score.
                manual_annotation: Optional flag indicating manual annotation.

            Raises:
                LabelRowError: If the row is event-based or the object belongs to a different label row.
            """
            if self._label_row.is_event_based:
                raise LabelRowError(
                    "`FrameView.add_object_instance` is not allowed on an event-based label row. "
                    "Attach an empty object with `LabelRowV2.add_object_instance`, then write keyframes "
                    "with `ObjectInstance.upsert_event`."
                )
            label_row = object_instance.is_assigned_to_label_row()
            if label_row and self._label_row != label_row:
                raise LabelRowError(
                    "This object instance is already assigned to a different label row. It cannot be "
                    "added to multiple label rows at once."
                )

            object_instance.set_for_frames(
                coordinates,
                self._frame,
                overwrite=overwrite,
                created_at=created_at,
                created_by=created_by,
                last_edited_at=last_edited_at,
                last_edited_by=last_edited_by,
                confidence=confidence,
                manual_annotation=manual_annotation,
            )

            if not label_row:
                self._label_row.add_object_instance(object_instance)

        def add_classification_instance(
            self,
            classification_instance: ClassificationInstance,
            *,
            overwrite: bool = False,
            created_at: Optional[datetime] = None,
            created_by: Optional[str] = None,
            confidence: float = DEFAULT_CONFIDENCE,
            manual_annotation: bool = DEFAULT_MANUAL_ANNOTATION,
            last_edited_at: Optional[datetime] = None,
            last_edited_by: Optional[str] = None,
        ) -> None:
            """Add a classification instance to the current frame.

            Args:
                classification_instance: The classification instance to add.
                overwrite: Whether to overwrite existing instance data (default is False).
                created_at: Optional creation timestamp.
                created_by: Optional creator identifier.
                confidence: Confidence score. Defaults to 1.0.
                manual_annotation: Whether the classification was created manually. Defaults to `True`.
                last_edited_at: Optional last edited timestamp.
                last_edited_by: Optional last editor identifier.

            Raises:
                LabelRowError: If the classification instance is already assigned to a different label row.
            """
            if created_at is None:
                created_at = datetime.now()

            if last_edited_at is None:
                last_edited_at = datetime.now()

            label_row = classification_instance.is_assigned_to_label_row()
            if label_row and self._label_row != label_row:
                raise LabelRowError(
                    "This classification instance is already assigned to a different label row. It cannot be "
                    "added to multiple label rows at once."
                )

            classification_instance.set_for_frames(
                self._frame,
                overwrite=overwrite,
                created_at=created_at,
                created_by=created_by,
                confidence=confidence,
                manual_annotation=manual_annotation,
                last_edited_at=last_edited_at,
                last_edited_by=last_edited_by,
            )

            if not label_row:
                self._label_row.add_classification_instance(classification_instance)

        def get_object_instances(self, filter_ontology_object: Optional[Object] = None) -> List[ObjectInstance]:
            """Get object instances for the current frame.

            Args:
                filter_ontology_object: Optionally filter by a specific ontology object.

            Returns:
                List[ObjectInstance]: All `ObjectInstance`s that match the filter.
            """
            return self._label_row.get_object_instances(
                filter_ontology_object=filter_ontology_object, filter_frames=self._frame
            )

        def get_classification_instances(
            self, filter_ontology_classification: Optional[Classification] = None
        ) -> List[ClassificationInstance]:
            """Get classification instances for the current frame.

            Args:
                filter_ontology_classification: Optionally filter by a specific ontology classification.

            Returns:
                List[ClassificationInstance]: All `ClassificationInstance`s that match the filter.
            """
            return self._label_row.get_classification_instances(
                filter_ontology_classification=filter_ontology_classification, filter_frames=self._frame
            )

        def _frame_level_data(self) -> LabelRowV2.FrameLevelImageGroupData:
            return self._label_row_read_only_data.frame_level_data[self._frame]

        def __repr__(self):
            return f"FrameView(label_row={self._label_row}, frame={self._frame})"

    @dataclass(frozen=True)
    class FrameLevelImageGroupData:
        """Data related to a specific frame in an image group.

        Attributes:
            image_hash: Hash of the image.
            image_title: Title of the image.
            file_type: MIME type of the image, for example `image/jpeg`.
            frame_number: The number of the frame in the sequence.
            width: Width of the image.
            height: Height of the image.
            data_link: Optional URL of the image.
        """

        image_hash: str
        image_title: str
        file_type: str
        frame_number: int
        width: int
        height: int
        data_link: Optional[str] = None

    @dataclass(frozen=True)
    class LabelRowReadOnlyDataImagesDataEntry:
        """Read-only data entry for image data in a label row.

        Attributes:
            index: Index of the image.
            title: Title of the image.
            file_type: MIME type of the image, for example `image/jpeg`.
            height: Height of the image.
            width: Width of the image.
            image_hash: Hash of the image.
        """

        index: int
        title: str
        file_type: str
        height: int
        width: int
        image_hash: str

    @dataclass(frozen=True)
    class LabelRowReadOnlyData:
        """Read-only data for a label row.

        Attributes:
            label_hash: Optional hash for the label. `None` if not initialized for labeling.
            created_at: Optional creation timestamp. `None` if not initialized for labeling.
            last_edited_at: Optional last edited timestamp. `None` if not initialized for labeling.
            data_hash: Hash of the data.
            group_hash: Optional hash of the data group that the data belongs to.
            data_type: Type of the data (e.g., IMAGE, VIDEO).
            label_status: Status of the label.
            annotation_task_status: Optional status of the annotation task.
            workflow_graph_node: Optional workflow graph node related to the data.
            is_shadow_data: Boolean indicating if the data is a per-user shadow copy for Benchmark QA or training.
            number_of_frames: Number of frames in the data.
            duration: Optional duration of the video or sequence.
            fps: Optional frames per second for video.
            dataset_hash: Hash of the dataset.
            dataset_title: Title of the dataset.
            data_title: Title of the data.
            backing_item_uuid: Optional UUID of the storage item that backs the data.
            audio_codec: Codec for audio data.
            audio_bit_depth: Bit depth for audio data.
            audio_sample_rate: Sample Rate for audio data.
            audio_num_channels: Number of channels for audio data.
            width: Optional width of the data.
            height: Optional height of the data.
            data_link: Optional URL of the underlying file.
            task_uuid: Optional task uuid of the data.
            priority: Optional priority of the data.
            file_type: Optional MIME type of the file.
            client_metadata: Optional metadata provided by the client.
            images_data: Optional list of image data entries.
            branch_name: Name of the branch associated with the data.
            frame_level_data: Mapping from frame number to frame level data.
            image_hash_to_frame: Mapping from image hash to frame number.
            frame_to_image_hash: Mapping from frame number to image hash.
            is_valid: Boolean indicating if the data is valid.
            assigned_user_email: Optional email of the user assigned to the data.
            last_actioned_by_user_email: Optional email of the user who last actioned the data.
        """

        label_hash: Optional[str]
        created_at: Optional[datetime]
        last_edited_at: Optional[datetime]
        data_hash: str
        group_hash: Optional[str]
        data_type: DataType
        backing_item_uuid: Optional[UUID]
        label_status: LabelStatus
        annotation_task_status: Optional[AnnotationTaskStatus]
        workflow_graph_node: Optional[WorkflowGraphNode]
        is_shadow_data: bool
        number_of_frames: int
        duration: Optional[float]
        fps: Optional[float]
        dataset_hash: str
        dataset_title: str
        data_title: str
        audio_codec: Optional[str]
        audio_bit_depth: Optional[int]
        audio_num_channels: Optional[int]
        audio_sample_rate: Optional[int]
        width: Optional[int]
        height: Optional[int]
        data_link: Optional[str]
        task_uuid: Optional[UUID]
        priority: Optional[float]
        file_type: Optional[str]
        client_metadata: Optional[Dict[str, Any]]
        images_data: Optional[List[LabelRowV2.LabelRowReadOnlyDataImagesDataEntry]]
        branch_name: str
        frame_level_data: Dict[int, LabelRowV2.FrameLevelImageGroupData] = field(default_factory=dict)
        image_hash_to_frame: Dict[str, int] = field(default_factory=dict)
        frame_to_image_hash: Dict[int, str] = field(default_factory=dict)
        is_valid: bool = field(default=True)
        assigned_user_email: Optional[str] = None
        last_actioned_by_user_email: Optional[str] = None

    def _to_object_answers(self) -> Dict[str, Any]:
        ret: Dict[str, ObjectAnswer] = {}
        for obj in self._objects_map.values():
            all_static_answers = self._get_all_static_answers(obj)
            object_answer_dict: ObjectAnswerForGeometric = {
                "classifications": list(reversed(all_static_answers)),
                "objectHash": obj.object_hash,
            }
            if obj.object_number is not None:
                object_answer_dict["objectNumber"] = obj.object_number

            # At some point, we also want to add these to the other modalities
            if not is_geometric(self.data_type):
                shape = cast(Literal[Shape.TEXT, Shape.AUDIO, Shape.TIME_RANGE], obj.ontology_item.shape.value)
                # For non-frame entities, all annotations exist only on one frame
                annotation = obj.get_annotation(0)
                non_geometric_object_answer_dict = cast(ObjectAnswerForNonGeometric, object_answer_dict)
                non_geometric_object_answer_dict["createdBy"] = annotation.created_by
                non_geometric_object_answer_dict["createdAt"] = format_datetime_to_long_string(annotation.created_at)
                non_geometric_object_answer_dict["lastEditedBy"] = annotation.last_edited_by
                non_geometric_object_answer_dict["lastEditedAt"] = format_datetime_to_long_string(
                    annotation.last_edited_at
                )
                non_geometric_object_answer_dict["manualAnnotation"] = annotation.manual_annotation
                non_geometric_object_answer_dict["featureHash"] = obj.feature_hash
                non_geometric_object_answer_dict["name"] = obj.ontology_item.name
                non_geometric_object_answer_dict["color"] = obj.ontology_item.color
                non_geometric_object_answer_dict["shape"] = shape
                non_geometric_object_answer_dict["value"] = _lower_snake_case(obj.ontology_item.name)

                if self.file_type == "text/html":
                    html_object_answer_dict = cast(ObjectAnswerForHtml, non_geometric_object_answer_dict)
                    if obj.range_html is None:
                        raise LabelRowError("Html annotations should have range_html set within the TextCoordinates")
                    html_object_answer_dict["range_html"] = [x.to_dict() for x in obj.range_html]
                    html_object_answer_dict["range"] = []
                else:
                    if obj.range_list is None:
                        raise LabelRowError("Non-geometric annotations should have range set within the Coordinates")
                    non_geometric_object_answer_dict["range"] = [[range.start, range.end] for range in obj.range_list]

            ret[obj.object_hash] = object_answer_dict

        for space in self._space_map.values():
            space_object_answers = space._to_object_answers(existing_object_answers=ret)
            ret.update(space_object_answers)

        return ret

    def _to_object_actions(self) -> Dict[str, ObjectAction]:
        ret: Dict[str, Any] = {}
        for obj in self._objects_map.values():
            all_static_answers = self._dynamic_answers_to_encord_dict(obj)
            if len(all_static_answers) == 0:
                continue
            ret[obj.object_hash] = {
                "actions": list(reversed(all_static_answers)),
                "objectHash": obj.object_hash,
            }

        for space in self._space_map.values():
            for obj in space._objects_map.values():
                # Currently, dynamic attributes only available for VideoSpace
                if isinstance(space, VideoSpace):
                    all_static_answers = self._dynamic_answers_to_encord_dict(obj)
                    if len(all_static_answers) == 0:
                        continue

                    if obj.object_hash in ret:
                        # The same object might still exist across object hashes
                        continue
                    else:
                        ret[obj.object_hash] = {
                            "actions": list(all_static_answers),
                            "objectHash": obj.object_hash,
                        }
        return ret

    def _to_classification_answers(self) -> Dict[str, ClassificationAnswer]:
        answers: Dict[str, ClassificationAnswer] = {}
        for classification in self._classifications_map.values():
            all_static_answers = classification.get_all_static_answers()
            classifications = [answer.to_encord_dict() for answer in all_static_answers if answer.is_answered()]
            answered_classifications = cast(List[AttributeDict], classifications)
            answers[classification.classification_hash] = {
                "classifications": list(reversed(answered_classifications)),
                "classificationHash": classification.classification_hash,
                "featureHash": classification.feature_hash,
                "spaces": {},
                "range": ranges_to_list(classification.range_list),
                "createdBy": classification.created_by,
                "createdAt": format_datetime_to_long_string_optional(classification.created_at),
                "lastEditedBy": classification.last_edited_by,
                "lastEditedAt": format_datetime_to_long_string_optional(classification.last_edited_at),
                "confidence": classification.confidence,
                "manualAnnotation": classification.manual_annotation,
            }

        for space in self._space_map.values():
            for classification_hash, space_answer in space._to_classification_answers(answers).items():
                existing_answer = answers.get(classification_hash)
                if existing_answer is None:
                    answers[classification_hash] = space_answer
                    continue

                # A classification can be placed on several spaces, and on the root layer as well as on a
                # space. Each placement is reported by whoever holds it, so they are merged rather than
                # overwritten: the `spaces` entries are unioned and a placement on the root layer is kept.
                merged_answer: ClassificationAnswer = {
                    **existing_answer,
                    **space_answer,
                    "spaces": {**existing_answer.get("spaces", {}), **space_answer.get("spaces", {})},
                }
                if not space_answer.get("range"):
                    merged_answer["range"] = existing_answer.get("range") or []

                answers[classification_hash] = merged_answer

        return answers

    @staticmethod
    def _get_all_static_answers(object_instance: ObjectInstance) -> List[AttributeDict]:
        ret = []
        for answer in object_instance._get_all_static_answers():
            d_opt = answer.to_encord_dict()
            if d_opt is not None:
                ret.append(d_opt)
        return ret

    @staticmethod
    def _dynamic_answers_to_encord_dict(object_instance: ObjectInstance) -> List[DynamicAttributeObject]:
        ret: List[DynamicAttributeObject] = []
        for answer, ranges in object_instance._get_all_dynamic_answers():
            d_opt = answer.to_encord_dict(ranges)
            if d_opt is not None:
                ret.append(cast(DynamicAttributeObject, d_opt))

        return ret

    def _to_encord_spaces(self) -> Dict[str, SpaceInfo]:
        ret = {}
        for space_id, space in self._space_map.items():
            ret[space_id] = space._to_space_dict()

        return ret

    def _to_encord_data_units(self) -> Dict[str, Any]:
        frame_level_data = self._label_row_read_only_data.frame_level_data
        return {value.image_hash: self._to_encord_data_unit(value) for value in frame_level_data.values()}

    def _to_encord_data_unit(self, frame_level_data: FrameLevelImageGroupData) -> Dict[str, Any]:
        ret: Dict[str, Any] = {}

        data_type = self._label_row_read_only_data.data_type

        if data_type == DataType.IMG_GROUP:
            data_sequence: Union[str, int] = str(frame_level_data.frame_number)

        elif (
            data_type == DataType.VIDEO
            or data_type == DataType.DICOM
            or data_type == DataType.IMAGE
            or data_type == DataType.NIFTI
            or data_type == DataType.PDF
            or data_type == DataType.SCENE
        ):
            data_sequence = frame_level_data.frame_number

        elif data_type == DataType.AUDIO or data_type == DataType.TIME_SERIES or data_type == DataType.PLAIN_TEXT:
            data_sequence = 0

        elif data_type == DataType.DICOM_STUDY:
            pass
        elif data_type == DataType.GROUP:
            data_sequence = 0

        elif data_type == DataType.MISSING_DATA_TYPE:
            raise NotImplementedError(f"The data type {data_type} is not implemented yet.")

        else:
            exhaustive_guard(data_type, message=f"Missing implementation for data type {data_type}")

        ret["data_hash"] = frame_level_data.image_hash
        ret["data_title"] = frame_level_data.image_title

        if data_type != DataType.DICOM and data_type != DataType.GROUP:
            ret["data_link"] = frame_level_data.data_link

        ret["data_type"] = frame_level_data.file_type
        ret["data_sequence"] = data_sequence

        if self.data_type == DataType.AUDIO:
            ret["audio_codec"] = self._label_row_read_only_data.audio_codec
            ret["audio_sample_rate"] = self._label_row_read_only_data.audio_sample_rate
            ret["audio_bit_depth"] = self._label_row_read_only_data.audio_bit_depth
            ret["audio_num_channels"] = self._label_row_read_only_data.audio_num_channels
        elif self.data_type == DataType.TIME_SERIES or self.data_type == DataType.PLAIN_TEXT:
            pass
        elif self.data_type == DataType.GROUP:
            pass
            # ret["width"] = 0
            # ret["height"] = 0
            # ret["data_link"] = ""
        elif self.data_type == DataType.SCENE:
            ret["width"] = 0
            ret["height"] = 0
            ret["data_link"] = ""
            ret["data_fps"] = 0
        elif self.data_type == DataType.PDF:
            ret["height"] = 0
            ret["width"] = 0
            ret["data_fps"] = 0
        elif (
            self.data_type == DataType.IMAGE
            or self.data_type == DataType.NIFTI
            or self.data_type == DataType.VIDEO
            or self.data_type == DataType.IMG_GROUP
            or self.data_type == DataType.DICOM
            or self.data_type == DataType.DICOM_STUDY
        ):
            ret["width"] = frame_level_data.width
            ret["height"] = frame_level_data.height
        elif self.data_type == DataType.MISSING_DATA_TYPE:
            raise LabelRowError("Label row is missing data type.")
        else:
            exhaustive_guard(self.data_type, message=f"Missing implementation for data type {data_type}")

        ret["labels"] = self._to_encord_labels(frame_level_data)

        if (
            self._label_row_read_only_data.duration is not None
            and self.data_type != DataType.PLAIN_TEXT
            and self.data_type != DataType.GROUP
        ):
            ret["data_duration"] = self._label_row_read_only_data.duration

        if (
            self._label_row_read_only_data.fps is not None
            and self.data_type != DataType.AUDIO
            and self.data_type != DataType.PLAIN_TEXT
            and self.data_type != DataType.GROUP
        ):
            ret["data_fps"] = self._label_row_read_only_data.fps

        return ret

    def _to_encord_labels(self, frame_level_data: FrameLevelImageGroupData) -> Dict[str, Any]:
        ret: Dict[str, Any] = {}
        data_type = self._label_row_read_only_data.data_type

        if data_type == DataType.IMAGE or data_type == DataType.IMG_GROUP or data_type == DataType.GROUP:
            # single frame
            frame = frame_level_data.frame_number
            ret.update(self._to_encord_label(frame))

        elif (
            # multi-frame
            data_type == DataType.VIDEO
            or data_type == DataType.DICOM
            or data_type == DataType.NIFTI
            or data_type == DataType.PDF
            or data_type == DataType.SCENE
        ):
            # Classifications carry their own ranges; only objects need frame label entries. Drive this off the
            # stored frames rather than the annotation frames: on an event-based row a `delete` marker is not an
            # annotation, so serialising only the annotations would drop every object's terminator.
            object_frames = {
                frame for object_instance in self._objects_map.values() for frame in object_instance._stored_frames()
            }
            for frame in sorted(object_frames):
                ret[str(frame)] = self._to_encord_label(frame)

        elif data_type == DataType.AUDIO or data_type == DataType.TIME_SERIES or data_type == DataType.PLAIN_TEXT:
            return {}

        elif data_type == DataType.DICOM_STUDY:
            pass

        elif data_type == DataType.MISSING_DATA_TYPE:
            raise NotImplementedError(f"The data type {data_type} is not implemented yet.")

        else:
            exhaustive_guard(data_type, message=f"Missing implementation for data type {data_type}")

        return ret

    def _to_encord_label(self, frame: int) -> Dict[str, Any]:
        ret: Dict[str, Any] = {}

        ret["objects"] = self._to_encord_objects_list(frame)
        ret["classifications"] = []

        return ret

    def _to_encord_objects_list(self, frame: int) -> List:
        # Get objects for frame
        ret: List[dict] = []

        # Serialisation walks the entries stored on this frame, not the objects present over it. On an
        # event-based row those differ: a `delete` marker is stored exactly where the object is absent, so
        # asking `get_object_instances(filter_frames=frame)` — which answers presence — would drop it.
        # Spaces are excluded here, because we export them in their own spaces dict.
        stored_here = self._frame_to_hashes.get(frame, set())
        objects = [
            object_
            for object_ in self._objects_map.values()
            if object_.object_hash in stored_here and not object_._is_assigned_to_space()
        ]
        for object_ in objects:
            encord_object = self._to_encord_object(object_, frame)
            ret.append(encord_object)
        return ret

    def _to_encord_object(
        self,
        object_: ObjectInstance,
        frame: int,
    ) -> Dict[str, Any]:
        ret: Dict[str, Any] = {}

        if object_._is_event_based():
            # Read the stored entry directly: a delete marker is absent to `get_annotation` but must be saved.
            object_instance_annotation = object_.Annotation(object_, frame)
        else:
            object_instance_annotation = object_.get_annotation(frame)

        coordinates = object_instance_annotation.coordinates
        ontology_hash = object_.ontology_item.feature_node_hash
        ontology_object = self._ontology.structure.get_child_by_hash(ontology_hash, type_=Object)

        ret["name"] = ontology_object.name
        ret["color"] = ontology_object.color
        ret["shape"] = ontology_object.shape.value
        ret["value"] = _lower_snake_case(ontology_object.name)
        ret["createdAt"] = format_datetime_to_long_string_optional(object_instance_annotation.created_at)
        ret["createdBy"] = object_instance_annotation.created_by
        ret["confidence"] = object_instance_annotation.confidence
        ret["objectHash"] = object_.object_hash
        ret["featureHash"] = ontology_object.feature_node_hash
        ret["manualAnnotation"] = object_instance_annotation.manual_annotation

        if object_instance_annotation.last_edited_at is not None:
            ret["lastEditedAt"] = format_datetime_to_long_string_optional(object_instance_annotation.last_edited_at)
        if object_instance_annotation.last_edited_by is not None:
            ret["lastEditedBy"] = object_instance_annotation.last_edited_by
        if object_instance_annotation.is_deleted is not None:
            ret["isDeleted"] = object_instance_annotation.is_deleted
        # An `event` tag and an event-based row imply each other, so the tag is written exactly when the row is
        # one: every entry on a continuous row carries it, and no entry on a frame-based row does. A stored
        # entry that arrived untagged reads as an `upsert` and is normalised to one here, so a row loaded from
        # a mix of tagged and untagged entries saves back fully tagged. `_check_event_labels_consistent` has
        # already refused the contradictory case — a tag on a frame-based row — before reaching this.
        if object_._is_event_based():
            ret["event"] = object_._event_kind_at(frame)
        # Round-tripped verbatim where the entry carries it, never emitted otherwise.
        interpolate = object_._frames_to_instance_data[frame].annotation_metadata._interpolate
        if interpolate is not None:
            ret["interpolate"] = interpolate

        self._add_coordinates_to_encord_object(coordinates, frame, ret)

        return ret

    def _add_coordinates_to_encord_object(
        self, coordinates: Coordinates, frame: int, encord_object: Dict[str, Any]
    ) -> None:
        if isinstance(coordinates, BoundingBoxCoordinates):
            encord_object["boundingBox"] = coordinates.to_dict()
        elif isinstance(coordinates, RotatableBoundingBoxCoordinates):
            encord_object["rotatableBoundingBox"] = coordinates.to_dict()
        elif isinstance(coordinates, PolygonCoordinates):
            encord_object["polygon"] = coordinates.to_dict()
            encord_object["polygons"] = coordinates.to_dict(PolygonCoordsToDict.multiple_polygons)
        elif isinstance(coordinates, PolylineCoordinates):
            encord_object["polyline"] = coordinates.to_dict()
        elif isinstance(coordinates, (PointCoordinate, PointCoordinate3D)):
            encord_object["point"] = coordinates.to_dict()
        elif isinstance(coordinates, BitmaskCoordinates):
            frame_view = self.get_frame_view(frame)
            if not (
                frame_view.height == coordinates._encoded_bitmask.height
                and frame_view.width == coordinates._encoded_bitmask.width
            ):
                raise ValueError("Bitmask dimensions don't match the media dimensions")
            encord_object["bitmask"] = coordinates.to_dict()
        elif isinstance(coordinates, SkeletonCoordinates):
            encord_object["skeleton"] = coordinates.to_dict()
        elif isinstance(coordinates, CuboidCoordinates):
            encord_object["cuboid"] = coordinates.to_dict()
        elif isinstance(coordinates, (Cuboid2DPerspectiveCoordinates, Cuboid2DIsometricCoordinates)):
            encord_object["cuboid_2d"] = coordinates.to_dict()
        elif isinstance(coordinates, EllipseCoordinates):
            encord_object["ellipse"] = coordinates.to_dict()
        elif isinstance(coordinates, CircleCoordinates):
            encord_object["circle"] = coordinates.to_dict()
        else:
            raise NotImplementedError(f"adding coordinatees for this type not yet implemented {type(coordinates)}")

    def _is_classification_present_on_frames(
        self, classification: Classification, frames: Frames
    ) -> Tuple[bool, Ranges]:
        if classification.is_global and classification in self._classifications_to_ranges:
            return True, []
        else:
            range_manager = self._classifications_to_ranges.get(classification, RangeManager())
            intersection = range_manager.intersection(frames)
            return len(intersection) > 0, intersection

    def _add_frames_to_classification(self, classification_instance: ClassificationInstance, frames: Frames) -> None:
        classification = classification_instance.ontology_item

        range_manager = RangeManager(frame_class=frames)
        frames_set = range_manager.get_ranges_as_frames()

        self._classifications_to_ranges[classification].add_ranges(range_manager.get_ranges())

        if not classification_instance.is_range_only():
            self._classifications_to_frames[classification].update(frames_set)
            for frame in frames_set:
                self.add_to_single_frame_to_hashes_map(classification_instance, frame)

    def _remove_frames_from_classification(
        self, classification_instance: ClassificationInstance, frames: Frames
    ) -> None:
        classification = classification_instance.ontology_item

        range_manager = RangeManager(frame_class=frames)

        self._classifications_to_ranges[classification].remove_ranges(range_manager.get_ranges())

        if not classification_instance.is_range_only():
            present_frames = self._classifications_to_frames.get(classification, set())

            frames_set = range_manager.get_ranges_as_frames()
            for frame in frames_set:
                present_frames.remove(frame)
                self._discard_from_frame_to_hashes_map(frame, classification_instance.classification_hash)

    def _add_to_frame_to_hashes_map(
        self, label_item: Union[ObjectInstance, ClassificationInstance], frames: Iterable[int]
    ) -> None:
        for frame in frames:
            self.add_to_single_frame_to_hashes_map(label_item, frame)

    @deprecated("Only used in the ObjectInstance removal")
    def _remove_from_frame_to_hashes_map(self, frames: Iterable[int], item_hash: str):
        for frame in frames:
            self._discard_from_frame_to_hashes_map(frame, item_hash)

    def _discard_from_frame_to_hashes_map(self, frame: int, item_hash: str) -> None:
        """Drop one label from a frame, forgetting the frame once nothing is left on it.

        A frame left behind with an empty hash set is still exported, as an empty `{"objects": [], ...}` entry.
        That is noise on a dense row and a phantom keyframe on an event-based one, where a frame exists only
        because an event sits on it.
        """
        hashes = self._frame_to_hashes[frame]
        hashes.remove(item_hash)
        if not hashes:
            del self._frame_to_hashes[frame]

    def _initiate_spaces(
        self,
        spaces_info: Optional[dict[str, SpaceInfo]],
    ) -> dict[str, Space]:
        res: dict[str, Space] = dict()

        if spaces_info is None:
            return res

        for space_id, space_info in spaces_info.items():
            if space_id == ROOT_SPACE_ID:
                if space_info["space_type"] == SpaceType.IMAGE:
                    multilayer_image_space = ImageSpace(
                        space_id=ROOT_SPACE_ID,
                        label_row=self,
                        space_info=space_info,
                        width=space_info["width"],
                        height=space_info["height"],
                    )
                    res[ROOT_SPACE_ID] = multilayer_image_space
                elif space_info["space_type"] == SpaceType.TIME_SERIES:
                    time_series_space = TimeSeriesSpace(
                        space_id=ROOT_SPACE_ID,
                        label_row=self,
                        space_info=space_info,
                    )
                    res[ROOT_SPACE_ID] = time_series_space
                else:
                    # TODO: Enable reading root space info
                    pass

                continue

            # Store layout_key -> space_id mapping if child_info is present
            child_info = cast(Optional[ChildInfo], space_info.get("child_info"))
            if child_info is not None:
                self._layout_key_to_space_id[child_info["layout_key"]] = space_id

            if space_info["space_type"] == SpaceType.VIDEO:
                video_space = VideoSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                    number_of_frames=space_info["number_of_frames"],
                    width=space_info["width"],
                    height=space_info["height"],
                    is_image_sequence=False,
                )
                res[space_id] = video_space
            elif space_info["space_type"] == SpaceType.IMAGE:
                image_space = ImageSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                    width=space_info["width"],
                    height=space_info["height"],
                )
                res[space_id] = image_space
            elif space_info["space_type"] == SpaceType.IMAGE_SEQUENCE:
                # Image sequence is exactly the same as a video, so we reuse the same class
                image_sequence_space = VideoSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                    number_of_frames=space_info["number_of_frames"],
                    width=space_info["width"],
                    height=space_info["height"],
                    is_image_sequence=True,
                )
                res[space_id] = image_sequence_space
            elif space_info["space_type"] == SpaceType.AUDIO:
                audio_space = AudioSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                    duration_ms=space_info["duration_ms"],
                )
                res[space_id] = audio_space
            elif space_info["space_type"] == SpaceType.TIME_SERIES:
                time_series_space = TimeSeriesSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                )
                res[space_id] = time_series_space
            elif space_info["space_type"] == SpaceType.TEXT:
                text_space = TextSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                )
                res[space_id] = text_space
            elif space_info["space_type"] == SpaceType.HTML:
                html_space = HTMLSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                )
                res[space_id] = html_space
            elif space_info["space_type"] == SpaceType.MEDICAL_FILE:
                medical_file_space = MedicalSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                )
                res[space_id] = medical_file_space
            elif space_info["space_type"] == SpaceType.MEDICAL_STACK:
                medical_stack_space = MedicalSpace(space_id=space_id, label_row=self, space_info=space_info)
                res[space_id] = medical_stack_space
            elif space_info["space_type"] == SpaceType.PDF:
                pdf_space = PdfSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                    number_of_pages=space_info["number_of_pages"],
                )
                res[space_id] = pdf_space
            elif space_info["space_type"] == SpaceType.SCENE_IMAGE:
                if "scene_info" not in space_info:
                    raise LabelRowError("Missing 'scene_info' in Scene Image space info.")
                scene_image_space = ImageSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                    width=space_info.get("width"),
                    height=space_info.get("height"),
                )
                res[space_id] = scene_image_space
            elif space_info["space_type"] == SpaceType.POINT_CLOUD:
                if "scene_info" not in space_info:
                    raise LabelRowError("Missing 'scene_info' in Point Cloud space info.")
                point_cloud_space = PointCloudFileSpace(
                    space_id=space_id,
                    label_row=self,
                    space_info=space_info,
                )
                res[space_id] = point_cloud_space
            else:
                exhaustive_guard(space_info["space_type"], message="Missing initialisation for space.")

        return res

    def _parse_space_labels(
        self,
        spaces_info: dict[str, SpaceInfo],
        object_answers: dict,
        classification_answers: dict,
    ) -> None:
        for space_id, space_info in spaces_info.items():
            if space_info["space_type"] == SpaceType.VIDEO:
                video_space = self.get_space(id=space_id, type_="video")
                video_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.IMAGE:
                image_space = self.get_space(id=space_id, type_="image")
                image_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.IMAGE_SEQUENCE:
                image_sequence_space = self.get_space(id=space_id, type_="image_sequence")
                image_sequence_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.AUDIO:
                audio_space = self.get_space(id=space_id, type_="audio")
                audio_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.TIME_SERIES:
                time_series_space = self.get_space(id=space_id, type_="time_series")
                time_series_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.TEXT:
                text_space = self.get_space(id=space_id, type_="text")
                text_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.HTML:
                html_space = self.get_space(id=space_id, type_="html")
                html_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.MEDICAL_FILE:
                medical_file_space = self.get_space(id=space_id, type_="medical")
                medical_file_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.MEDICAL_STACK:
                medical_stack_space = self.get_space(id=space_id, type_="medical")
                medical_stack_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.PDF:
                pdf_space = self.get_space(id=space_id, type_="pdf")
                pdf_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.SCENE_IMAGE:
                scene_image_space = self.get_space(id=space_id, type_="image")
                scene_image_space._parse_space_dict(
                    space_info, object_answers=object_answers, classification_answers=classification_answers
                )
            elif space_info["space_type"] == SpaceType.POINT_CLOUD:
                point_cloud_space = self._space_map[space_id]
                if isinstance(point_cloud_space, PointCloudFileSpace):
                    point_cloud_space._parse_space_dict(
                        space_info, object_answers=object_answers, classification_answers=classification_answers
                    )
            else:
                exhaustive_guard(
                    space_info["space_type"],
                    message=f"Missing implementation for parsing space labels for space type: {space_info['space_type']}",
                )

    def _parse_label_row_metadata(self, label_row_metadata: LabelRowMetadata) -> LabelRowV2.LabelRowReadOnlyData:
        data_type = DataType.from_upper_case_string(label_row_metadata.data_type)

        return LabelRowV2.LabelRowReadOnlyData(
            label_hash=label_row_metadata.label_hash,
            branch_name=label_row_metadata.branch_name,
            data_hash=label_row_metadata.data_hash,
            group_hash=label_row_metadata.group_hash,
            data_title=label_row_metadata.data_title,
            dataset_hash=label_row_metadata.dataset_hash,
            dataset_title=label_row_metadata.dataset_title,
            data_type=data_type,
            data_link=label_row_metadata.data_link,
            label_status=label_row_metadata.label_status,
            annotation_task_status=label_row_metadata.annotation_task_status,
            workflow_graph_node=label_row_metadata.workflow_graph_node,
            is_shadow_data=label_row_metadata.is_shadow_data,
            created_at=label_row_metadata.created_at,
            last_edited_at=label_row_metadata.last_edited_at,
            duration=label_row_metadata.duration,
            fps=label_row_metadata.frames_per_second,
            number_of_frames=label_row_metadata.number_of_frames,
            audio_codec=label_row_metadata.audio_codec,
            audio_sample_rate=label_row_metadata.audio_sample_rate,
            audio_num_channels=label_row_metadata.audio_num_channels,
            audio_bit_depth=label_row_metadata.audio_bit_depth,
            width=label_row_metadata.width,
            height=label_row_metadata.height,
            task_uuid=label_row_metadata.task_uuid,
            priority=label_row_metadata.priority,
            images_data=None
            if label_row_metadata.images_data is None
            else [LabelRowV2.LabelRowReadOnlyDataImagesDataEntry(**data) for data in label_row_metadata.images_data],
            client_metadata=label_row_metadata.client_metadata,
            file_type=label_row_metadata.file_type,
            is_valid=label_row_metadata.is_valid,
            backing_item_uuid=label_row_metadata.backing_item_uuid,
            assigned_user_email=label_row_metadata.assigned_user_email,
            last_actioned_by_user_email=label_row_metadata.last_actioned_by_user_email,
        )

    def _parse_label_row_dict(self, label_row_dict: dict) -> LabelRowReadOnlyData:
        frame_level_data = self._parse_image_group_frame_level_data(label_row_dict["data_units"])
        image_hash_to_frame = {item.image_hash: item.frame_number for item in frame_level_data.values()}
        frame_to_image_hash = {item.frame_number: item.image_hash for item in frame_level_data.values()}
        data_type = DataType(label_row_dict["data_type"])

        audio_codec = None
        audio_sample_rate = None
        audio_num_channels = None
        audio_bit_depth = None

        if data_type == DataType.VIDEO or data_type == DataType.IMAGE:
            data_dict = list(label_row_dict["data_units"].values())[0]
            data_link = data_dict["data_link"]
            file_type = data_dict.get("data_type")
            # Dimensions should be always there
            # But we have some older entries that don't have them
            # So setting them to None for now until the format is not guaranteed to be enforced
            height = data_dict.get("height")
            width = data_dict.get("width")

        elif data_type == DataType.GROUP or data_type == DataType.SCENE:
            data_dict = list(label_row_dict["data_units"].values())[0]
            file_type = data_dict.get("data_type")
            data_link = None
            width = None
            height = None

        elif data_type == DataType.DICOM or data_type == DataType.NIFTI:
            dicom_dict = list(label_row_dict["data_units"].values())[0]
            data_link = None
            file_type = dicom_dict["data_type"]

            height = dicom_dict["height"]
            width = dicom_dict["width"]

        elif data_type == DataType.AUDIO:
            data_dict = list(label_row_dict["data_units"].values())[0]
            data_link = data_dict["data_link"]
            file_type = data_dict.get("data_type")
            height = None
            width = None
            audio_codec = data_dict["audio_codec"]
            audio_sample_rate = data_dict["audio_sample_rate"]
            audio_num_channels = data_dict["audio_num_channels"]
            audio_bit_depth = data_dict["audio_bit_depth"]

        elif data_type == DataType.TIME_SERIES:
            data_dict = list(label_row_dict["data_units"].values())[0]
            data_link = data_dict["data_link"]
            file_type = data_dict.get("data_type")
            height = None
            width = None

        elif data_type == DataType.PLAIN_TEXT:
            data_dict = list(label_row_dict["data_units"].values())[0]
            data_link = data_dict["data_link"]
            file_type = data_dict.get("data_type")
            height = None
            width = None

        elif data_type == DataType.IMG_GROUP:
            data_link = None
            file_type = None
            height = None
            width = None

        elif data_type == DataType.DICOM_STUDY:
            pass

        elif data_type == DataType.PLAIN_TEXT or data_type == DataType.PDF:
            data_dict = list(label_row_dict["data_units"].values())[0]
            data_link = data_dict["data_link"]
            file_type = data_dict.get("data_type")
            height = None
            width = None

        elif data_type == DataType.MISSING_DATA_TYPE:
            raise NotImplementedError(f"The data type {data_type} is not implemented yet.")

        else:
            exhaustive_guard(data_type, message=f"Data type {data_type} not handled.")

        return LabelRowV2.LabelRowReadOnlyData(
            label_hash=label_row_dict["label_hash"],
            branch_name=label_row_dict["branch_name"],
            dataset_hash=label_row_dict["dataset_hash"],
            dataset_title=label_row_dict["dataset_title"],
            data_title=label_row_dict["data_title"],
            data_hash=label_row_dict["data_hash"],
            group_hash=label_row_dict.get("group_hash", self._label_row_read_only_data.group_hash),
            data_type=data_type,
            label_status=LabelStatus(label_row_dict["label_status"]),
            annotation_task_status=label_row_dict.get("annotation_task_status"),
            workflow_graph_node=label_row_dict.get(
                "workflow_graph_node", self._label_row_read_only_data.workflow_graph_node
            ),
            is_shadow_data=self.is_shadow_data,
            created_at=parse_datetime_optional(label_row_dict["created_at"]),
            last_edited_at=parse_datetime_optional(label_row_dict["last_edited_at"]),
            frame_level_data=frame_level_data,
            image_hash_to_frame=image_hash_to_frame,
            frame_to_image_hash=frame_to_image_hash,
            duration=self.duration,
            fps=self.fps,
            number_of_frames=self.number_of_frames,
            data_link=data_link,
            height=height,
            width=width,
            audio_codec=audio_codec,
            audio_sample_rate=audio_sample_rate,
            audio_num_channels=audio_num_channels,
            audio_bit_depth=audio_bit_depth,
            task_uuid=label_row_dict.get("task_uuid", self._label_row_read_only_data.task_uuid),
            priority=label_row_dict.get("priority", self._label_row_read_only_data.priority),
            client_metadata=label_row_dict.get("client_metadata", self._label_row_read_only_data.client_metadata),
            images_data=label_row_dict.get("images_data", self._label_row_read_only_data.images_data),
            file_type=file_type,
            is_valid=bool(label_row_dict.get("is_valid", True)),
            backing_item_uuid=self.backing_item_uuid,
            assigned_user_email=label_row_dict.get(
                "assigned_user_email", self._label_row_read_only_data.assigned_user_email
            ),
            last_actioned_by_user_email=label_row_dict.get(
                "last_actioned_by_user_email", self._label_row_read_only_data.last_actioned_by_user_email
            ),
        )

    def _parse_labels_from_dict(
        self,
        label_row_dict: dict,
    ) -> None:
        object_answers = label_row_dict["object_answers"]
        classification_answers = label_row_dict["classification_answers"]

        self._parse_root_classifications_from_answers(classification_answers)

        for data_unit in label_row_dict["data_units"].values():
            data_type = DataType(label_row_dict["data_type"])
            labels = data_unit.get("labels", {})

            if data_type == DataType.IMG_GROUP or data_type == DataType.IMAGE:
                frame = int(data_unit["data_sequence"])
                self._add_object_instances_from_objects(labels.get("objects", []), frame)
                self._add_objects_answers(object_answers)

            elif (
                data_type == DataType.VIDEO
                or data_type == DataType.DICOM
                or data_type == DataType.NIFTI
                or data_type == DataType.PDF
                or data_type == DataType.SCENE
            ):
                for frame, frame_data in labels.items():
                    if data_type == DataType.SCENE and not str(frame).isdigit():
                        continue
                    frame_num = int(frame)
                    self._add_object_instances_from_objects(frame_data["objects"], frame_num)
                    self._add_frame_metadata(frame_num, frame_data.get("metadata"))
                self._add_objects_answers(object_answers)

            elif data_type == DataType.GROUP:
                # TODO: Make this work for classifications
                pass

            elif data_type == DataType.DICOM_STUDY:
                pass  # TODO: _add_object_answers a NO-OP here as well?

            elif data_type == DataType.MISSING_DATA_TYPE:
                raise NotImplementedError(f"Got an unexpected data type `{data_type}`")

            elif data_type == DataType.AUDIO or data_type == DataType.TIME_SERIES or data_type == DataType.PLAIN_TEXT:
                is_html = data_unit["data_type"] == "text/html"
                self._add_objects_instances_from_objects_without_frames(object_answers, html=is_html)
            else:
                exhaustive_guard(data_type, message=f"Missing implementation for datat type: {data_type}")

            self._add_data_unit_metadata(data_type, data_unit.get("metadata"))

        self._check_event_labels_consistent()

    def _check_event_labels_consistent(self) -> None:
        """Internal. Refuse a row that mixes event-based and frame-based labels.

        A row is one or the other, and which one is a property of the data, not of the individual label. On a
        continuous row every geometric object is a sequence of events closed by a `delete`; on a frame-based row
        no entry is an event at all, so an `event` tag there is a label the SDK could not have written and does
        not know how to read — carrying it through would mean saving back a claim it never verified.

        Checked at the two points where the row meets stored labels, parsing them and writing them back out.
        Half-built objects are free to dangle in between, but not to be saved: an object attached and never given
        an event has no labels to write, so saving it would drop it without a word.
        """
        for object_ in self._objects_map.values():
            if object_._is_event_based():
                continue
            interpolated_frames = object_._interpolated_frames()
            if interpolated_frames:
                raise LabelRowError(
                    f"Object `{object_.object_hash}` carries `interpolate` on frame(s) "
                    f"{interpolated_frames[:5]}{'...' if len(interpolated_frames) > 5 else ''}, but it is not an "
                    f"event-based object. Interpolation is only defined between keyframes of a continuous scene."
                )

        if self.is_event_based:
            for object_ in self._objects_map.values():
                if object_._is_event_based():
                    if not object_._frames_to_instance_data:
                        raise LabelRowError(
                            f"Object `{object_.object_hash}` was added to this event-based label row but has no "
                            f"events, so it has no labels to save. Write one with `upsert_event` (and end it with "
                            f"`delete_event`), or remove the object with `remove_object`."
                        )
                    object_._check_events_terminated()
            return

        for object_ in self._objects_map.values():
            tagged_frames = object_._event_tagged_frames()
            if tagged_frames:
                raise LabelRowError(
                    f"Object `{object_.object_hash}` carries an `event` tag on frame(s) "
                    f"{tagged_frames[:5]}{'...' if len(tagged_frames) > 5 else ''}, but this label row is not "
                    f"event-based. `event` marks a sparse upsert/delete on a continuous timeline and only has a "
                    f"meaning on a continuous scene, where the whole row is stored that way. A frame-based row "
                    f"holds frame labels, so this entry cannot be read as either one."
                )

    def _add_frame_metadata(self, frame: int, metadata: Optional[Dict[str, str]]):
        if metadata is not None:
            self._frame_metadata[frame] = DICOMSliceMetadata.from_dict(metadata)
        else:
            self._frame_metadata[frame] = None

    def _add_data_unit_metadata(self, data_type: DataType, metadata: Optional[Dict[str, str]]) -> None:
        if metadata is None:
            self._metadata = None
            return

        if data_type == DataType.DICOM:
            self._metadata = DICOMSeriesMetadata.from_dict(metadata)
        elif data_type == DataType.GROUP:
            self._metadata = DataGroupMetadata.from_dict(metadata)
        else:
            log.warning(
                f"Unexpected metadata for the data type: {data_type}. Please update the Encord SDK to the latest version."
            )

    def _add_objects_instances_from_objects_without_frames(
        self,
        object_answers: dict,
        html: bool = False,
    ):
        if html:
            for object_answer in object_answers.values():
                object_instance = self._create_new_html_object_instance(object_answer, object_answer["range_html"])
                self.add_object_instance(object_instance)

        else:
            for object_answer in object_answers.values():
                if object_answer.get("spaces"):
                    continue

                ranges: Ranges = []
                for range_elem in object_answer["range"]:
                    ranges.append(Range(range_elem[0], range_elem[1]))

                object_instance = self._create_new_object_instance_with_ranges(object_answer, ranges)
                self.add_object_instance(object_instance)

    def _add_object_instances_from_objects(
        self,
        objects_list: List[FrameObject],
        frame: int,
    ) -> None:
        for frame_object_label in objects_list:
            object_hash = frame_object_label["objectHash"]
            if object_hash in self._objects_map:
                self._add_coordinates_to_object_instance(frame_object_label, frame)
            elif self.is_event_based:
                # Attach empty, then write the stored entry: `add_object_instance` only admits an event-based
                # object that is empty or terminated, and the first stored entry alone is neither.
                label_class = self._ontology.structure.get_child_by_hash(
                    frame_object_label["featureHash"], type_=Object
                )
                self.add_object_instance(ObjectInstance(label_class, object_hash=object_hash))
                self._add_coordinates_to_object_instance(frame_object_label, frame)
            else:
                object_instance = self._create_new_object_instance(frame_object_label, frame)
                self.add_object_instance(object_instance)

    def _add_objects_answers(self, object_answers: dict):
        for answer in object_answers.values():
            object_hash = answer["objectHash"]
            # In cases when we had an object, added some attributes for this object, and then removed the object,
            # in some label rows we still have such "orphaned" answers.
            # To avoid parser errors, we're omitting attributes for the object that is not in label rows.
            if object_instance := self._objects_map.get(object_hash):
                object_instance.object_number = answer.get("objectNumber")
                answer_list = answer["classifications"]
                object_instance.set_answer_from_list(answer_list)

    def _add_action_answers(self, label_row_dict: dict):
        for answer in label_row_dict["object_actions"].values():
            object_hash = answer["objectHash"]
            object_instance = self._objects_map.get(object_hash)
            answer_list = answer["actions"]
            if object_instance is not None:
                object_instance.set_answer_from_list(answer_list)
            else:
                # Not great that we're looping through spaces, but usually not that many spaces on a label row
                answer_list = answer["actions"]
                for space in self._space_map.values():
                    object_on_space = space._objects_map.get(object_hash)
                    if object_on_space is not None:
                        object_on_space.set_answer_from_list(answers_list=answer_list)
                        break

    def _create_new_object_instance(self, frame_object_label: FrameObject, frame: int) -> ObjectInstance:
        ontology = self._ontology.structure
        feature_hash = frame_object_label["featureHash"]
        object_hash = frame_object_label["objectHash"]

        label_class = ontology.get_child_by_hash(feature_hash, type_=Object)
        object_instance = ObjectInstance(label_class, object_hash=object_hash)

        coordinates = frame_object_coordinates(frame_object_label)
        object_frame_instance_info = _AnnotationMetadata.from_dict(frame_object_label)

        object_instance.set_for_frames(
            coordinates=coordinates,
            frames=frame,
            created_at=object_frame_instance_info.created_at,
            created_by=object_frame_instance_info.created_by,
            last_edited_at=object_frame_instance_info.last_edited_at,
            last_edited_by=object_frame_instance_info.last_edited_by,
            confidence=object_frame_instance_info.confidence,
            manual_annotation=object_frame_instance_info.manual_annotation,
            reviews=object_frame_instance_info.reviews,
            is_deleted=object_frame_instance_info.is_deleted,
            event_kind=object_frame_instance_info.event_kind,
        )
        # `set_for_frames` copies only the fields it knows, so carry `interpolate` over by hand.
        object_instance._frames_to_instance_data[
            frame
        ].annotation_metadata._interpolate = object_frame_instance_info._interpolate
        return object_instance

    # This is only to be used by non-frame modalities (e.g. Audio)
    def _create_new_object_instance_with_ranges(
        self,
        object_answer: ObjectAnswerForNonGeometric,
        ranges: Ranges,
    ) -> ObjectInstance:
        feature_hash = object_answer["featureHash"]
        object_hash = object_answer["objectHash"]

        label_class = self._ontology.structure.get_child_by_hash(feature_hash, type_=Object)

        frame_info_dict = {k: v for k, v in object_answer.items() if v is not None}
        frame_info_dict.setdefault("confidence", 1.0)  # confidence sometimes not present.

        frame_object_dict = cast(BaseFrameObject, frame_info_dict)
        object_frame_instance_info = _AnnotationMetadata.from_dict(frame_object_dict)

        expected_shape: Shape
        coordinates: Union[AudioCoordinates, TimeRangeCoordinates, TextCoordinates]
        if self._label_row_read_only_data.data_type == DataType.AUDIO:
            expected_shape = Shape.AUDIO
            coordinates = AudioCoordinates(range=ranges)
        elif self._label_row_read_only_data.data_type == DataType.TIME_SERIES:
            expected_shape = Shape.TIME_RANGE
            coordinates = TimeRangeCoordinates(range=ranges)
        elif self._label_row_read_only_data.data_type == DataType.PLAIN_TEXT:
            expected_shape = Shape.TEXT
            coordinates = TextCoordinates(range=ranges)
        else:
            unknown_data_type = self._label_row_read_only_data.data_type
            raise RuntimeError(f"Unexpected data type[{unknown_data_type}] for range based objects")
        if label_class.shape != expected_shape:
            raise LabelRowError("Unsupported object shape for data type")
        object_instance = ObjectInstance(
            label_class, object_hash=object_hash, object_number=object_answer.get("objectNumber")
        )

        object_instance.set_for_frames(
            coordinates,
            frames=0,
            created_at=object_frame_instance_info.created_at,
            created_by=object_frame_instance_info.created_by,
            confidence=object_frame_instance_info.confidence,
            manual_annotation=object_frame_instance_info.manual_annotation,
            last_edited_at=object_frame_instance_info.last_edited_at,
            last_edited_by=object_frame_instance_info.last_edited_by,
            reviews=object_frame_instance_info.reviews,
            overwrite=True,
            # Always overwrite during label row dict parsing, as older dicts known to have duplicates
        )
        answer_list = object_answer["classifications"]
        object_instance.set_answer_from_list(answer_list)

        return object_instance

    def _create_new_html_object_instance(
        self,
        object_answer: ObjectAnswerForNonGeometric,
        range_html: dict,
    ) -> ObjectInstance:
        feature_hash = object_answer["featureHash"]
        object_hash = object_answer["objectHash"]

        label_class = self._ontology.structure.get_child_by_hash(feature_hash, type_=Object)

        frame_info_dict = {k: v for k, v in object_answer.items() if v is not None}
        frame_info_dict.setdefault("confidence", 1.0)  # confidence sometimes not present.

        frame_object_dict = cast(BaseFrameObject, frame_info_dict)
        object_frame_instance_info = _AnnotationMetadata.from_dict(frame_object_dict)

        object_instance = ObjectInstance(
            label_class, object_hash=object_hash, object_number=object_answer.get("objectNumber")
        )
        object_instance.set_for_frames(
            HtmlCoordinates(range=[HtmlRange.from_dict(x) for x in range_html]),
            frames=0,
            created_at=object_frame_instance_info.created_at,
            created_by=object_frame_instance_info.created_by,
            confidence=object_frame_instance_info.confidence,
            manual_annotation=object_frame_instance_info.manual_annotation,
            last_edited_at=object_frame_instance_info.last_edited_at,
            last_edited_by=object_frame_instance_info.last_edited_by,
            reviews=object_frame_instance_info.reviews,
            overwrite=True,
            # Always overwrite during label row dict parsing, as older dicts known to have duplicates
        )
        answer_list = object_answer["classifications"]
        object_instance.set_answer_from_list(answer_list)

        return object_instance

    def _add_coordinates_to_object_instance(
        self,
        frame_object_label: FrameObject,
        frame: int = 0,
    ) -> None:
        object_hash = frame_object_label["objectHash"]
        object_instance = self._objects_map[object_hash]

        coordinates = frame_object_coordinates(frame_object_label)
        object_frame_instance_info = _AnnotationMetadata.from_dict(frame_object_label)

        object_instance._set_for_frames(
            coordinates=coordinates,
            frames=frame,
            created_at=object_frame_instance_info.created_at,
            created_by=object_frame_instance_info.created_by,
            last_edited_at=object_frame_instance_info.last_edited_at,
            last_edited_by=object_frame_instance_info.last_edited_by,
            confidence=object_frame_instance_info.confidence,
            manual_annotation=object_frame_instance_info.manual_annotation,
            reviews=object_frame_instance_info.reviews,  # type: ignore
            is_deleted=object_frame_instance_info.is_deleted,
            event_kind=object_frame_instance_info.event_kind,
        )
        # `set_for_frames` copies only the fields it knows, so carry `interpolate` over by hand.
        object_instance._frames_to_instance_data[
            frame
        ].annotation_metadata._interpolate = object_frame_instance_info._interpolate

    def _parse_root_classifications_from_answers(self, classification_answers: Dict[str, ClassificationAnswer]) -> None:
        """Create the classification instances the label row holds itself from `classification_answers`.

        Classifications held by a space are created while parsing that space, see
        `Space._parse_classification_answers`.
        """
        if ROOT_SPACE_ID in self._space_map:
            # Some data types (multilayer images, time series) model the root layer as a space of its own,
            # which then holds everything placed on it. Nothing is left for the label row to hold.
            return

        for classification_answer in classification_answers.values():
            resolved_ranges = resolve_classification_ranges(classification_answer)
            if resolved_ranges is None:
                continue

            root_ranges, space_ranges = resolved_ranges

            # A classification instance lives either on the label row or on spaces, never both, so when a
            # space holds the classification too its placement is the one that is kept.
            if space_ranges:
                continue

            classification_instance = self._create_classification_instance_from_answer(
                classification_answer, frames=root_ranges
            )

            if not root_ranges and not classification_instance.is_range_only():
                # A frame based classification has to be on at least one frame to exist
                continue

            self.add_classification_instance(classification_instance)

    def _parse_image_group_frame_level_data(self, label_row_data_units: dict) -> Dict[int, FrameLevelImageGroupData]:
        frame_level_data: Dict[int, LabelRowV2.FrameLevelImageGroupData] = {}
        for payload in label_row_data_units.values():
            frame_number = int(payload["data_sequence"])
            frame_level_image_group_data = self.FrameLevelImageGroupData(
                image_hash=payload["data_hash"],
                image_title=payload["data_title"],
                data_link=payload.get("data_link"),
                file_type=payload["data_type"],
                frame_number=frame_number,
                # Dimensions should be always there
                # But we have some older entries that don't have them
                # So setting them to 0 for now until the format is not guaranteed to be enforced
                width=payload.get("width", 0),
                height=payload.get("height", 0),
            )
            frame_level_data[frame_number] = frame_level_image_group_data
        return frame_level_data

    def _get_or_create_classification_instance_on_spaces(
        self, classification_answer: ClassificationAnswer
    ) -> ClassificationInstance:
        """Get the classification instance for an answer, creating it if no space holds it yet.

        A classification may be placed on several spaces. All of those placements belong to a single
        ClassificationInstance, so an instance already created while parsing another space is reused here.

        The returned instance carries no placement of its own: the space applies it.
        """
        classification_hash = classification_answer["classificationHash"]

        for space in self._space_map.values():
            if classification_instance := space._classifications_map.get(classification_hash):
                return classification_instance

        feature_hash = classification_answer["featureHash"]
        label_class = self._ontology.structure.get_child_by_hash(feature_hash, type_=Classification)
        classification_instance = ClassificationInstance(label_class, classification_hash=classification_hash)
        self._add_static_answers_from_dict(classification_instance, classification_answer["classifications"])

        return classification_instance

    def _create_classification_instance_from_answer(
        self, classification_answer: ClassificationAnswer, frames: Ranges
    ) -> ClassificationInstance:
        """Create a ClassificationInstance from a classification answer.

        Args:
            classification_answer: The answer to build the classification instance from.
            frames: The frames to place the classification on, as resolved from the answer.
        """
        feature_hash = classification_answer["featureHash"]
        classification_hash = classification_answer["classificationHash"]

        label_class = self._ontology.structure.get_child_by_hash(feature_hash, type_=Classification)

        range_view = _AnnotationMetadata.from_dict(classification_answer)

        classification_instance = ClassificationInstance(
            label_class,
            classification_hash=classification_hash,
            range_only=self.is_event_based or not is_geometric(self.data_type),
        )

        classification_instance.set_for_frames(
            frames=frames,
            created_at=range_view.created_at,
            created_by=range_view.created_by,
            confidence=range_view.confidence,
            manual_annotation=range_view.manual_annotation,
            last_edited_at=range_view.last_edited_at,
            last_edited_by=range_view.last_edited_by,
            reviews=range_view.reviews,
            overwrite=True,  # Always overwrite during label row dict parsing, as older dicts known to have duplicates
        )

        answers_list = classification_answer["classifications"]
        self._add_static_answers_from_dict(classification_instance, answers_list)

        return classification_instance

    def _add_static_answers_from_dict(
        self, classification_instance: ClassificationInstance, answers_list: List[AttributeDict]
    ) -> None:
        classification_instance.set_answer_from_list(answers_list)

    def _check_labelling_is_initalised(self):
        if not self.is_labelling_initialised:
            raise LabelRowError(LABELLING_NOT_INITIALISED_ERROR_MESSAGE)

    def _extract_identity(self) -> Dict[str, Any]:
        """Capture the current identity fields for later restoration."""
        rod = self._label_row_read_only_data
        identity: Dict[str, Any] = {
            "label_hash": rod.label_hash,
            "data_hash": rod.data_hash,
            "dataset_hash": rod.dataset_hash,
            "branch_name": rod.branch_name,
        }
        if rod.data_type == DataType.IMG_GROUP:
            if rod.frame_to_image_hash:
                identity["frame_hashes"] = [rod.frame_to_image_hash[i] for i in sorted(rod.frame_to_image_hash)]
            else:
                frames = self.get_frames_metadata()
                identity["frame_hashes"] = [f.image_hash for f in sorted(frames, key=lambda f: f.frame_number)]
        return identity

    def _apply_identity(
        self,
        *,
        label_hash: Optional[str],
        data_hash: str,
        dataset_hash: str,
        branch_name: str,
        frame_hashes: Optional[List[str]] = None,
    ) -> None:
        """Rewrite identity fields on this instance while preserving annotation content."""
        self._label_row_read_only_data = replace(
            self._label_row_read_only_data,
            label_hash=label_hash,
            data_hash=data_hash,
            dataset_hash=dataset_hash,
            branch_name=branch_name,
        )

        # Remap frame_level_data image hashes so serialized data_units stay consistent.
        old_fld = self._label_row_read_only_data.frame_level_data
        if old_fld:
            if frame_hashes:
                # IMG_GROUP: explicit per-frame hash list, matched by sequence index.
                if len(frame_hashes) != len(old_fld):
                    raise LabelRowError(
                        f"frame_hashes length ({len(frame_hashes)}) does not match number of frames ({len(old_fld)})."
                    )
                new_fld: Dict[int, LabelRowV2.FrameLevelImageGroupData] = {}
                new_i2f: Dict[str, int] = {}
                new_f2i: Dict[int, str] = {}
                for idx, (frame_num, old_entry) in enumerate(sorted(old_fld.items())):
                    new_hash = frame_hashes[idx]
                    new_fld[frame_num] = replace(old_entry, image_hash=new_hash)
                    new_i2f[new_hash] = frame_num
                    new_f2i[frame_num] = new_hash
            else:
                # Non-IMG_GROUP: single data unit whose hash must match the new data_hash.
                new_fld = {}
                new_i2f = {}
                new_f2i = {}
                for frame_num, old_entry in old_fld.items():
                    new_fld[frame_num] = replace(old_entry, image_hash=data_hash)
                    new_i2f[data_hash] = frame_num
                    new_f2i[frame_num] = data_hash
            self._label_row_read_only_data = replace(
                self._label_row_read_only_data,
                frame_level_data=new_fld,
                image_hash_to_frame=new_i2f,
                frame_to_image_hash=new_f2i,
            )

    def _check_not_detached(self, operation: str) -> None:
        if self._is_detached:
            raise LabelRowError(
                f"Cannot '{operation}' on a detached label row. "
                "Detached label rows are not connected to the Encord platform. "
                "Use to_encord_dict() to export labels."
            )

    def _check_not_workflow_v3(self, member: str, alternative: str = "") -> None:
        if self._project_has_workflow_v3:
            raise WrongProjectTypeError(f'"{member}" is not available for Workflow V3 projects. {alternative}'.rstrip())

    def _method_not_supported_for_range_data_type(self, range_only: bool = False):
        if self.data_type in (DataType.AUDIO, DataType.TIME_SERIES) and not range_only:
            raise LabelRowError(f"This method is not supported for {self.data_type.value}.")

    def __repr__(self) -> str:
        return f"LabelRowV2(label_hash={self.label_hash}, data_hash={self.data_hash}, data_title={self.data_title})"


def _frame_views_to_frame_numbers(
    frame_views: Sequence[
        Union[
            ObjectInstance.Annotation,
            ClassificationInstance.Annotation,
            LabelRowV2.FrameView,
            _ObjectAnnotation,  # Here for backwards compatibility
            _ClassificationAnnotation,  # Here for backwards compatibility
        ]
    ],
) -> List[int]:
    return [frame_view.frame for frame_view in frame_views]
