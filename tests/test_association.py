"""Юнит-тесты извлечения анатомических ROI, детекторов (SAHI/Cascade) и привязки СИЗ."""

from __future__ import annotations

import numpy as np
import pytest

from ppe_analytics.association import bind_ppe_to_person, naive_frame_or_box_bind
from ppe_analytics.config import AssociationSettings, ROICascadeSettings
from ppe_analytics.detector import (
    CascadeROIPPEDetector,
    SahiPPEDetector,
    class_aware_nms,
    generate_tile_grid,
    reproject_crop_detections,
)
from ppe_analytics.pose_roi import crop_rois_from_frame, extract_anatomical_rois
from ppe_analytics.schemas import BBox, Keypoint, PersonPose, PPEClass, PPEDetection, WearStatus


def _make_standing_worker(track_id: int = 1) -> PersonPose:
    """Создает эталонного рабочего ростом ~400 px в кадре 1280x720."""
    kps = {
        "nose": Keypoint(x=640, y=170, conf=0.95),
        "left_eye": Keypoint(x=632, y=162, conf=0.95),
        "right_eye": Keypoint(x=648, y=162, conf=0.95),
        "left_ear": Keypoint(x=620, y=166, conf=0.90),
        "right_ear": Keypoint(x=660, y=166, conf=0.90),
        "left_shoulder": Keypoint(x=595, y=220, conf=0.95),
        "right_shoulder": Keypoint(x=685, y=220, conf=0.95),
        "left_elbow": Keypoint(x=575, y=290, conf=0.90),
        "right_elbow": Keypoint(x=705, y=290, conf=0.90),
        "left_wrist": Keypoint(x=560, y=350, conf=0.90),
        "right_wrist": Keypoint(x=720, y=350, conf=0.90),
        "left_hip": Keypoint(x=605, y=360, conf=0.90),
        "right_hip": Keypoint(x=675, y=360, conf=0.90),
        "left_ankle": Keypoint(x=610, y=520, conf=0.90),
        "right_ankle": Keypoint(x=670, y=520, conf=0.90),
    }
    return PersonPose(
        track_id=track_id,
        bbox=BBox(x1=540, y1=120, x2=740, y2=540),
        conf=0.96,
        keypoints=kps,
    )


def test_extract_anatomical_rois_and_hand_extrapolation() -> None:
    worker = _make_standing_worker()
    cfg = ROICascadeSettings()
    rois = extract_anatomical_rois(worker, img_w=1280, img_h=720, cfg=cfg)

    assert set(rois.keys()) == {"head", "eyes", "torso", "left_hand", "right_hand"}
    assert all(roi.visible for roi in rois.values())
    # Экстраполированная левая кисть смещается от запястья (560, 350) дальше от локтя (575, 290)
    lh_cx, lh_cy = rois["left_hand"].bbox.center
    assert lh_cx < 560.0
    assert lh_cy > 350.0

    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    crops = crop_rois_from_frame(frame, rois)
    assert {"head", "torso", "left_hand", "right_hand"} == set(crops.keys())


def test_extract_rois_marks_occluded_zones_not_visible() -> None:
    worker = _make_standing_worker()
    for name in ("nose", "left_eye", "right_eye", "left_ear", "right_ear"):
        worker.keypoints[name] = Keypoint(x=640, y=165, conf=0.10)
    worker.keypoints["left_wrist"] = Keypoint(x=560, y=350, conf=0.05)
    worker.keypoints["right_wrist"] = Keypoint(x=720, y=350, conf=0.05)

    rois = extract_anatomical_rois(worker, img_w=1280, img_h=720, cfg=ROICascadeSettings())
    assert not rois["head"].visible
    assert not rois["eyes"].visible
    assert not rois["left_hand"].visible
    assert not rois["right_hand"].visible
    assert rois["torso"].visible


