"""Юнит-тесты опасной зоны и конечного автомата (FSM) с временным гистерезисом."""

from __future__ import annotations

import pytest

from ppe_analytics.config import TrackingFSMSettings
from ppe_analytics.schemas import BindingResult, FSMState, PPEClass, WearStatus
from ppe_analytics.tracking_fsm import (
    TemporalViolationFSM,
    normalized_polygon_to_pixels,
    point_in_polygon,
)


def _binding(ppe_type: PPEClass, status: WearStatus, track_id: int = 1) -> BindingResult:
    return BindingResult(track_id=track_id, ppe_type=ppe_type, status=status, confidence=0.8)


def test_danger_zone_polygon_check() -> None:
    poly = normalized_polygon_to_pixels([(0.2, 0.2), (0.8, 0.2), (0.8, 0.9), (0.2, 0.9)], 1000, 1000)
    assert point_in_polygon((500.0, 500.0), poly)
    assert not point_in_polygon((100.0, 500.0), poly)
    assert not point_in_polygon((500.0, 100.0), poly)


def test_fsm_suppresses_short_flicker_and_confirms_sustained_violation() -> None:
    cfg = TrackingFSMSettings(confirm_seconds=2.0, clear_seconds=1.5, occlusion_grace_seconds=1.5)
    fsm = TemporalViolationFSM(cfg, vlm_cooldown_seconds=10.0)
    dt = 0.5

    # Кратковременный пропуск на 1 секунду (< confirm_seconds=2.0), затем возврат WORN
    states, triggers = fsm.update(1, True, [_binding(PPEClass.HELMET, WearStatus.MISSING)], 0.5, dt)
    assert states[PPEClass.HELMET] == FSMState.SUSPECTED
    assert triggers == []

    states, triggers = fsm.update(1, True, [_binding(PPEClass.HELMET, WearStatus.MISSING)], 1.0, dt)
    assert states[PPEClass.HELMET] == FSMState.SUSPECTED
    assert triggers == []

    # 3 шага по 0.5с с надетой каской очищают SUSPECTED -> COMPLIANT без единой тревоги
    for ts in (1.5, 2.0, 2.5):
        states, triggers = fsm.update(1, True, [_binding(PPEClass.HELMET, WearStatus.WORN)], ts, dt)
        assert triggers == []
    assert states[PPEClass.HELMET] == FSMState.COMPLIANT

    # Устойчивое отсутствие >= 2.0 сек вызывает PENDING_VLM
    for ts in (3.0, 3.5, 4.0, 4.5):
        states, triggers = fsm.update(1, True, [_binding(PPEClass.HELMET, WearStatus.MISSING)], ts, dt)
    assert states[PPEClass.HELMET] == FSMState.PENDING_VLM
    assert triggers == [PPEClass.HELMET]

    # VLM подтверждает нарушение -> VIOLATION_CONFIRMED
    fsm.apply_vlm_verdict(1, [PPEClass.HELMET], confirmed=True, timestamp_sec=4.5)
    assert fsm.get_state(1, PPEClass.HELMET) == FSMState.VIOLATION_CONFIRMED


def test_fsm_pauses_timer_on_occlusion_and_respects_vlm_rejection_and_zone() -> None:
    cfg = TrackingFSMSettings(confirm_seconds=2.0, clear_seconds=1.0, occlusion_grace_seconds=1.5)
    fsm = TemporalViolationFSM(cfg, vlm_cooldown_seconds=10.0)
    dt = 0.5

    # 1.5с отсутствия, затем на 2 секунды человек перекрывается балкой (UNKNOWN)
    for ts in (0.5, 1.0, 1.5):
        fsm.update(7, True, [_binding(PPEClass.VEST, WearStatus.MISSING, track_id=7)], ts, dt)
    assert fsm.get_missing_duration(7, PPEClass.VEST) == pytest.approx(1.5)

    for ts in (2.0, 2.5, 3.0, 3.5):
        states, triggers = fsm.update(7, True, [_binding(PPEClass.VEST, WearStatus.UNKNOWN, track_id=7)], ts, dt)
        assert triggers == []
        assert states[PPEClass.VEST] == FSMState.SUSPECTED
    assert fsm.get_missing_duration(7, PPEClass.VEST) == pytest.approx(1.5)

    # Следующий пропуск доводит до 2.0с -> PENDING_VLM
    states, triggers = fsm.update(7, True, [_binding(PPEClass.VEST, WearStatus.MISSING, track_id=7)], 4.0, dt)
    assert triggers == [PPEClass.VEST]

    # VLM отклонила тревогу как ложное срабатывание -> сброс в COMPLIANT
    fsm.apply_vlm_verdict(7, [PPEClass.VEST], confirmed=False, timestamp_sec=4.0)
    assert fsm.get_state(7, PPEClass.VEST) == FSMState.COMPLIANT
    assert fsm.get_missing_duration(7, PPEClass.VEST) == pytest.approx(0.0)

    # Вне опасной зоны нарушения не накапливаются
    states, triggers = fsm.update(7, False, [_binding(PPEClass.VEST, WearStatus.MISSING, track_id=7)], 4.5, dt)
    assert states[PPEClass.VEST] == FSMState.COMPLIANT
    assert triggers == []
