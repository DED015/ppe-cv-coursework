"""Оркестратор полного гибридного пайплайна видеоаналитики (Configs A/B/C/D) и оценка метрик."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from ppe_analytics.association import bind_ppe_to_person, naive_frame_or_box_bind
from ppe_analytics.config import PipelineConfig
from ppe_analytics.detector import CascadeROIPPEDetector, FullFramePPEDetector, SahiPPEDetector
from ppe_analytics.pose_roi import PoseTrackerWrapper, crop_rois_from_frame, extract_anatomical_rois
from ppe_analytics.schemas import (
    AnatomicalROI,
    BindingResult,
    FSMState,
    PersonPose,
    PPEClass,
    PPEDetection,
    ViolationEvent,
    WearStatus,
)
from ppe_analytics.tracking_fsm import (
    TemporalViolationFSM,
    normalized_polygon_to_pixels,
    point_in_polygon,
)
from ppe_analytics.viz import draw_frame_annotations, save_incident_card_image
from ppe_analytics.vlm_verifier import MockVLMVerifier, QwenVLVerifier


SUPPORTED_MODES = ("baseline", "sahi", "cascade", "hybrid")


@dataclass
class _DeferredVLMTask:
    event_idx: int
    frame_bgr: np.ndarray
    person: PersonPose
    danger_zone_px: Optional[np.ndarray]
    bindings: List[BindingResult]
    duration_sec: float
    timestamp_sec: float


class PPEAnalyticsPipeline:
    """Единый пайплайн для режимов Baseline (A), SAHI (B), Pose-ROI (C) и Hybrid+VLM (D)."""

    def __init__(
        self,
        cfg: PipelineConfig,
        mode: str = "hybrid",
        pose_tracker: Optional[PoseTrackerWrapper] = None,
        ppe_detector: Optional[object] = None,
        vlm_verifier: Optional[object] = None,
    ) -> None:
        if mode not in SUPPORTED_MODES:
            raise ValueError(f"Unknown mode '{mode}'. Expected one of {SUPPORTED_MODES}")
        self.cfg = cfg
        self.mode = mode
        self.required_ppe: Tuple[PPEClass, ...] = tuple(
            PPEClass(name) for name in cfg.tracking_fsm.required_ppe
        )

        self.pose_tracker = pose_tracker or PoseTrackerWrapper(
            model_path=cfg.models.pose_model,
            conf=cfg.models.pose_conf,
            tracker=cfg.tracking_fsm.tracker,
        )

        if ppe_detector is not None:
            self.ppe_detector = ppe_detector
        elif mode == "baseline":
            self.ppe_detector = FullFramePPEDetector(
                model_path=cfg.models.ppe_full_model,
                conf=cfg.models.ppe_conf,
                iou=cfg.models.ppe_iou,
                imgsz=cfg.models.imgsz_full,
            )
        elif mode == "sahi":
            self.ppe_detector = SahiPPEDetector(
                model_path=cfg.models.ppe_full_model,
                conf=cfg.models.ppe_conf,
                iou=cfg.models.ppe_iou,
                imgsz=cfg.models.imgsz_full,
                slice_width=cfg.sahi.slice_width,
                slice_height=cfg.sahi.slice_height,
                overlap_width_ratio=cfg.sahi.overlap_width_ratio,
                overlap_height_ratio=cfg.sahi.overlap_height_ratio,
            )
        else:
            full_det = FullFramePPEDetector(
                model_path=cfg.models.ppe_full_model,
                conf=cfg.models.ppe_conf,
                iou=cfg.models.ppe_iou,
                imgsz=cfg.models.imgsz_full,
            )
            self.ppe_detector = CascadeROIPPEDetector(
                model_path=cfg.models.ppe_cascade_model,
                conf=cfg.models.ppe_conf,
                iou=cfg.models.ppe_iou,
                imgsz_roi=cfg.models.imgsz_roi,
                full_detector=full_det,
            )

        if vlm_verifier is not None:
            self.vlm_verifier = vlm_verifier
        elif mode == "hybrid" and cfg.vlm.enabled:
            self.vlm_verifier = QwenVLVerifier(cfg.vlm)
        else:
            self.vlm_verifier = MockVLMVerifier()

        self.fsm = TemporalViolationFSM(
            cfg=cfg.tracking_fsm,
            vlm_cooldown_seconds=cfg.vlm.cooldown_seconds_per_track,
        )

    def _detect_ppe_for_frame(
        self,
        frame_bgr: np.ndarray,
        persons_in_zone: Sequence[PersonPose],
        rois_by_track: Dict[int, Dict[str, AnatomicalROI]],
    ) -> List[PPEDetection]:
        if isinstance(self.ppe_detector, CascadeROIPPEDetector):
            roi_crops: List[Tuple[np.ndarray, AnatomicalROI]] = []
            for person in persons_in_zone:
                crops_dict = crop_rois_from_frame(frame_bgr, rois_by_track[person.track_id])
                roi_crops.extend(crops_dict.values())
            return self.ppe_detector.detect_from_crops(frame_bgr, roi_crops, combine_with_full=True)
        return self.ppe_detector.detect(frame_bgr)  # type: ignore[attr-defined]

    def process_video(
        self,
        video_path: str | Path,
        output_video_path: Optional[str | Path] = None,
        output_json_path: Optional[str | Path] = None,
        cards_dir: Optional[str | Path] = None,
        danger_zone_normalized: Optional[Sequence[Tuple[float, float]]] = None,
        max_frames: Optional[int] = None,
        run_vlm_deferred: bool = True,
    ) -> Dict[str, Any]:
        """Обрабатывает видеофайл целиком, собирает инциденты и метрики."""
        vpath = Path(video_path)
        if not vpath.exists():
            raise FileNotFoundError(f"Video not found: {vpath}")

        cap = cv2.VideoCapture(str(vpath))
        if not cap.isOpened():
            raise RuntimeError(f"Failed to open video: {vpath}")

        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        if fps <= 1.0 or fps > 120.0:
            fps = 25.0
        dt = 1.0 / fps
        img_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        img_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        poly_norm = danger_zone_normalized or self.cfg.tracking_fsm.danger_zone_normalized
        danger_zone_px = normalized_polygon_to_pixels(poly_norm, img_w, img_h)

        writer: Optional[cv2.VideoWriter] = None
        if output_video_path is not None:
            out_vpath = Path(output_video_path)
            out_vpath.parent.mkdir(parents=True, exist_ok=True)
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(str(out_vpath), fourcc, fps, (img_w, img_h))

        self.fsm = TemporalViolationFSM(
            cfg=self.cfg.tracking_fsm,
            vlm_cooldown_seconds=self.cfg.vlm.cooldown_seconds_per_track,
        )

        events: List[ViolationEvent] = []
        deferred_vlm: List[_DeferredVLMTask] = []
        raw_alert_frames = 0
        flicker_count_no_fsm = 0
        prev_raw_bad_by_track: Dict[int, bool] = {}

        frame_idx = 0
        cv_elapsed = 0.0
        persist_tracks = self.mode == "hybrid"

        try:
            while True:
                if max_frames is not None and frame_idx >= max_frames:
                    break
                ok, frame_bgr = cap.read()
                if not ok:
                    break

                t_start = time.perf_counter()
                timestamp_sec = frame_idx * dt
                persons = self.pose_tracker.detect_and_track(frame_bgr, persist=persist_tracks)

                in_zone_map: Dict[int, bool] = {}
                rois_by_track: Dict[int, Dict[str, AnatomicalROI]] = {}
                persons_in_zone: List[PersonPose] = []

                for person in persons:
                    in_zone = (
                        point_in_polygon(person.anchor_foot(), danger_zone_px)
                        if self.mode == "hybrid"
                        else True
                    )
                    in_zone_map[person.track_id] = in_zone
                    if self.mode in ("cascade", "hybrid"):
                        rois_by_track[person.track_id] = extract_anatomical_rois(
                            person, img_w, img_h, self.cfg.roi_cascade
                        )
                    if in_zone:
                        persons_in_zone.append(person)

                detections = self._detect_ppe_for_frame(frame_bgr, persons_in_zone, rois_by_track)

                bindings_by_track: Dict[int, List[BindingResult]] = {}
                fsm_states_by_track: Dict[int, Dict[PPEClass, FSMState]] = {}

                for person in persons:
                    tid = person.track_id
                    if self.mode in ("baseline", "sahi"):
                        bindings = naive_frame_or_box_bind(
                            person.bbox, detections, self.required_ppe, track_id=tid
                        )
                    else:
                        bindings = bind_ppe_to_person(
                            person,
                            rois_by_track[tid],
                            detections,
                            self.cfg.association,
                            required_ppe=self.required_ppe,
                        )
                    bindings_by_track[tid] = bindings

                    bad_items = [
                        b.ppe_type
                        for b in bindings
                        if b.status in {WearStatus.MISSING, WearStatus.HELD_IN_HAND, WearStatus.NEARBY}
                    ]
                    is_bad = bool(bad_items) and in_zone_map[tid]
                    if tid in prev_raw_bad_by_track and prev_raw_bad_by_track[tid] != is_bad:
                        flicker_count_no_fsm += 1
                    prev_raw_bad_by_track[tid] = is_bad

                    if self.mode == "hybrid":
                        states, triggers = self.fsm.update(
                            track_id=tid,
                            in_danger_zone=in_zone_map[tid],
                            bindings=bindings,
                            timestamp_sec=timestamp_sec,
                            dt=dt,
                        )
                        fsm_states_by_track[tid] = states
                        if triggers:
                            max_dur = max(
                                self.fsm.get_missing_duration(tid, p) for p in triggers
                            )
                            ev = ViolationEvent(
                                event_id=f"ev_{uuid.uuid4().hex[:8]}",
                                track_id=tid,
                                frame_idx=frame_idx,
                                timestamp_sec=round(timestamp_sec, 3),
                                in_danger_zone=True,
                                missing_ppe=triggers,
                                duration_sec=round(max_dur, 2),
                                worker_bbox=person.bbox,
                                bindings=bindings,
                            )
                            ev_idx = len(events)
                            events.append(ev)
                            if self.cfg.vlm.enabled:
                                if run_vlm_deferred:
                                    deferred_vlm.append(
                                        _DeferredVLMTask(
                                            event_idx=ev_idx,
                                            frame_bgr=frame_bgr.copy(),
                                            person=person,
                                            danger_zone_px=danger_zone_px,
                                            bindings=bindings,
                                            duration_sec=max_dur,
                                            timestamp_sec=timestamp_sec,
                                        )
                                    )
                                else:
                                    report = self.vlm_verifier.verify_incident(
                                        frame_bgr, person, danger_zone_px, bindings, max_dur, timestamp_sec
                                    )
                                    events[ev_idx].vlm_report = report
                                    self.fsm.apply_vlm_verdict(
                                        tid, triggers, report.confirmed_violation, timestamp_sec
                                    )
                    else:
                        if is_bad:
                            raw_alert_frames += 1
                            events.append(
                                ViolationEvent(
                                    event_id=f"ev_{uuid.uuid4().hex[:8]}",
                                    track_id=tid,
                                    frame_idx=frame_idx,
                                    timestamp_sec=round(timestamp_sec, 3),
                                    in_danger_zone=in_zone_map[tid],
                                    missing_ppe=bad_items,
                                    duration_sec=round(dt, 3),
                                    worker_bbox=person.bbox,
                                    bindings=bindings,
                                )
                            )

                cv_elapsed += time.perf_counter() - t_start
                if self.mode == "hybrid" and frame_idx % int(max(1, round(fps))) == 0:
                    self.fsm.prune_stale_tracks(timestamp_sec)

                if writer is not None:
                    inst_fps = (frame_idx + 1) / max(1e-6, cv_elapsed)
                    vis = draw_frame_annotations(
                        frame_bgr=frame_bgr,
                        persons=persons,
                        bindings_by_track=bindings_by_track,
                        fsm_states_by_track=fsm_states_by_track,
                        danger_zone_px=danger_zone_px if self.mode == "hybrid" else None,
                        fps_val=inst_fps,
                        config_label=self.mode.upper(),
                        detections=detections,
                    )
                    writer.write(vis)

                frame_idx += 1
        finally:
            cap.release()
            if writer is not None:
                writer.release()

        # Отложенный прогон VLM по триггерным событиям (оптимально для памяти T4 и точного замера CV FPS)
        vlm_confirmed = 0
        vlm_rejected = 0
        incident_cards: List[str] = []

        if self.mode == "hybrid" and self.cfg.vlm.enabled and run_vlm_deferred:
            for task in deferred_vlm:
                report, collage, _ = self.vlm_verifier.verify_with_collage(
                    task.frame_bgr,
                    task.person,
                    task.danger_zone_px,
                    task.bindings,
                    task.duration_sec,
                    task.timestamp_sec,
                )
                events[task.event_idx].vlm_report = report
                if report.confirmed_violation:
                    vlm_confirmed += 1
                else:
                    vlm_rejected += 1

                if cards_dir is not None:
                    card_path = Path(cards_dir) / f"card_{events[task.event_idx].event_id}.png"
                    save_incident_card_image(
                        collage, report, card_path, task.person.track_id, task.timestamp_sec
                    )
                    incident_cards.append(str(card_path))
        elif self.mode == "hybrid":
            for ev in events:
                if ev.vlm_report is None or ev.vlm_report.confirmed_violation:
                    vlm_confirmed += 1
                else:
                    vlm_rejected += 1

        duration_min = max(1e-6, (frame_idx * dt) / 60.0)
        cv_fps = frame_idx / max(1e-6, cv_elapsed)
        flicker_total = self.fsm.flicker_count if self.mode == "hybrid" else flicker_count_no_fsm

        summary: Dict[str, Any] = {
            "mode": self.mode,
            "video": str(vpath.name),
            "frames_processed": frame_idx,
            "video_duration_sec": round(frame_idx * dt, 2),
            "cv_fps": round(cv_fps, 2),
            "total_alerts": len(events) if self.mode == "hybrid" else raw_alert_frames,
            "vlm_confirmed_alerts": vlm_confirmed if self.mode == "hybrid" else raw_alert_frames,
            "vlm_rejected_fp": vlm_rejected,
            "flicker_count": flicker_total,
            "alerts_per_min": round(
                (vlm_confirmed if self.mode == "hybrid" else raw_alert_frames) / duration_min, 2
            ),
            "incident_cards": incident_cards,
            "events": [ev.model_dump(mode="json") for ev in events],
        }

        if output_json_path is not None:
            jpath = Path(output_json_path)
            jpath.parent.mkdir(parents=True, exist_ok=True)
            jpath.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

        return summary


def evaluate_video_against_ground_truth(
    events: Sequence[ViolationEvent],
    gt_video_entry: Dict[str, Any],
    video_duration_sec: float,
    tolerance_sec: float = 1.5,
) -> Dict[str, float]:
    """Сравнивает события пайплайна с эталонной интервальной разметкой видео."""
    gt_incidents = list(gt_video_entry.get("ground_truth_incidents") or [])
    active_events = [
        ev for ev in events
        if ev.vlm_report is None or ev.vlm_report.confirmed_violation
    ]

    matched_gt = set()
    tp = 0
    fp = 0

    for ev in active_events:
        hit_idx = None
        for idx, gt in enumerate(gt_incidents):
            if idx in matched_gt:
                continue
            gt_ppe = str(gt.get("ppe_missing", ""))
            start_s = float(gt.get("start_sec", 0.0)) - tolerance_sec
            end_s = float(gt.get("end_sec", 0.0)) + tolerance_sec
            if start_s <= ev.timestamp_sec <= end_s and any(p.value == gt_ppe for p in ev.missing_ppe):
                hit_idx = idx
                break
        if hit_idx is not None:
            matched_gt.add(hit_idx)
            tp += 1
        else:
            fp += 1

    fn = len(gt_incidents) - len(matched_gt)
    precision = tp / (tp + fp) if (tp + fp) > 0 else (1.0 if not gt_incidents else 0.0)
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    dur_min = max(1e-6, video_duration_sec / 60.0)

    return {
        "tp": float(tp),
        "fp": float(fp),
        "fn": float(fn),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "fp_per_min": round(fp / dur_min, 2),
    }