def test_bind_helmet_worn_vs_held_in_hand_vs_nearby() -> None:
    worker = _make_standing_worker()
    rois = extract_anatomical_rois(worker, img_w=1280, img_h=720, cfg=ROICascadeSettings())
    assoc_cfg = AssociationSettings()

    # Случай 1: каска надета на голову, плюс мелкие перчатки, очки и жилет на месте
    dets_worn = [
        PPEDetection(cls_name=PPEClass.HELMET, bbox=BBox(x1=612, y1=115, x2=668, y2=158), conf=0.92),
        PPEDetection(cls_name=PPEClass.GOGGLES, bbox=BBox(x1=622, y1=154, x2=658, y2=172), conf=0.81),
        PPEDetection(cls_name=PPEClass.VEST, bbox=BBox(x1=592, y1=220, x2=688, y2=360), conf=0.94),
        PPEDetection(cls_name=PPEClass.GLOVES, bbox=BBox(x1=540, y1=355, x2=572, y2=390), conf=0.78),
        PPEDetection(cls_name=PPEClass.GLOVES, bbox=BBox(x1=710, y1=355, x2=742, y2=390), conf=0.79),
    ]
    res_worn = {b.ppe_type: b for b in bind_ppe_to_person(worker, rois, dets_worn, assoc_cfg)}
    assert res_worn[PPEClass.HELMET].status == WearStatus.WORN
    assert res_worn[PPEClass.GOGGLES].status == WearStatus.WORN
    assert res_worn[PPEClass.VEST].status == WearStatus.WORN
    assert res_worn[PPEClass.GLOVES].status == WearStatus.WORN

    # Случай 2 (Проблема 2): каска в руке около правого запястья (720, 350), а на голове пусто
    helmet_in_hand = PPEDetection(
        cls_name=PPEClass.HELMET,
        bbox=BBox(x1=695, y1=340, x2=745, y2=388),
        conf=0.91,
    )
    res_hand = {b.ppe_type: b for b in bind_ppe_to_person(worker, rois, [helmet_in_hand], assoc_cfg)}
    assert res_hand[PPEClass.HELMET].status == WearStatus.HELD_IN_HAND

    # Наивный боксовый биндер в том же случае ошибочно считает каску надетой!
    naive = {b.ppe_type: b for b in naive_frame_or_box_bind(worker.bbox, [helmet_in_hand])}
    assert naive[PPEClass.HELMET].status == WearStatus.WORN

    # Случай 3: каска лежит рядом на земле (в пределах расширенного поиска, но далеко от головы и кистей)
    helmet_on_ground = PPEDetection(
        cls_name=PPEClass.HELMET,
        bbox=BBox(x1=490, y1=495, x2=538, y2=538),
        conf=0.88,
    )
    res_near = {b.ppe_type: b for b in bind_ppe_to_person(worker, rois, [helmet_on_ground], assoc_cfg)}
    assert res_near[PPEClass.HELMET].status == WearStatus.NEARBY


def test_tile_grid_reprojection_nms_and_cascade_detector() -> None:
    tiles = generate_tile_grid(1280, 720, slice_w=512, slice_h=512, overlap_w=0.2, overlap_h=0.2)
    assert len(tiles) >= 6
    assert tiles[-1][2] == 1280 and tiles[-1][3] == 720

    crop_box = BBox(x1=500, y1=100, x2=700, y2=300)
    local_det = PPEDetection(cls_name=PPEClass.GOGGLES, bbox=BBox(x1=20, y1=30, x2=60, y2=50), conf=0.85)
    reproj = reproject_crop_detections([local_det], crop_box, source="roi_cascade")
    assert reproj[0].bbox.to_xyxy() == pytest.approx((520, 130, 560, 150))

    dup = PPEDetection(cls_name=PPEClass.GOGGLES, bbox=BBox(x1=522, y1=131, x2=559, y2=149), conf=0.70)
    kept = class_aware_nms([reproj[0], dup], iou_threshold=0.45)
    assert len(kept) == 1
    assert kept[0].conf == pytest.approx(0.85)

    # Проверяем SAHI и Cascade с мок-инференсом
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    sahi_det = SahiPPEDetector(
        model_path="unused.pt",
        include_full_frame=False,
        predict_fn=lambda imgs: [[PPEDetection(cls_name=PPEClass.GLOVES, bbox=BBox(x1=10, y1=10, x2=30, y2=30), conf=0.8)] for _ in imgs],
    )
    assert len(sahi_det.detect(frame)) == len(tiles)

    worker = _make_standing_worker()
    rois = extract_anatomical_rois(worker, 1280, 720, ROICascadeSettings())
    crops = crop_rois_from_frame(frame, rois)
    cascade = CascadeROIPPEDetector(
        model_path="unused.pt",
        predict_fn=lambda imgs: [[PPEDetection(cls_name=PPEClass.GLOVES, bbox=BBox(x1=5, y1=5, x2=25, y2=25), conf=0.9)] for _ in imgs],
    )
    cdets = cascade.detect_from_crops(frame, crops.values(), combine_with_full=False)
    assert len(cdets) >= 1
    assert all(d.source == "roi_cascade" for d in cdets)
