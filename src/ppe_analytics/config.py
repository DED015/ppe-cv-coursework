"""Загрузка и валидация YAML-конфигурации пайплайна."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple

import yaml
from pydantic import BaseModel, Field


class ProjectSettings(BaseModel):
    name: str = "ppe-video-analytics"
    version: str = "0.1.0"
    target_classes: Dict[int, str] = Field(
        default_factory=lambda: {0: "helmet", 1: "vest", 2: "gloves", 3: "goggles"}
    )


class ModelsSettings(BaseModel):
    pose_model: str = "yolo26s-pose.pt"
    ppe_full_model: str = "weights/yolo26s_ppe_full.pt"
    ppe_cascade_model: str = "weights/yolo26s_ppe_cascade.pt"
    baseline_compare_model: str = "yolo11s.pt"
    pose_conf: float = 0.35
    ppe_conf: float = 0.30
    ppe_iou: float = 0.45
    imgsz_full: int = 640
    imgsz_roi: int = 320


class ROICascadeSettings(BaseModel):
    keypoint_conf_threshold: float = 0.35
    min_crop_size: int = 96
    head_pad_ratio: float = 0.45
    torso_pad_ratio: float = 0.20
    hand_extrapolation_alpha: float = 0.35
    hand_crop_scale: float = 0.55


class SahiSettings(BaseModel):
    slice_height: int = 512
    slice_width: int = 512
    overlap_height_ratio: float = 0.20
    overlap_width_ratio: float = 0.20


class AssociationSettings(BaseModel):
    helmet_head_ioa_min: float = 0.25
    helmet_eye_margin_ratio: float = 0.25
    helmet_hand_reject_ratio: float = 0.90
    goggles_eye_ioa_min: float = 0.15
    vest_torso_ioa_min: float = 0.30
    gloves_hand_ioa_min: float = 0.15


class TrackingFSMSettings(BaseModel):
    tracker: str = "bytetrack.yaml"
    required_ppe: List[str] = Field(
        default_factory=lambda: ["helmet", "vest", "gloves", "goggles"]
    )
    confirm_seconds: float = 2.0
    clear_seconds: float = 1.5
    occlusion_grace_seconds: float = 1.5
    danger_zone_normalized: List[Tuple[float, float]] = Field(
        default_factory=lambda: [(0.05, 0.20), (0.95, 0.20), (0.95, 0.98), (0.05, 0.98)]
    )


class VLMSettings(BaseModel):
    enabled: bool = True
    model_id: str = "Qwen/Qwen3-VL-4B-Instruct"
    fallback_model_id: str = "Qwen/Qwen3-VL-8B-Instruct"
    quantization: str = "fp16"
    max_image_side: int = 768
    max_new_tokens: int = 512
    temperature: float = 0.1
    trigger_on_uncertain_conf_below: float = 0.55
    cooldown_seconds_per_track: float = 15.0


class PipelineConfig(BaseModel):
    project: ProjectSettings = Field(default_factory=ProjectSettings)
    models: ModelsSettings = Field(default_factory=ModelsSettings)
    roi_cascade: ROICascadeSettings = Field(default_factory=ROICascadeSettings)
    sahi: SahiSettings = Field(default_factory=SahiSettings)
    association: AssociationSettings = Field(default_factory=AssociationSettings)
    tracking_fsm: TrackingFSMSettings = Field(default_factory=TrackingFSMSettings)
    vlm: VLMSettings = Field(default_factory=VLMSettings)


def load_config(path: str | Path = "configs/pipeline.yaml") -> PipelineConfig:
    """Загружает конфигурацию из YAML-файла."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise FileNotFoundError(f"Config file not found: {cfg_path}")
    with cfg_path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return PipelineConfig.model_validate(raw)
