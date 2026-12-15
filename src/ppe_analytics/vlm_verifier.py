"""Мультимодальная верификация инцидентов и генерация привязанных описаний (Qwen3-VL)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image

from ppe_analytics.config import VLMSettings
from ppe_analytics.schemas import (
    BBox,
    BindingResult,
    PersonPose,
    PPEClass,
    VLMGroundingRef,
    VLMIncidentReport,
    WearStatus,
)

PPE_RU_NAMES: Dict[str, str] = {
    "helmet": "защитная каска",
    "vest": "сигнальный жилет",
    "gloves": "защитные перчатки",
    "goggles": "защитные очки",
}

STATUS_RU_NAMES: Dict[str, str] = {
    "worn": "надето",
    "missing": "отсутствует",
    "held_in_hand": "удерживается в руке (не надето)",
    "nearby": "находится рядом (не надето)",
    "unknown": "перекрыто / не определено",
}


def _resize_max_side(img: Image.Image, max_side: int) -> Image.Image:
    w, h = img.size
    longest = max(w, h)
    if longest <= max_side or max_side <= 0:
        return img
    scale = max_side / float(longest)
    return img.resize(
        (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
        Image.Resampling.LANCZOS,
    )


def build_som_collage(
    frame_bgr: np.ndarray,
    person: PersonPose,
    danger_zone_px: Optional[np.ndarray],
    bindings: Sequence[BindingResult],
    max_side: int = 768,
) -> Tuple[Image.Image, Dict[str, Any]]:
    """Строит коллаж Set-of-Mark: общий кадр с зоной и крупный кроп рабочего с метками."""
    img_h, img_w = frame_bgr.shape[:2]

    # 1. Левая панель: общий кадр + опасная зона + целевой рабочий
    scene_vis = frame_bgr.copy()
    if danger_zone_px is not None and len(danger_zone_px) >= 3:
        cv2.polylines(scene_vis, [danger_zone_px.reshape(-1, 1, 2)], True, (0, 215, 0), 2)

    wx1, wy1, wx2, wy2 = person.bbox.clip(img_w, img_h).to_int_xyxy()
    cv2.rectangle(scene_vis, (wx1, wy1), (wx2, wy2), (0, 60, 255), 3)
    cv2.putText(
        scene_vis,
        f"ID#{person.track_id}",
        (wx1, max(20, wy1 - 8)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (0, 220, 255),
        2,
        cv2.LINE_AA,
    )

    # 2. Правая панель: крупный кроп рабочего с Set-of-Mark метками [1], [2], ...
    pad_x = max(16, int(round(0.20 * person.bbox.width)))
    pad_y = max(16, int(round(0.18 * person.bbox.height)))
    cx1 = max(0, wx1 - pad_x)
    cy1 = max(0, wy1 - pad_y)
    cx2 = min(img_w, wx2 + pad_x)
    cy2 = min(img_h, wy2 + pad_y)
    crop_vis = frame_bgr[cy1:cy2, cx1:cx2].copy()

    marks: List[Dict[str, Any]] = []
    for idx, b in enumerate(bindings, start=1):
        ref_box = b.matched_detection.bbox if b.matched_detection is not None else b.zone_bbox
        if ref_box is None:
            continue
        clipped = ref_box.clip(img_w, img_h)
        rx1, ry1, rx2, ry2 = clipped.to_int_xyxy()
        lx1, ly1 = max(0, rx1 - cx1), max(0, ry1 - cy1)
        lx2, ly2 = max(lx1 + 1, rx2 - cx1), max(ly1 + 1, ry2 - cy1)

        color = (0, 200, 0) if b.status == WearStatus.WORN else (0, 60, 255)
        if b.status == WearStatus.UNKNOWN:
            color = (0, 180, 255)
        cv2.rectangle(crop_vis, (lx1, ly1), (lx2, ly2), color, 2)
        tag = f"[{idx}] {b.ppe_type.value}:{b.status.value}"
        cv2.putText(
            crop_vis,
            tag,
            (lx1, max(16, ly1 - 4)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.48,
            color,
            1,
            cv2.LINE_AA,
        )
        marks.append(
            {
                "mark_id": idx,
                "ppe_type": b.ppe_type.value,
                "status": b.status.value,
                "frame_bbox_xyxy": [rx1, ry1, rx2, ry2],
            }
        )

    # Приводим обе панели к единой высоте перед склейкой
    target_h = 440
    scene_scale = target_h / float(max(1, scene_vis.shape[0]))
    scene_w = max(1, int(round(scene_vis.shape[1] * scene_scale)))
    scene_panel = cv2.resize(scene_vis, (scene_w, target_h), interpolation=cv2.INTER_AREA)

    crop_scale = target_h / float(max(1, crop_vis.shape[0]))
    crop_w = max(1, int(round(crop_vis.shape[1] * crop_scale)))
    crop_panel = cv2.resize(crop_vis, (crop_w, target_h), interpolation=cv2.INTER_AREA)

    sep = np.full((target_h, 6, 3), 240, dtype=np.uint8)
    collage_bgr = np.hstack([scene_panel, sep, crop_panel])
    collage_rgb = cv2.cvtColor(collage_bgr, cv2.COLOR_BGR2RGB)
    pil_img = _resize_max_side(Image.fromarray(collage_rgb), max_side=max_side)

    meta: Dict[str, Any] = {
        "track_id": person.track_id,
        "worker_bbox_xyxy": [wx1, wy1, wx2, wy2],
        "crop_bbox_xyxy": [cx1, cy1, cx2, cy2],
        "marks": marks,
        "collage_size": list(pil_img.size),
    }
    return pil_img, meta


def build_vlm_prompt(
    person: PersonPose,
    bindings: Sequence[BindingResult],
    duration_sec: float,
    timestamp_sec: float,
) -> str:
    """Формирует строгий мультимодальный промпт для верификации и привязки к изображению."""
    telemetry_lines = []
    for idx, b in enumerate(bindings, start=1):
        box = b.matched_detection.bbox if b.matched_detection is not None else (b.zone_bbox or person.bbox)
        x1, y1, x2, y2 = box.to_int_xyxy()
        telemetry_lines.append(
            f"- Mark [{idx}] {b.ppe_type.value}: CV_status={b.status.value} "
            f"(reason={b.reason}, conf={b.confidence:.2f}, frame_bbox=[{x1},{y1},{x2},{y2}])"
        )
    telemetry_block = "\n".join(telemetry_lines)
    wx1, wy1, wx2, wy2 = person.bbox.to_int_xyxy()

    return (
        "You are an industrial safety Vision-Language Auditor inspecting a Set-of-Mark collage.\n"
        "LEFT panel: full construction scene with green danger zone and red box around worker "
        f"ID#{person.track_id} at frame_bbox=[{wx1},{wy1},{wx2},{wy2}].\n"
        "RIGHT panel: zoomed crop of the worker with numbered markers [1..N].\n"
        f"Event telemetry at t={timestamp_sec:.1f}s (missing duration={duration_sec:.1f}s):\n"
        f"{telemetry_block}\n\n"
        "Task:\n"
        "1. Carefully verify whether flagged missing/held-in-hand PPE is genuinely NOT properly worn on the body.\n"
        "2. Reject false positives if the helmet/vest/gloves/goggles are actually worn or fully occluded.\n"
        "3. Return ONLY a valid JSON object (no markdown outside JSON) with schema:\n"
        "{\n"
        '  "confirmed_violation": true or false,\n'
        '  "ppe_assessment": {"helmet": "worn|missing|held_in_hand|occluded", "vest": "...", "gloves": "...", "goggles": "..."},\n'
        '  "grounding_refs": [{"ppe_type": "helmet", "status": "missing", "bbox_xyxy": [x1, y1, x2, y2], "note": "short explanation"}],\n'
        '  "incident_report_ru": "Краткая техническая расшифровка на русском языке (2-3 предложения) с указанием ID рабочего, зоны, конкретных нарушений СИЗ и визуальной привязки к части тела/координатам."\n'
        "}"
    )


def _extract_json_block(raw_text: str) -> Optional[Dict[str, Any]]:
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        candidate = cleaned[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return None
    return None


def _default_ru_report(
    worker_bbox: BBox,
    bindings: Sequence[BindingResult],
    confirmed: bool,
) -> str:
    wx1, wy1, wx2, wy2 = worker_bbox.to_int_xyxy()
    track_id = bindings[0].track_id if bindings else 0
    bad = [b for b in bindings if b.status in {WearStatus.MISSING, WearStatus.HELD_IN_HAND, WearStatus.NEARBY}]
    if not confirmed or not bad:
        return (
            f"Рабочий ID#{track_id} (область [{wx1}, {wy1}, {wx2}, {wy2}]): "
            "при мультимодальной проверке нарушение не подтверждено, экипировка соответствует требованиям."
        )
    parts = []
    for b in bad:
        ru_name = PPE_RU_NAMES.get(b.ppe_type.value, b.ppe_type.value)
        ru_status = STATUS_RU_NAMES.get(b.status.value, b.status.value)
        parts.append(f"{ru_name} ({ru_status})")
    return (
        f"Рабочий ID#{track_id} в опасной зоне (координаты [{wx1}, {wy1}, {wx2}, {wy2}]): "
        f"подтверждено нарушение применения СИЗ - {', '.join(parts)}."
    )


def parse_vlm_json_response(
    raw_text: str,
    worker_bbox: BBox,
    bindings: Sequence[BindingResult],
    latency_sec: float = 0.0,
    model_name: str = "",
) -> VLMIncidentReport:
    """Разбирает ответ VLM в строгую схему VLMIncidentReport с защитой от невалидного JSON."""
    payload = _extract_json_block(raw_text)
    if payload is None:
        fallback_confirmed = any(
            b.status in {WearStatus.MISSING, WearStatus.HELD_IN_HAND, WearStatus.NEARBY}
            for b in bindings
        )
        assessment = {b.ppe_type.value: b.status.value for b in bindings}
        refs = [
            VLMGroundingRef(
                ppe_type=b.ppe_type.value,
                status=b.status.value,
                bbox_xyxy=list((b.matched_detection.bbox if b.matched_detection else (b.zone_bbox or worker_bbox)).to_int_xyxy()),
                note=b.reason,
            )
            for b in bindings
        ]
        cleaned_text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()
        report_ru = cleaned_text if len(cleaned_text) >= 15 else _default_ru_report(worker_bbox, bindings, fallback_confirmed)
        return VLMIncidentReport(
            confirmed_violation=fallback_confirmed,
            ppe_assessment=assessment,
            grounding_refs=refs,
            incident_report_ru=report_ru,
            latency_sec=round(latency_sec, 3),
            model_name=model_name,
        )

    confirmed = bool(payload.get("confirmed_violation", True))
    raw_assess = payload.get("ppe_assessment")
    assessment: Dict[str, str] = {}
    if isinstance(raw_assess, dict):
        assessment = {str(k): str(v) for k, v in raw_assess.items()}
    else:
        assessment = {b.ppe_type.value: b.status.value for b in bindings}

    refs: List[VLMGroundingRef] = []
    raw_refs = payload.get("grounding_refs")
    if isinstance(raw_refs, list):
        for item in raw_refs:
            if not isinstance(item, dict):
                continue
            raw_box = item.get("bbox_xyxy") or []
            box_ints: List[int] = []
            if isinstance(raw_box, (list, tuple)) and len(raw_box) == 4:
                try:
                    box_ints = [int(round(float(v))) for v in raw_box]
                except Exception:
                    box_ints = []
            refs.append(
                VLMGroundingRef(
                    ppe_type=str(item.get("ppe_type", "unknown")),
                    status=str(item.get("status", "unknown")),
                    bbox_xyxy=box_ints,
                    note=str(item.get("note", "")),
                )
            )

    report_ru = str(payload.get("incident_report_ru") or "").strip()
    if not report_ru:
        report_ru = _default_ru_report(worker_bbox, bindings, confirmed)

    return VLMIncidentReport(
        confirmed_violation=confirmed,
        ppe_assessment=assessment,
        grounding_refs=refs,
        incident_report_ru=report_ru,
        latency_sec=round(latency_sec, 3),
        model_name=model_name,
    )


class MockVLMVerifier:
    """Детерминированный мок-верификатор VLM для локальных тестов без GPU."""

    def __init__(self, model_name: str = "mock-qwen3-vl", force_confirm: Optional[bool] = None) -> None:
        self.model_name = model_name
        self.force_confirm = force_confirm

    def verify_with_collage(
        self,
        frame_bgr: np.ndarray,
        person: PersonPose,
        danger_zone_px: Optional[np.ndarray],
        bindings: Sequence[BindingResult],
        duration_sec: float,
        timestamp_sec: float,
    ) -> Tuple[VLMIncidentReport, Image.Image, Dict[str, Any]]:
        collage, meta = build_som_collage(frame_bgr, person, danger_zone_px, bindings)
        has_violation = any(
            b.status in {WearStatus.MISSING, WearStatus.HELD_IN_HAND, WearStatus.NEARBY}
            for b in bindings
        )
        confirmed = has_violation if self.force_confirm is None else self.force_confirm

        refs = [
            VLMGroundingRef(
                ppe_type=b.ppe_type.value,
                status=b.status.value,
                bbox_xyxy=list((b.matched_detection.bbox if b.matched_detection else (b.zone_bbox or person.bbox)).to_int_xyxy()),
                note=b.reason,
            )
            for b in bindings
        ]
        report = VLMIncidentReport(
            confirmed_violation=confirmed,
            ppe_assessment={b.ppe_type.value: b.status.value for b in bindings},
            grounding_refs=refs,
            incident_report_ru=_default_ru_report(person.bbox, bindings, confirmed),
            latency_sec=0.01,
            model_name=self.model_name,
        )
        return report, collage, meta

    def verify_incident(
        self,
        frame_bgr: np.ndarray,
        person: PersonPose,
        danger_zone_px: Optional[np.ndarray],
        bindings: Sequence[BindingResult],
        duration_sec: float,
        timestamp_sec: float,
    ) -> VLMIncidentReport:
        report, _, _ = self.verify_with_collage(
            frame_bgr, person, danger_zone_px, bindings, duration_sec, timestamp_sec
        )
        return report


class QwenVLVerifier:
    """Мультимодальный верификатор на базе Qwen3-VL (или Qwen2.5-VL как резерв)."""

    def __init__(self, cfg: VLMSettings) -> None:
        self.cfg = cfg
        self._model = None
        self._processor = None
        self.loaded_model_id: str = ""

    def _load_candidate(self, model_id: str) -> None:
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor, BitsAndBytesConfig

        kwargs: Dict[str, Any] = {"device_map": "auto"}
        if self.cfg.quantization == "4bit":
            kwargs["quantization_config"] = BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_use_double_quant=True,
                bnb_4bit_compute_dtype=torch.float16,
            )
        else:
            kwargs["torch_dtype"] = torch.float16

        self._processor = AutoProcessor.from_pretrained(model_id)
        self._model = AutoModelForImageTextToText.from_pretrained(model_id, **kwargs)
        self._model.eval()
        self.loaded_model_id = model_id

    def _ensure_loaded(self) -> None:
        if self._model is not None and self._processor is not None:
            return
        candidates = [self.cfg.model_id]
        if self.cfg.fallback_model_id and self.cfg.fallback_model_id not in candidates:
            candidates.append(self.cfg.fallback_model_id)
        if "Qwen/Qwen2.5-VL-3B-Instruct" not in candidates:
            candidates.append("Qwen/Qwen2.5-VL-3B-Instruct")

        last_err: Optional[Exception] = None
        for cand in candidates:
            try:
                self._load_candidate(cand)
                return
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"Failed to load any Qwen-VL model ({candidates}): {last_err}")

    def verify_with_collage(
        self,
        frame_bgr: np.ndarray,
        person: PersonPose,
        danger_zone_px: Optional[np.ndarray],
        bindings: Sequence[BindingResult],
        duration_sec: float,
        timestamp_sec: float,
    ) -> Tuple[VLMIncidentReport, Image.Image, Dict[str, Any]]:
        import torch

        self._ensure_loaded()
        collage, meta = build_som_collage(
            frame_bgr, person, danger_zone_px, bindings, max_side=self.cfg.max_image_side
        )
        prompt = build_vlm_prompt(person, bindings, duration_sec, timestamp_sec)

        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image", "image": collage},
                    {"type": "text", "text": prompt},
                ],
            }
        ]

        t0 = time.perf_counter()
        text_input = self._processor.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
        try:
            from qwen_vl_utils import process_vision_info

            image_inputs, video_inputs = process_vision_info(messages)
            inputs = self._processor(
                text=[text_input],
                images=image_inputs,
                videos=video_inputs,
                padding=True,
                return_tensors="pt",
            )
        except Exception:
            inputs = self._processor(
                text=[text_input],
                images=[collage],
                padding=True,
                return_tensors="pt",
            )

        inputs = inputs.to(self._model.device)
        with torch.inference_mode():
            generated_ids = self._model.generate(
                **inputs,
                max_new_tokens=self.cfg.max_new_tokens,
                do_sample=self.cfg.temperature > 0.0,
                temperature=max(0.01, self.cfg.temperature) if self.cfg.temperature > 0.0 else None,
            )

        trimmed = [
            out_ids[len(in_ids) :]
            for in_ids, out_ids in zip(inputs.input_ids, generated_ids)
        ]
        raw_text = self._processor.batch_decode(
            trimmed, skip_special_tokens=True, clean_up_tokenization_spaces=False
        )[0]
        latency = time.perf_counter() - t0

        report = parse_vlm_json_response(
            raw_text=raw_text,
            worker_bbox=person.bbox,
            bindings=bindings,
            latency_sec=latency,
            model_name=self.loaded_model_id,
        )
        return report, collage, meta

    def verify_incident(
        self,
        frame_bgr: np.ndarray,
        person: PersonPose,
        danger_zone_px: Optional[np.ndarray],
        bindings: Sequence[BindingResult],
        duration_sec: float,
        timestamp_sec: float,
    ) -> VLMIncidentReport:
        report, _, _ = self.verify_with_collage(
            frame_bgr, person, danger_zone_px, bindings, duration_sec, timestamp_sec
        )
        return report
