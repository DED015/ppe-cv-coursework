"""Извлечение анатомических областей (ROI) по ключевым точкам позы и обертка YOLO26-pose."""

from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ppe_analytics.config import ROICascadeSettings
from ppe_analytics.dataset_utils import expand_box_xyxy
from ppe_analytics.schemas import (
    COCO_KEYPOINT_NAMES,
    AnatomicalROI,
    BBox,
    Keypoint,
    PersonPose,
)


def _visible_kps(
    person: PersonPose,
    names: Sequence[str],
    threshold: float,
) -> List[Keypoint]:
    """Возвращает видимые ключевые точки по заданному списку имен."""
    out: List[Keypoint] = []
    for name in names:
        kp = person.keypoints.get(name)
        if kp is not None and kp.conf >= threshold:
            out.append(kp)
    return out


def _mean_conf(person: PersonPose, names: Sequence[str]) -> float:
    confs = [person.keypoints[n].conf for n in names if n in person.keypoints]
    return float(sum(confs) / len(confs)) if confs else 0.0


def _make_roi(
    zone_name: str,
    raw_box: BBox,
    img_w: int,
    img_h: int,
    pad_ratio: float,
    min_crop_size: int,
    visible: bool,
    mean_kp_conf: float,
) -> AnatomicalROI:
    clipped_box = raw_box.clip(img_w, img_h)
    ex1, ey1, ex2, ey2 = expand_box_xyxy(
        clipped_box.to_xyxy(),
        img_w=img_w,
        img_h=img_h,
        pad_ratio=pad_ratio,
        min_side=min_crop_size,
    )
    crop_box = BBox(x1=float(ex1), y1=float(ey1), x2=float(ex2), y2=float(ey2)).clip(img_w, img_h)
    return AnatomicalROI(
        zone_name=zone_name,
        bbox=clipped_box,
        crop_bbox=crop_box,
        visible=visible,
        mean_kp_conf=round(float(mean_kp_conf), 4),
    )


def _estimate_head_scale(person: PersonPose, threshold: float) -> float:
    """Оценивает характерный масштаб головы по ключевым точкам или пропорциям человека."""
    le, re = person.keypoints.get("left_ear"), person.keypoints.get("right_ear")
    if le and re and le.conf >= threshold and re.conf >= threshold:
        dist = math.hypot(re.x - le.x, re.y - le.y)
        if dist > 4.0:
            return dist

    ls, rs = person.keypoints.get("left_shoulder"), person.keypoints.get("right_shoulder")
    if ls and rs and ls.conf >= threshold and rs.conf >= threshold:
        shoulder_w = math.hypot(rs.x - ls.x, rs.y - ls.y)
        if shoulder_w > 8.0:
            return 0.42 * shoulder_w

    ley, rey = person.keypoints.get("left_eye"), person.keypoints.get("right_eye")
    if ley and rey and ley.conf >= threshold and rey.conf >= threshold:
        eye_dist = math.hypot(rey.x - ley.x, rey.y - ley.y)
        if eye_dist > 3.0:
            return 2.2 * eye_dist

    return max(24.0, 0.18 * person.bbox.height)


