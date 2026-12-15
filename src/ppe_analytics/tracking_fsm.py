"""Проверка полигона опасной зоны и конечный автомат (FSM) с временным гистерезисом."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

import cv2
import numpy as np

from ppe_analytics.config import TrackingFSMSettings
from ppe_analytics.schemas import BindingResult, FSMState, PPEClass, WearStatus


def normalized_polygon_to_pixels(
    poly_norm: Sequence[Tuple[float, float]],
    img_w: int,
    img_h: int,
) -> np.ndarray:
    """Переводит нормированный полигон опасной зоны [0..1] в пиксельные координаты."""
    pts = [
        [int(round(px * img_w)), int(round(py * img_h))]
        for px, py in poly_norm
    ]
    return np.asarray(pts, dtype=np.int32)


def point_in_polygon(point: Tuple[float, float], polygon_px: np.ndarray) -> bool:
    """Проверяет, находится ли точка опоры рабочего внутри (или на границе) опасной зоны."""
    if polygon_px is None or len(polygon_px) < 3:
        return True
    res = cv2.pointPolygonTest(
        polygon_px.astype(np.float32),
        (float(point[0]), float(point[1])),
        False,
    )
    return res >= 0.0


@dataclass
class _SlotTracker:
    """Временное состояние пары (track_id, ppe_type)."""

    state: FSMState = FSMState.COMPLIANT
    missing_accum_sec: float = 0.0
    compliant_accum_sec: float = 0.0
    occlusion_accum_sec: float = 0.0
    last_seen_ts: float = 0.0
    last_vlm_ts: float = -1e9


class TemporalViolationFSM:
    """Конечный автомат с временным гистерезисом и защитой от окклюзий (UNKNOWN)."""

    def __init__(
        self,
        cfg: TrackingFSMSettings,
        vlm_cooldown_seconds: float = 15.0,
    ) -> None:
        self.cfg = cfg
        self.vlm_cooldown_seconds = vlm_cooldown_seconds
        self._slots: Dict[Tuple[int, PPEClass], _SlotTracker] = {}
        self.flicker_count: int = 0

    def get_state(self, track_id: int, ppe_type: PPEClass) -> FSMState:
        slot = self._slots.get((track_id, ppe_type))
        return slot.state if slot is not None else FSMState.COMPLIANT

    def get_missing_duration(self, track_id: int, ppe_type: PPEClass) -> float:
        slot = self._slots.get((track_id, ppe_type))
        return slot.missing_accum_sec if slot is not None else 0.0

    def update(
        self,
        track_id: int,
        in_danger_zone: bool,
        bindings: Sequence[BindingResult],
        timestamp_sec: float,
        dt: float,
    ) -> Tuple[Dict[PPEClass, FSMState], List[PPEClass]]:
        """Обновляет состояния по всем СИЗ рабочего и возвращает список триггеров VLM."""
        states: Dict[PPEClass, FSMState] = {}
        vlm_triggers: List[PPEClass] = []
        step_dt = max(0.0, float(dt))

        for binding in bindings:
            key = (track_id, binding.ppe_type)
            slot = self._slots.setdefault(key, _SlotTracker(last_seen_ts=timestamp_sec))
            prev_state = slot.state
            slot.last_seen_ts = timestamp_sec

            if not in_danger_zone:
                slot.missing_accum_sec = 0.0
                slot.compliant_accum_sec = 0.0
                slot.occlusion_accum_sec = 0.0
                slot.state = FSMState.COMPLIANT
                states[binding.ppe_type] = slot.state
                if prev_state != slot.state:
                    self.flicker_count += 1
                continue

            if binding.status == WearStatus.UNKNOWN:
                # При перекрытии/повороте головы таймер нарушения ставится на паузу
                slot.occlusion_accum_sec += step_dt
                states[binding.ppe_type] = slot.state
                continue

            if binding.status == WearStatus.WORN:
                slot.occlusion_accum_sec = 0.0
                slot.compliant_accum_sec += step_dt
                if slot.state == FSMState.COMPLIANT:
                    slot.missing_accum_sec = 0.0
                elif slot.compliant_accum_sec >= self.cfg.clear_seconds:
                    slot.state = FSMState.COMPLIANT
                    slot.missing_accum_sec = 0.0
                states[binding.ppe_type] = slot.state
                if prev_state != slot.state:
                    self.flicker_count += 1
                continue

            # MISSING / HELD_IN_HAND / NEARBY
            slot.compliant_accum_sec = 0.0
            slot.occlusion_accum_sec = 0.0
            slot.missing_accum_sec += step_dt

            if slot.state == FSMState.COMPLIANT:
                slot.state = FSMState.SUSPECTED

            if (
                slot.state == FSMState.SUSPECTED
                and slot.missing_accum_sec >= self.cfg.confirm_seconds
            ):
                if (timestamp_sec - slot.last_vlm_ts) >= self.vlm_cooldown_seconds:
                    slot.state = FSMState.PENDING_VLM
                    vlm_triggers.append(binding.ppe_type)
                else:
                    slot.state = FSMState.VIOLATION_CONFIRMED

            if prev_state != slot.state:
                self.flicker_count += 1
            states[binding.ppe_type] = slot.state

        return states, vlm_triggers

    def apply_vlm_verdict(
        self,
        track_id: int,
        ppe_types: Sequence[PPEClass],
        confirmed: bool,
        timestamp_sec: float,
    ) -> None:
        """Фиксирует решение мультимодальной модели VLM (подтвердить или отсеять как FP)."""
        for ppe_type in ppe_types:
            slot = self._slots.setdefault((track_id, ppe_type), _SlotTracker(last_seen_ts=timestamp_sec))
            prev_state = slot.state
            slot.last_vlm_ts = timestamp_sec
            if confirmed:
                slot.state = FSMState.VIOLATION_CONFIRMED
            else:
                slot.state = FSMState.COMPLIANT
                slot.missing_accum_sec = 0.0
                slot.compliant_accum_sec = 0.0
            if prev_state != slot.state:
                self.flicker_count += 1

    def prune_stale_tracks(self, current_ts: float, max_age_sec: float = 30.0) -> int:
        """Удаляет устаревшие треки, вышедшие из кадра дольше чем на max_age_sec."""
        stale_keys = [
            key
            for key, slot in self._slots.items()
            if (current_ts - slot.last_seen_ts) > max_age_sec
        ]
        for key in stale_keys:
            del self._slots[key]
        return len(stale_keys)
