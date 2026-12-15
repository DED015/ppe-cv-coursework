"""Гибридный мультимодальный пайплайн видеоаналитики контроля СИЗ на стройплощадке."""

from ppe_analytics.association import bind_ppe_to_person, naive_frame_or_box_bind
from ppe_analytics.config import PipelineConfig, load_config
from ppe_analytics.detector import (
    CascadeROIPPEDetector,
    FullFramePPEDetector,
    SahiPPEDetector,
)
from ppe_analytics.pipeline import PPEAnalyticsPipeline, evaluate_video_against_ground_truth
from ppe_analytics.pose_roi import PoseTrackerWrapper, crop_rois_from_frame, extract_anatomical_rois
from ppe_analytics.schemas import (
    TARGET_CLASS_NAMES,
    AnatomicalROI,
    BBox,
    BindingResult,
    FSMState,
    Keypoint,
    PersonPose,
    PPEClass,
    PPEDetection,
    ViolationEvent,
    VLMGroundingRef,
    VLMIncidentReport,
    WearStatus,
)
from ppe_analytics.tracking_fsm import (
    TemporalViolationFSM,
    normalized_polygon_to_pixels,
    point_in_polygon,
)
from ppe_analytics.vlm_verifier import MockVLMVerifier, QwenVLVerifier

__all__ = [
    "TARGET_CLASS_NAMES",
    "AnatomicalROI",
    "BBox",
    "BindingResult",
    "CascadeROIPPEDetector",
    "FSMState",
    "FullFramePPEDetector",
    "Keypoint",
    "MockVLMVerifier",
    "PPEAnalyticsPipeline",
    "PPEClass",
    "PPEDetection",
    "PersonPose",
    "PipelineConfig",
    "PoseTrackerWrapper",
    "QwenVLVerifier",
    "SahiPPEDetector",
    "TemporalViolationFSM",
    "VLMGroundingRef",
    "VLMIncidentReport",
    "ViolationEvent",
    "WearStatus",
    "bind_ppe_to_person",
    "crop_rois_from_frame",
    "evaluate_video_against_ground_truth",
    "extract_anatomical_rois",
    "load_config",
    "naive_frame_or_box_bind",
    "normalized_polygon_to_pixels",
    "point_in_polygon",
]