def _build_hand_roi(
    side: str,
    person: PersonPose,
    img_w: int,
    img_h: int,
    cfg: ROICascadeSettings,
) -> AnatomicalROI:
    """Строит ROI кисти с экстраполяцией от локтя к запястью."""
    wrist_name = f"{side}_wrist"
    elbow_name = f"{side}_elbow"
    zone_name = f"{side}_hand"

    wrist = person.keypoints.get(wrist_name)
    elbow = person.keypoints.get(elbow_name)
    threshold = cfg.keypoint_conf_threshold

    if wrist is None or wrist.conf < threshold:
        fallback_box = BBox(
            x1=person.bbox.x1,
            y1=person.bbox.y1 + 0.35 * person.bbox.height,
            x2=person.bbox.x2,
            y2=person.bbox.y1 + 0.65 * person.bbox.height,
        )
        return _make_roi(
            zone_name=zone_name,
            raw_box=fallback_box,
            img_w=img_w,
            img_h=img_h,
            pad_ratio=0.15,
            min_crop_size=cfg.min_crop_size,
            visible=False,
            mean_kp_conf=wrist.conf if wrist is not None else 0.0,
        )

    if elbow is not None and elbow.conf >= threshold:
        dx = wrist.x - elbow.x
        dy = wrist.y - elbow.y
        forearm_len = math.hypot(dx, dy)
        hx = wrist.x + cfg.hand_extrapolation_alpha * dx
        hy = wrist.y + cfg.hand_extrapolation_alpha * dy
        half_side = max(cfg.min_crop_size * 0.35, 0.5 * cfg.hand_crop_scale * forearm_len)
        kp_conf = 0.5 * (wrist.conf + elbow.conf)
    else:
        hx, hy = wrist.x, wrist.y
        half_side = max(cfg.min_crop_size * 0.35, 0.11 * person.bbox.height)
        kp_conf = wrist.conf

    raw_hand_box = BBox(
        x1=hx - half_side,
        y1=hy - half_side,
        x2=hx + half_side,
        y2=hy + half_side,
    )
    return _make_roi(
        zone_name=zone_name,
        raw_box=raw_hand_box,
        img_w=img_w,
        img_h=img_h,
        pad_ratio=0.25,
        min_crop_size=cfg.min_crop_size,
        visible=True,
        mean_kp_conf=kp_conf,
    )


