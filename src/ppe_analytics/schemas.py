"""Типизированные схемы данных для всех этапов пайплайна контроля СИЗ."""

from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional, Tuple

from pydantic import BaseModel, Field, model_validator


class PPEClass(str, Enum):
    """Унифицированные 4 целевых класса СИЗ."""

    HELMET = "helmet"
    VEST = "vest"
    GLOVES = "gloves"
    GOGGLES = "goggles"


TARGET_CLASS_NAMES: Dict[int, str] = {
    0: PPEClass.HELMET.value,
    1: PPEClass.VEST.value,
    2: PPEClass.GLOVES.value,
    3: PPEClass.GOGGLES.value,
}

NAME_TO_CLASS_ID: Dict[str, int] = {v: k for k, v in TARGET_CLASS_NAMES.items()}


class WearStatus(str, Enum):
    """Статус ношения конкретного элемента СИЗ для отдельного рабочего."""

    WORN = "worn"
    MISSING = "missing"
    HELD_IN_HAND = "held_in_hand"
    NEARBY = "nearby"
    UNKNOWN = "unknown"


class FSMState(str, Enum):
    """Состояния конечного автомата временного гистерезиса."""

    COMPLIANT = "COMPLIANT"
    SUSPECTED = "SUSPECTED"
    PENDING_VLM = "PENDING_VLM"
    VIOLATION_CONFIRMED = "VIOLATION_CONFIRMED"


class BBox(BaseModel):
    """Ограничивающая рамка в пиксельных координатах (x1, y1, x2, y2)."""

    x1: float
    y1: float
    x2: float
    y2: float

    @model_validator(mode="after")
    def _ensure_order(self) -> "BBox":
        if self.x2 < self.x1:
            self.x1, self.x2 = self.x2, self.x1
        if self.y2 < self.y1:
            self.y1, self.y2 = self.y2, self.y1
        return self

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def center(self) -> Tuple[float, float]:
        return ((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)

    def to_xyxy(self) -> Tuple[float, float, float, float]:
        return (self.x1, self.y1, self.x2, self.y2)

    def to_int_xyxy(self) -> Tuple[int, int, int, int]:
        return (int(round(self.x1)), int(round(self.y1)), int(round(self.x2)), int(round(self.y2)))

    def clip(self, img_w: int, img_h: int) -> "BBox":
        return BBox(
            x1=max(0.0, min(float(img_w), self.x1)),
            y1=max(0.0, min(float(img_h), self.y1)),
            x2=max(0.0, min(float(img_w), self.x2)),
            y2=max(0.0, min(float(img_h), self.y2)),
        )

    def intersection_area(self, other: "BBox") -> float:
        ix1 = max(self.x1, other.x1)
        iy1 = max(self.y1, other.y1)
        ix2 = min(self.x2, other.x2)
        iy2 = min(self.y2, other.y2)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        return (ix2 - ix1) * (iy2 - iy1)

    def iou(self, other: "BBox") -> float:
        inter = self.intersection_area(other)
        union = self.area + other.area - inter
        return inter / union if union > 0.0 else 0.0

    def ioa(self, target_zone: "BBox") -> float:
        """Доля площади текущего бокса (self), попавшая внутрь target_zone."""
        if self.area <= 0.0:
            return 0.0
        return self.intersection_area(target_zone) / self.area


COCO_KEYPOINT_NAMES: Tuple[str, ...] = (
    "nose",
    "left_eye",
    "right_eye",
    "left_ear",
    "right_ear",
    "left_shoulder",
    "right_shoulder",
    "left_elbow",
    "right_elbow",
    "left_wrist",
    "right_wrist",
    "left_hip",
    "right_hip",
    "left_knee",
    "right_knee",
    "left_ankle",
    "right_ankle",
)


class Keypoint(BaseModel):
    """Одна ключевая точка позы COCO."""

    x: float
    y: float
    conf: float = Field(ge=0.0, le=1.0)


class PersonPose(BaseModel):
    """Обнаруженный человек, его трековый ID и 17 ключевых точек позы."""

    track_id: int
    bbox: BBox
    conf: float = Field(ge=0.0, le=1.0)
    keypoints: Dict[str, Keypoint] = Field(default_factory=dict)

    def anchor_foot(self, min_conf: float = 0.35) -> Tuple[float, float]:
        """Точка опоры для проверки попадания в полигон опасной зоны."""
        la = self.keypoints.get("left_ankle")
        ra = self.keypoints.get("right_ankle")
        valid = [kp for kp in (la, ra) if kp is not None and kp.conf >= min_conf]
        if valid:
            return (
                sum(kp.x for kp in valid) / len(valid),
                sum(kp.y for kp in valid) / len(valid),
            )
        return ((self.bbox.x1 + self.bbox.x2) / 2.0, self.bbox.y2)


class AnatomicalROI(BaseModel):
    """Анатомическая область рабочего (голова, глаза, торс, кисти) для каскада."""

    zone_name: str  # "head", "eyes", "torso", "left_hand", "right_hand"
    bbox: BBox
    crop_bbox: BBox
    visible: bool = True
    mean_kp_conf: float = 0.0


class PPEDetection(BaseModel):
    """Одна детекция элемента СИЗ в координатах исходного кадра."""

    cls_name: PPEClass
    bbox: BBox
    conf: float = Field(ge=0.0, le=1.0)
    source: str = "full"  # "full", "sahi", "roi_cascade"


class BindingResult(BaseModel):
    """Результат геометрической привязки элемента СИЗ к конкретному рабочему."""

    track_id: int
    ppe_type: PPEClass
    status: WearStatus
    matched_detection: Optional[PPEDetection] = None
    zone_bbox: Optional[BBox] = None
    reason: str = ""
    confidence: float = 0.0


class VLMGroundingRef(BaseModel):
    """Привязка фрагмента текстового вывода VLM к координатам на изображении."""

    ppe_type: str
    status: str
    bbox_xyxy: List[int] = Field(default_factory=list, min_length=0, max_length=4)
    note: str = ""


class VLMIncidentReport(BaseModel):
    """Структурированный ответ мультимодальной VLM (Qwen3-VL)."""

    confirmed_violation: bool
    ppe_assessment: Dict[str, str] = Field(default_factory=dict)
    grounding_refs: List[VLMGroundingRef] = Field(default_factory=list)
    incident_report_ru: str
    latency_sec: float = 0.0
    model_name: str = ""


class ViolationEvent(BaseModel):
    """Подтвержденное (или отправленное на верификацию) событие нарушения."""

    event_id: str
    track_id: int
    frame_idx: int
    timestamp_sec: float
    in_danger_zone: bool
    missing_ppe: List[PPEClass]
    duration_sec: float
    worker_bbox: BBox
    bindings: List[BindingResult] = Field(default_factory=list)
    vlm_report: Optional[VLMIncidentReport] = None
