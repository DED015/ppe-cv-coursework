"""Юнит-тесты мультимодального модуля VLM (Set-of-Mark, парсинг JSON) и сквозного видеопайплайна."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import cv2
import numpy as np

from ppe_analytics.config import PipelineConfig
from ppe_analytics.detector import CascadeROIPPEDetector
from ppe_analytics.pipeline import PPEAnalyticsPipeline, evaluate_video_against_ground_truth
from ppe_analytics.pose_roi import PoseTrackerWrapper
from ppe_analytics.schemas import (
    BBox,
    BindingResult,
    Keypoint,
    PersonPose,
    PPEClass,
    PPEDetection,
    ViolationEvent,
    WearStatus,
)
from ppe_analytics.vlm_verifier import MockVLMVerifier, build_som_collage, parse_vlm_json_response


def _sample_person() -> PersonPose:
    return PersonPose(
        track_id=3,
        bbox=BBox(x1=220, y1=80, x2=360, y2=420),
        conf=0.95,
        keypoints={
            "nose": Keypoint(x=290, y=120, conf=0.95),
            "left_eye": Keypoint(x=282, y=112, conf=0.95),
            "right_eye": Keypoint(x=298, y=112, conf=0.95),
            "left_ear": Keypoint(x=270, y=116, conf=0.90),
            "right_ear": Keypoint(x=310, y=116, conf=0.90),
            "left_shoulder": Keypoint(x=250, y=165, conf=0.95),
            "right_shoulder": Keypoint(x=330, y=165, conf=0.95),
            "left_elbow": Keypoint(x=235, y=225, conf=0.90),
            "right_elbow": Keypoint(x=345, y=225, conf=0.90),
            "left_wrist": Keypoint(x=225, y=275, conf=0.90),
            "right_wrist": Keypoint(x=355, y=275, conf=0.90),
            "left_hip": Keypoint(x=260, y=280, conf=0.90),
            "right_hip": Keypoint(x=320, y=280, conf=0.90),
            "left_ankle": Keypoint(x=265, y=405, conf=0.90),
            "right_ankle": Keypoint(x=315, y=405, conf=0.90),
        },
    )


def test_build_som_collage_respects_max_side_and_metadata() -> None:
    frame = np.full((720, 1280, 3), 90, dtype=np.uint8)
    person = _sample_person()
    bindings = [
        BindingResult(
            track_id=3,
            ppe_type=PPEClass.HELMET,
            status=WearStatus.MISSING,
            zone_bbox=BBox(x1=265, y1=80, x2=315, y2=135),
            reason="helmet_missing",
        ),
        BindingResult(
            track_id=3,
            ppe_type=PPEClass.VEST,
            status=WearStatus.WORN,
            matched_detection=PPEDetection(cls_name=PPEClass.VEST, bbox=BBox(x1=250, y1=165, x2=330, y2=280), conf=0.92),
            reason="vest_on_torso",
        ),
    ]
    zone = np.array([[50, 50], [1200, 50], [1200, 700], [50, 700]], dtype=np.int32)
    img, meta = build_som_collage(frame, person, zone, bindings, max_side=768)

    assert max(img.size) <= 768
    assert meta["track_id"] == 3
    assert len(meta["marks"]) == 2
    assert meta["marks"][0]["ppe_type"] == "helmet"


def test_parse_vlm_json_response_variants() -> None:
    person = _sample_person()
    bindings = [
        BindingResult(track_id=3, ppe_type=PPEClass.HELMET, status=WearStatus.MISSING, zone_bbox=person.bbox)
    ]

    fenced_raw = (
        "<think>Checking helmet region carefully.</think>\n"
        "```json\n"
        "{\n"
        '  "confirmed_violation": true,\n'
        '  "ppe_assessment": {"helmet": "missing", "vest": "worn"},\n'
        '  "grounding_refs": [{"ppe_type": "helmet", "status": "missing", "bbox_xyxy": [265, 80, 315, 135], "note": "head bare"}],\n'
        '  "incident_report_ru": "Рабочий ID#3 в опасной зоне находится без защитной каски (область головы [265, 80, 315, 135])."\n'
        "}\n"
        "```"
    )
    rep1 = parse_vlm_json_response(fenced_raw, person.bbox, bindings, latency_sec=1.25, model_name="Qwen3-VL-4B")
    assert rep1.confirmed_violation is True
    assert rep1.ppe_assessment["helmet"] == "missing"
    assert rep1.grounding_refs[0].bbox_xyxy == [265, 80, 315, 135]
    assert "ID#3" in rep1.incident_report_ru

    malformed_raw = "Не удалось сформировать JSON: каска отсутствует на голове рабочего."
    rep2 = parse_vlm_json_response(malformed_raw, person.bbox, bindings)
    assert rep2.confirmed_violation is True
    assert "каска" in rep2.incident_report_ru


def test_end_to_end_synthetic_video_pipeline_and_gt_eval(tmp_path: Path) -> None:
    # Генерируем короткое тестовое видео (30 кадров при 10 FPS = 3.0 сек)
    video_path = tmp_path / "synthetic_site.mp4"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (640, 480))
    for _ in range(30):
        frame = np.full((480, 640, 3), 110, dtype=np.uint8)
        writer.write(frame)
    writer.release()

    cfg = PipelineConfig()
    cfg.tracking_fsm.confirm_seconds = 1.0
    cfg.tracking_fsm.clear_seconds = 0.5
    cfg.tracking_fsm.required_ppe = ["helmet", "vest"]

    person = _sample_person()
    pose_mock = PoseTrackerWrapper(predict_fn=lambda frame, persist=True: [person])

    # На всех кадрах есть только жилет, а каски нет -> через 1.0 сек срабатывает VLM-событие
    def mock_crop_predict(imgs: Sequence[np.ndarray]):
        return [[PPEDetection(cls_name=PPEClass.VEST, bbox=BBox(x1=10, y1=10, x2=90, y2=110), conf=0.9)] for _ in imgs]

    det_mock = CascadeROIPPEDetector(model_path="unused.pt", predict_fn=mock_crop_predict)
    vlm_mock = MockVLMVerifier(force_confirm=True)

    pipeline = PPEAnalyticsPipeline(
        cfg=cfg,
        mode="hybrid",
        pose_tracker=pose_mock,
        ppe_detector=det_mock,
        vlm_verifier=vlm_mock,
    )

    out_video = tmp_path / "out.mp4"
    out_json = tmp_path / "incidents.json"
    cards_dir = tmp_path / "cards"
    summary = pipeline.process_video(
        video_path=video_path,
        output_video_path=out_video,
        output_json_path=out_json,
        cards_dir=cards_dir,
        run_vlm_deferred=True,
    )

    assert summary["frames_processed"] == 30
    assert summary["vlm_confirmed_alerts"] == 1
    assert out_video.exists()
    assert out_json.exists()
    assert len(summary["incident_cards"]) == 1
    assert Path(summary["incident_cards"][0]).exists()

    events = [ViolationEvent.model_validate(e) for e in summary["events"]]
    gt_entry = {
        "ground_truth_incidents": [
            {"ppe_missing": "helmet", "start_sec": 0.5, "end_sec": 2.5}
        ]
    }
    eval_metrics = evaluate_video_against_ground_truth(events, gt_entry, video_duration_sec=3.0)
    assert eval_metrics["recall"] == 1.0
    assert eval_metrics["precision"] == 1.0
    assert eval_metrics["fp"] == 0.0