def extract_anatomical_rois(
    person: PersonPose,
    img_w: int,
    img_h: int,
    cfg: ROICascadeSettings,
) -> Dict[str, AnatomicalROI]:
    """Вычисляет 5 анатомических ROI (голова, глаза, торс, левая/правая кисть)."""
    threshold = cfg.keypoint_conf_threshold

    # 1. Голова и полоса глаз
    head_names = ("nose", "left_eye", "right_eye", "left_ear", "right_ear")
    eye_names = ("left_eye", "right_eye", "nose")
    head_kps = _visible_kps(person, head_names, threshold)
    eye_kps = _visible_kps(person, eye_names, threshold)
    scale = _estimate_head_scale(person, threshold)

    if head_kps:
        eye_ref = eye_kps if eye_kps else head_kps
        cx = sum(kp.x for kp in head_kps) / len(head_kps)
        eye_y = sum(kp.y for kp in eye_ref) / len(eye_ref)
        head_raw = BBox(
            x1=cx - 0.80 * scale,
            y1=eye_y - 1.35 * scale,
            x2=cx + 0.80 * scale,
            y2=eye_y + 0.55 * scale,
        )
        head_visible = True
        head_conf = _mean_conf(person, head_names)
    else:
        cx = person.bbox.center[0]
        head_raw = BBox(
            x1=person.bbox.x1 + 0.15 * person.bbox.width,
            y1=person.bbox.y1,
            x2=person.bbox.x2 - 0.15 * person.bbox.width,
            y2=person.bbox.y1 + 0.25 * person.bbox.height,
        )
        eye_y = person.bbox.y1 + 0.14 * person.bbox.height
        head_visible = False
        head_conf = _mean_conf(person, head_names)

    head_roi = _make_roi(
        zone_name="head",
        raw_box=head_raw,
        img_w=img_w,
        img_h=img_h,
        pad_ratio=cfg.head_pad_ratio,
        min_crop_size=cfg.min_crop_size,
        visible=head_visible,
        mean_kp_conf=head_conf,
    )

    if eye_kps:
        ex = sum(kp.x for kp in eye_kps) / len(eye_kps)
        ey = sum(kp.y for kp in eye_kps) / len(eye_kps)
        eyes_raw = BBox(
            x1=ex - 0.70 * scale,
            y1=ey - 0.35 * scale,
            x2=ex + 0.70 * scale,
            y2=ey + 0.45 * scale,
        )
        eyes_visible = True
    else:
        eyes_raw = BBox(
            x1=head_raw.x1 + 0.10 * head_raw.width,
            y1=eye_y - 0.20 * scale,
            x2=head_raw.x2 - 0.10 * head_raw.width,
            y2=eye_y + 0.35 * scale,
        )
        eyes_visible = False

    eyes_roi = _make_roi(
        zone_name="eyes",
        raw_box=eyes_raw,
        img_w=img_w,
        img_h=img_h,
        pad_ratio=cfg.head_pad_ratio,
        min_crop_size=cfg.min_crop_size,
        visible=eyes_visible,
        mean_kp_conf=_mean_conf(person, eye_names),
    )

    # 2. Торс (плечи + бедра)
    shoulder_names = ("left_shoulder", "right_shoulder")
    hip_names = ("left_hip", "right_hip")
    torso_names = shoulder_names + hip_names
    vis_shoulders = _visible_kps(person, shoulder_names, threshold)
    vis_hips = _visible_kps(person, hip_names, threshold)
    vis_torso = vis_shoulders + vis_hips
    torso_visible = (len(vis_shoulders) == 2) or (len(vis_shoulders) >= 1 and len(vis_hips) >= 1)

    if torso_visible:
        xs = [kp.x for kp in vis_torso]
        ys = [kp.y for kp in vis_torso]
        min_x, max_x = min(xs), max(xs)
        min_y = min(ys)
        # Если бедра не видны, продлеваем торс вниз пропорционально ширине плеч
        if not vis_hips:
            sw = max(24.0, max_x - min_x)
            max_y = min_y + 1.45 * sw
        else:
            max_y = max(ys)
        if max_x - min_x < 16.0:
            half_w = 0.28 * person.bbox.width
            min_x = person.bbox.center[0] - half_w
            max_x = person.bbox.center[0] + half_w
        torso_raw = BBox(x1=min_x, y1=min_y, x2=max_x, y2=max_y)
    else:
        torso_raw = BBox(
            x1=person.bbox.x1 + 0.10 * person.bbox.width,
            y1=person.bbox.y1 + 0.20 * person.bbox.height,
            x2=person.bbox.x2 - 0.10 * person.bbox.width,
            y2=person.bbox.y1 + 0.62 * person.bbox.height,
        )

    torso_roi = _make_roi(
        zone_name="torso",
        raw_box=torso_raw,
        img_w=img_w,
        img_h=img_h,
        pad_ratio=cfg.torso_pad_ratio,
        min_crop_size=cfg.min_crop_size,
        visible=torso_visible,
        mean_kp_conf=_mean_conf(person, torso_names),
    )

    # 3. Кисти рук
    left_hand_roi = _build_hand_roi("left", person, img_w, img_h, cfg)
    right_hand_roi = _build_hand_roi("right", person, img_w, img_h, cfg)

    return {
        "head": head_roi,
        "eyes": eyes_roi,
        "torso": torso_roi,
        "left_hand": left_hand_roi,
        "right_hand": right_hand_roi,
    }


def crop_rois_from_frame(
    frame: np.ndarray,
    rois: Dict[str, AnatomicalROI],
    include_torso: bool = True,
) -> Dict[str, Tuple[np.ndarray, AnatomicalROI]]:
    """Вырезает видимые ROI-кропы из кадра.

    Зоны 'head' и 'eyes' объединяются в один общий кроп 'head',
    чтобы не прогонять детектор СИЗ дважды по одной и той же области головы.
    """
    img_h, img_w = frame.shape[:2]
    crops: Dict[str, Tuple[np.ndarray, AnatomicalROI]] = {}
    target_zones = ["head", "left_hand", "right_hand"]
    if include_torso:
        target_zones.append("torso")

    for zname in target_zones:
        roi = rois.get(zname)
        if roi is None:
            continue
        if zname == "head":
            eyes_roi = rois.get("eyes")
            if not roi.visible and (eyes_roi is None or not eyes_roi.visible):
                continue
        elif not roi.visible:
            continue

        x1, y1, x2, y2 = roi.crop_bbox.clip(img_w, img_h).to_int_xyxy()
        if x2 - x1 < 8 or y2 - y1 < 8:
            continue
        crops[zname] = (frame[y1:y2, x1:x2], roi)

    return crops


