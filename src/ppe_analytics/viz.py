"""Визуализация кадров видеопотока и сохранение карточек инцидентов."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional, Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ppe_analytics.schemas import (
    BindingResult,
    FSMState,
    PersonPose,
    PPEClass,
    PPEDetection,
    VLMIncidentReport,
    WearStatus,
)

SHORT_CODE: Dict[PPEClass, str] = {
    PPEClass.HELMET: "H",
    PPEClass.VEST: "V",
    PPEClass.GLOVES: "G",
    PPEClass.GOGGLES: "O",
}

STATUS_TAG: Dict[WearStatus, str] = {
    WearStatus.WORN: "OK",
    WearStatus.MISSING: "MISS",
    WearStatus.HELD_IN_HAND: "HAND",
    WearStatus.NEARBY: "NEAR",
    WearStatus.UNKNOWN: "UNK",
}


def draw_frame_annotations(
    frame_bgr: np.ndarray,
    persons: Sequence[PersonPose],
    bindings_by_track: Dict[int, Sequence[BindingResult]],
    fsm_states_by_track: Dict[int, Dict[PPEClass, FSMState]],
    danger_zone_px: Optional[np.ndarray],
    fps_val: float,
    config_label: str,
    detections: Optional[Sequence[PPEDetection]] = None,
) -> np.ndarray:
    """Отрисовывает опасную зону, треки рабочих, статусы СИЗ и FPS на кадре."""
    vis = frame_bgr.copy()

    if danger_zone_px is not None and len(danger_zone_px) >= 3:
        overlay = vis.copy()
        cv2.fillPoly(overlay, [danger_zone_px.reshape(-1, 1, 2)], (40, 180, 40))
        vis = cv2.addWeighted(overlay, 0.12, vis, 0.88, 0.0)
        cv2.polylines(vis, [danger_zone_px.reshape(-1, 1, 2)], True, (0, 210, 0), 2)

    if detections:
        for det in detections:
            dx1, dy1, dx2, dy2 = det.bbox.to_int_xyxy()
            cv2.rectangle(vis, (dx1, dy1), (dx2, dy2), (220, 180, 40), 1)

    for person in persons:
        tid = person.track_id
        x1, y1, x2, y2 = person.bbox.to_int_xyxy()
        states = fsm_states_by_track.get(tid, {})
        bindings = bindings_by_track.get(tid, [])

        box_color = (0, 200, 0)
        if any(s in {FSMState.VIOLATION_CONFIRMED, FSMState.PENDING_VLM} for s in states.values()):
            box_color = (0, 40, 255)
        elif any(s == FSMState.SUSPECTED for s in states.values()):
            box_color = (0, 165, 255)
        elif not states and any(
            b.status in {WearStatus.MISSING, WearStatus.HELD_IN_HAND, WearStatus.NEARBY}
            for b in bindings
        ):
            box_color = (0, 40, 255)

        cv2.rectangle(vis, (x1, y1), (x2, y2), box_color, 2)
        badges = [
            f"{SHORT_CODE.get(b.ppe_type, '?')}:{STATUS_TAG.get(b.status, '?')}"
            for b in bindings
        ]
        header = f"ID#{tid} " + " ".join(badges)
        (tw, th), _ = cv2.getTextSize(header, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
        cv2.rectangle(vis, (x1, max(0, y1 - th - 8)), (x1 + tw + 6, y1), box_color, -1)
        cv2.putText(
            vis,
            header,
            (x1 + 3, max(th + 2, y1 - 4)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.48,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )

    hud = f"{config_label} | CV FPS: {fps_val:.1f}"
    cv2.rectangle(vis, (8, 8), (16 + len(hud) * 10, 36), (25, 25, 25), -1)
    cv2.putText(vis, hud, (14, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
    return vis


def _load_cyrillic_font(size: int = 14) -> ImageFont.ImageFont:
    """Подбирает TrueType-шрифт с поддержкой кириллицы (DejaVu / Liberation / Arial)."""
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "DejaVuSans.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except Exception:
            continue
    return ImageFont.load_default()


def save_incident_card_image(
    collage_img: Image.Image,
    report: VLMIncidentReport,
    output_path: Path,
    track_id: int,
    timestamp_sec: float,
) -> Path:
    """Сохраняет Set-of-Mark коллаж с подписью отчета VLM в PNG для отчета и Gradio."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = collage_img.size
    footer_h = 100
    canvas = Image.new("RGB", (w, h + footer_h), (248, 249, 251))
    canvas.paste(collage_img, (0, 0))
    draw = ImageDraw.Draw(canvas)

    status_str = "НАРУШЕНИЕ ПОДТВЕРЖДЕНО" if report.confirmed_violation else "ОТКЛОНЕНО КАК ЛОЖНОЕ"
    header = f"Track ID#{track_id} | t={timestamp_sec:.1f}s | {status_str} | {report.model_name}"
    text = report.incident_report_ru
    wrapped = [text[i : i + 88] for i in range(0, min(len(text), 264), 88)]

    font_hdr = _load_cyrillic_font(14)
    font_body = _load_cyrillic_font(13)

    draw.text((10, h + 8), header, fill=(180, 20, 20) if report.confirmed_violation else (20, 120, 40), font=font_hdr)
    for idx, line in enumerate(wrapped):
        draw.text((10, h + 32 + idx * 20), line, fill=(30, 30, 30), font=font_body)

    canvas.save(output_path)
    return output_path
