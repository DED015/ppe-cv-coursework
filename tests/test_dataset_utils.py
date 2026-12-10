"""Локальные юнит-тесты схем, конфигурации и модуля унификации датасетов."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from ppe_analytics.config import load_config
from ppe_analytics.dataset_utils import (
    CONSTRUCTION_PPE_TO_UNIFIED,
    SH17_TO_UNIFIED,
    YoloBox,
    compute_dataset_statistics,
    crop_image_and_boxes,
    generate_roi_crops_for_sample,
    merge_split_into_unified,
    parse_yolo_label_file,
    remap_boxes,
    write_yolo_label_file,
    xyxy_to_yolo,
)
from ppe_analytics.schemas import BBox, Keypoint, PersonPose


def test_load_default_pipeline_config() -> None:
    cfg = load_config("configs/pipeline.yaml")
    assert cfg.project.target_classes == {0: "helmet", 1: "vest", 2: "gloves", 3: "goggles"}
    assert cfg.models.pose_model == "yolo26s-pose.pt"
    assert cfg.tracking_fsm.confirm_seconds == pytest.approx(2.0)
    assert len(cfg.tracking_fsm.danger_zone_normalized) >= 3


def test_bbox_iou_and_ioa_geometry() -> None:
    head = BBox(x1=100, y1=100, x2=200, y2=200)
    helmet_inside = BBox(x1=110, y1=100, x2=190, y2=150)
    helmet_outside = BBox(x1=300, y1=300, x2=350, y2=350)

    assert helmet_inside.ioa(head) == pytest.approx(1.0)
    assert helmet_inside.iou(head) == pytest.approx(0.4)
    assert helmet_outside.ioa(head) == pytest.approx(0.0)


def test_person_pose_anchor_foot_uses_visible_ankles_or_bbox_fallback() -> None:
    pose_with_ankles = PersonPose(
        track_id=1,
        bbox=BBox(x1=10, y1=20, x2=110, y2=220),
        conf=0.9,
        keypoints={
            "left_ankle": Keypoint(x=40.0, y=210.0, conf=0.8),
            "right_ankle": Keypoint(x=80.0, y=214.0, conf=0.7),
        },
    )
    assert pose_with_ankles.anchor_foot() == pytest.approx((60.0, 212.0))

    pose_occluded_legs = PersonPose(
        track_id=2,
        bbox=BBox(x1=10, y1=20, x2=110, y2=220),
        conf=0.9,
        keypoints={"left_ankle": Keypoint(x=40.0, y=210.0, conf=0.1)},
    )
    assert pose_occluded_legs.anchor_foot() == pytest.approx((60.0, 220.0))


def test_sh17_and_construction_ppe_class_remapping() -> None:
    sh17_raw = [
        YoloBox(class_id=0, cx=0.5, cy=0.5, w=0.4, h=0.8),   # person -> dropped
        YoloBox(class_id=10, cx=0.5, cy=0.2, w=0.1, h=0.1),  # helmet -> 0
        YoloBox(class_id=16, cx=0.5, cy=0.5, w=0.2, h=0.3),  # safety-vest -> 1
        YoloBox(class_id=9, cx=0.3, cy=0.6, w=0.04, h=0.04), # gloves -> 2
        YoloBox(class_id=8, cx=0.5, cy=0.25, w=0.05, h=0.03),# glasses -> 3
    ]
    mapped_sh17 = remap_boxes(sh17_raw, SH17_TO_UNIFIED)
    assert [b.class_id for b in mapped_sh17] == [0, 1, 2, 3]

    cppe_raw = [
        YoloBox(class_id=0, cx=0.5, cy=0.2, w=0.1, h=0.1),   # helmet -> 0
        YoloBox(class_id=2, cx=0.5, cy=0.5, w=0.2, h=0.3),   # vest -> 1
        YoloBox(class_id=1, cx=0.3, cy=0.6, w=0.04, h=0.04), # gloves -> 2
        YoloBox(class_id=4, cx=0.5, cy=0.25, w=0.05, h=0.03),# goggles -> 3
        YoloBox(class_id=6, cx=0.5, cy=0.2, w=0.1, h=0.1),   # no_helmet -> dropped
    ]
    mapped_cppe = remap_boxes(cppe_raw, CONSTRUCTION_PPE_TO_UNIFIED)
    assert [b.class_id for b in mapped_cppe] == [0, 1, 2, 3]


def test_crop_image_and_boxes_reprojects_small_objects() -> None:
    img = np.zeros((400, 600, 3), dtype=np.uint8)
    glove_box = xyxy_to_yolo(2, 220, 180, 250, 210, 600, 400)
    far_helmet = xyxy_to_yolo(0, 10, 10, 60, 60, 600, 400)
    assert glove_box is not None and far_helmet is not None

    crop_img, local_boxes = crop_image_and_boxes(img, [glove_box, far_helmet], (200, 150, 300, 250))
    assert crop_img is not None
    assert crop_img.shape == (100, 100, 3)
    assert len(local_boxes) == 1
    assert local_boxes[0].class_id == 2
    assert local_boxes[0].cx == pytest.approx(0.35, abs=0.02)
    assert local_boxes[0].cy == pytest.approx(0.45, abs=0.02)


def test_merge_roi_crops_and_dataset_statistics(tmp_path: Path) -> None:
    src_imgs = tmp_path / "src_imgs"
    src_lbls = tmp_path / "src_lbls"
    src_imgs.mkdir()
    src_lbls.mkdir()

    img = np.full((640, 640, 3), 120, dtype=np.uint8)
    img_path = src_imgs / "sample1.jpg"
    cv2.imwrite(str(img_path), img)

    # SH17: head(12) + helmet(10) + small gloves(9: 20x20 px -> small at 640)
    raw = [
        YoloBox(class_id=12, cx=0.5, cy=0.25, w=0.15, h=0.15),
        YoloBox(class_id=10, cx=0.5, cy=0.20, w=0.14, h=0.10),
        YoloBox(class_id=11, cx=0.35, cy=0.55, w=0.05, h=0.05),
        YoloBox(class_id=9, cx=0.35, cy=0.55, w=0.03, h=0.03),
    ]
    write_yolo_label_file(src_lbls / "sample1.txt", raw)

    dst_imgs = tmp_path / "dst_imgs"
    dst_lbls = tmp_path / "dst_lbls"
    n_merged = merge_split_into_unified(
        src_imgs, src_lbls, dst_imgs, dst_lbls, dataset_kind="sh17", prefix="sh17"
    )
    assert n_merged == 1
    parsed = parse_yolo_label_file(dst_lbls / "sh17_sample1.txt")
    assert len(parsed) == 2

    stats = compute_dataset_statistics(dst_lbls, ref_imgsz=640)
    assert stats.class_counts["helmet"] == 1
    assert stats.class_counts["gloves"] == 1
    assert stats.size_buckets_at_640["gloves"]["small"] == 1

    crop_imgs = tmp_path / "crops_imgs"
    crop_lbls = tmp_path / "crops_lbls"
    n_crops = generate_roi_crops_for_sample(
        img_path, raw, "sh17", crop_imgs, crop_lbls, prefix="crop"
    )
    assert n_crops >= 2