def parse_ultralytics_pose_results(results_obj: object) -> List[PersonPose]:
    """Преобразует объект Results от Ultralytics YOLO-pose в список PersonPose."""
    boxes = getattr(results_obj, "boxes", None)
    if boxes is None or len(boxes) == 0:
        return []

    xyxy_arr = boxes.xyxy.cpu().numpy()
    conf_arr = boxes.conf.cpu().numpy() if getattr(boxes, "conf", None) is not None else np.ones(len(xyxy_arr))
    ids_tensor = getattr(boxes, "id", None)
    ids_arr = ids_tensor.int().cpu().numpy() if ids_tensor is not None else None

    kps_obj = getattr(results_obj, "keypoints", None)
    kps_data = kps_obj.data.cpu().numpy() if (kps_obj is not None and getattr(kps_obj, "data", None) is not None) else None

    persons: List[PersonPose] = []
    for idx in range(len(xyxy_arr)):
        x1, y1, x2, y2 = (float(v) for v in xyxy_arr[idx])
        track_id = int(ids_arr[idx]) if ids_arr is not None else (idx + 1)
        kp_dict: Dict[str, Keypoint] = {}
        if kps_data is not None and idx < len(kps_data):
            for kp_idx, kp_name in enumerate(COCO_KEYPOINT_NAMES):
                if kp_idx < kps_data.shape[1]:
                    kx, ky, kc = kps_data[idx, kp_idx]
                    kp_dict[kp_name] = Keypoint(
                        x=float(kx),
                        y=float(ky),
                        conf=max(0.0, min(1.0, float(kc))),
                    )
        persons.append(
            PersonPose(
                track_id=track_id,
                bbox=BBox(x1=x1, y1=y1, x2=x2, y2=y2),
                conf=max(0.0, min(1.0, float(conf_arr[idx]))),
                keypoints=kp_dict,
            )
        )
    return persons


class PoseTrackerWrapper:
    """Обертка над Ultralytics YOLO26-pose с поддержкой трекинга ByteTrack."""

    def __init__(
        self,
        model_path: str = "yolo26s-pose.pt",
        conf: float = 0.35,
        tracker: str = "bytetrack.yaml",
        device: str | int = 0,
        predict_fn: Optional[Callable[..., Sequence[object]]] = None,
    ) -> None:
        self.model_path = model_path
        self.conf = conf
        self.tracker = tracker
        self.device = device
        self._predict_fn = predict_fn
        self._model = None

    def _ensure_model(self) -> None:
        if self._model is None and self._predict_fn is None:
            from ultralytics import YOLO

            self._model = YOLO(self.model_path)

    def detect_and_track(self, frame: np.ndarray, persist: bool = True) -> List[PersonPose]:
        """Возвращает список людей с трековыми ID и 17 ключевыми точками позы."""
        if self._predict_fn is not None:
            results = self._predict_fn(frame, persist=persist)
        else:
            self._ensure_model()
            if persist:
                results = self._model.track(
                    frame,
                    persist=True,
                    tracker=self.tracker,
                    conf=self.conf,
                    device=self.device,
                    verbose=False,
                )
            else:
                results = self._model.predict(
                    frame,
                    conf=self.conf,
                    device=self.device,
                    verbose=False,
                )

        if not results:
            return []
        if isinstance(results[0], PersonPose):
            return list(results)  # type: ignore[arg-type]
        return parse_ultralytics_pose_results(results[0])
