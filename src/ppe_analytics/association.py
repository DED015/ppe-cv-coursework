"""Геометрическая привязка СИЗ к частям тела человека ('надето vs в руке / рядом / окклюзия')."""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

from ppe_analytics.config import AssociationSettings
from ppe_analytics.schemas import (
    AnatomicalROI,
    BBox,
    BindingResult,
    PersonPose,
    PPEClass,
    PPEDetection,
    WearStatus,
)


def _dist(p1: Tuple[float, float], p2: Tuple[float, float]) -> float:
    return math.hypot(p1[0] - p2[0], p1[1] - p2[1])


def _expand_person_search_bbox(person_bbox: BBox, margin_ratio: float = 0.35) -> BBox:
    mw = person_bbox.width * margin_ratio
    mh = person_bbox.height * margin_ratio
    return BBox(
        x1=person_bbox.x1 - mw,
        y1=person_bbox.y1 - mh,
        x2=person_bbox.x2 + mw,
        y2=person_bbox.y2 + mh,
    )


def _bind_helmet(
    person: PersonPose,
    rois: Dict[str, AnatomicalROI],
    helmet_dets: Sequence[PPEDetection],
    cfg: AssociationSettings,
) -> BindingResult:
    head_roi = rois.get("head")
    eyes_roi = rois.get("eyes")
    if head_roi is None or not head_roi.visible:
        return BindingResult(
            track_id=person.track_id,
            ppe_type=PPEClass.HELMET,
            status=WearStatus.UNKNOWN,
            zone_bbox=head_roi.bbox if head_roi else None,
            reason="head_occluded",
            confidence=0.0,
        )

    search_box = _expand_person_search_bbox(person.bbox, margin_ratio=0.35)
    candidates = [
        d for d in helmet_dets
        if d.bbox.intersection_area(search_box) > 0.0 or head_roi.bbox.intersection_area(d.bbox) > 0.0
    ]
    if not candidates:
        return BindingResult(
            track_id=person.track_id,
            ppe_type=PPEClass.HELMET,
            status=WearStatus.MISSING,
            zone_bbox=head_roi.bbox,
            reason="helmet_missing",
            confidence=0.0,
        )

    # Определяем линию глаз для отсечения каски, находящейся ниже головы (на уровне груди/пояса)
    eye_kps = [
        person.keypoints[name]
        for name in ("left_eye", "right_eye", "nose")
        if name in person.keypoints and person.keypoints[name].conf >= 0.35
    ]
    if eye_kps:
        eye_y = sum(kp.y for kp in eye_kps) / len(eye_kps)
    elif eyes_roi is not None and eyes_roi.visible:
        eye_y = eyes_roi.bbox.center[1]
    else:
        eye_y = head_roi.bbox.y1 + 0.65 * head_roi.bbox.height

    eye_limit_y = eye_y + cfg.helmet_eye_margin_ratio * max(1.0, head_roi.bbox.height)
    head_center = head_roi.bbox.center

    visible_wrist_points: List[Tuple[float, float]] = []
    for wrist_name, hand_name in (("left_wrist", "left_hand"), ("right_wrist", "right_hand")):
        wrist_kp = person.keypoints.get(wrist_name)
        if wrist_kp is not None and wrist_kp.conf >= 0.35:
            visible_wrist_points.append((wrist_kp.x, wrist_kp.y))
        elif hand_name in rois and rois[hand_name].visible:
            visible_wrist_points.append(rois[hand_name].bbox.center)

    hand_rois = [
        rois[hname]
        for hname in ("left_hand", "right_hand")
        if hname in rois and rois[hname].visible
    ]

    worn_candidates: List[PPEDetection] = []
    held_candidates: List[PPEDetection] = []

    for det in candidates:
        ioa_head = det.bbox.ioa(head_roi.bbox)
        above_eye_line = det.bbox.center[1] <= eye_limit_y
        d_head = _dist(det.bbox.center, head_center)
        d_wrist = (
            min(_dist(det.bbox.center, wp) for wp in visible_wrist_points)
            if visible_wrist_points
            else float("inf")
        )
        overlaps_hand = any(det.bbox.ioa(hr.bbox) >= 0.25 or hr.bbox.ioa(det.bbox) >= 0.25 for hr in hand_rois)
        hand_reach_px = max(1.5 * head_roi.bbox.height, 0.22 * person.bbox.height)

        if ioa_head >= cfg.helmet_head_ioa_min and above_eye_line:
            worn_candidates.append(det)
        elif (
            ioa_head < cfg.helmet_head_ioa_min
            and (
                overlaps_hand
                or (
                    d_wrist <= hand_reach_px
                    and d_wrist < cfg.helmet_hand_reject_ratio * max(1.0, d_head)
                )
            )
        ):
            held_candidates.append(det)

    if worn_candidates:
        best = max(worn_candidates, key=lambda d: d.conf)
        return BindingResult(
            track_id=person.track_id,
            ppe_type=PPEClass.HELMET,
            status=WearStatus.WORN,
            matched_detection=best,
            zone_bbox=head_roi.bbox,
            reason="helmet_on_head",
            confidence=best.conf,
        )

    if held_candidates:
        best_held = max(held_candidates, key=lambda d: d.conf)
        return BindingResult(
            track_id=person.track_id,
            ppe_type=PPEClass.HELMET,
            status=WearStatus.HELD_IN_HAND,
            matched_detection=best_held,
            zone_bbox=head_roi.bbox,
            reason="helmet_detected_near_hand_not_head",
            confidence=best_held.conf,
        )

    best_nearby = max(candidates, key=lambda d: d.conf)
    return BindingResult(
        track_id=person.track_id,
        ppe_type=PPEClass.HELMET,
        status=WearStatus.NEARBY,
        matched_detection=best_nearby,
        zone_bbox=head_roi.bbox,
        reason="helmet_missing_on_head_nearby_present",
        confidence=best_nearby.conf,
    )


def _bind_zone_overlap(
    person: PersonPose,
    ppe_type: PPEClass,
    zone_roi: Optional[AnatomicalROI],
    dets: Sequence[PPEDetection],
    ioa_min: float,
    alt_zone_ioa_min: float,
    occluded_reason: str,
    worn_reason: str,
    missing_reason: str,
) -> BindingResult:
    if zone_roi is None or not zone_roi.visible:
        return BindingResult(
            track_id=person.track_id,
            ppe_type=ppe_type,
            status=WearStatus.UNKNOWN,
            zone_bbox=zone_roi.bbox if zone_roi else None,
            reason=occluded_reason,
            confidence=0.0,
        )

    matched = [
        d for d in dets
        if d.bbox.ioa(zone_roi.bbox) >= ioa_min or zone_roi.bbox.ioa(d.bbox) >= alt_zone_ioa_min
    ]
    if matched:
        best = max(matched, key=lambda d: d.conf)
        return BindingResult(
            track_id=person.track_id,
            ppe_type=ppe_type,
            status=WearStatus.WORN,
            matched_detection=best,
            zone_bbox=zone_roi.bbox,
            reason=worn_reason,
            confidence=best.conf,
        )

    return BindingResult(
        track_id=person.track_id,
        ppe_type=ppe_type,
        status=WearStatus.MISSING,
        zone_bbox=zone_roi.bbox,
        reason=missing_reason,
        confidence=0.0,
    )


def _bind_gloves(
    person: PersonPose,
    rois: Dict[str, AnatomicalROI],
    glove_dets: Sequence[PPEDetection],
    cfg: AssociationSettings,
) -> BindingResult:
    visible_hands: List[Tuple[str, AnatomicalROI]] = []
    for side_key in ("left_hand", "right_hand"):
        roi = rois.get(side_key)
        if roi is not None and roi.visible:
            visible_hands.append((side_key, roi))

    if not visible_hands:
        return BindingResult(
            track_id=person.track_id,
            ppe_type=PPEClass.GLOVES,
            status=WearStatus.UNKNOWN,
            zone_bbox=None,
            reason="hands_occluded",
            confidence=0.0,
        )

    matched_dets: List[PPEDetection] = []
    missing_sides: List[str] = []

    for side_key, hand_roi in visible_hands:
        hand_matches = [
            d for d in glove_dets
            if d.bbox.ioa(hand_roi.bbox) >= cfg.gloves_hand_ioa_min
            or hand_roi.bbox.ioa(d.bbox) >= cfg.gloves_hand_ioa_min
        ]
        if hand_matches:
            matched_dets.append(max(hand_matches, key=lambda d: d.conf))
        else:
            missing_sides.append(side_key)

    if not missing_sides and matched_dets:
        best = max(matched_dets, key=lambda d: d.conf)
        return BindingResult(
            track_id=person.track_id,
            ppe_type=PPEClass.GLOVES,
            status=WearStatus.WORN,
            matched_detection=best,
            zone_bbox=visible_hands[0][1].bbox,
            reason="gloves_on_visible_hands",
            confidence=min(d.conf for d in matched_dets),
        )

    return BindingResult(
        track_id=person.track_id,
        ppe_type=PPEClass.GLOVES,
        status=WearStatus.MISSING,
        matched_detection=matched_dets[0] if matched_dets else None,
        zone_bbox=visible_hands[0][1].bbox,
        reason=f"gloves_missing_on_{'_and_'.join(missing_sides)}",
        confidence=0.0,
    )


def bind_ppe_to_person(
    person: PersonPose,
    rois: Dict[str, AnatomicalROI],
    detections: Sequence[PPEDetection],
    cfg: AssociationSettings,
    required_ppe: Sequence[PPEClass] = (
        PPEClass.HELMET,
        PPEClass.VEST,
        PPEClass.GLOVES,
        PPEClass.GOGGLES,
    ),
) -> List[BindingResult]:
    """Привязывает обнаруженные СИЗ к конкретному рабочему с проверкой геометрии тела."""
    by_cls: Dict[PPEClass, List[PPEDetection]] = {cls_val: [] for cls_val in PPEClass}
    for det in detections:
        by_cls[det.cls_name].append(det)

    results: List[BindingResult] = []
    for ppe_type in required_ppe:
        if ppe_type == PPEClass.HELMET:
            results.append(_bind_helmet(person, rois, by_cls[PPEClass.HELMET], cfg))
        elif ppe_type == PPEClass.GOGGLES:
            results.append(
                _bind_zone_overlap(
                    person=person,
                    ppe_type=PPEClass.GOGGLES,
                    zone_roi=rois.get("eyes"),
                    dets=by_cls[PPEClass.GOGGLES],
                    ioa_min=cfg.goggles_eye_ioa_min,
                    alt_zone_ioa_min=0.10,
                    occluded_reason="face_occluded",
                    worn_reason="goggles_on_eyes",
                    missing_reason="goggles_missing",
                )
            )
        elif ppe_type == PPEClass.VEST:
            results.append(
                _bind_zone_overlap(
                    person=person,
                    ppe_type=PPEClass.VEST,
                    zone_roi=rois.get("torso"),
                    dets=by_cls[PPEClass.VEST],
                    ioa_min=cfg.vest_torso_ioa_min,
                    alt_zone_ioa_min=0.25,
                    occluded_reason="torso_occluded",
                    worn_reason="vest_on_torso",
                    missing_reason="vest_missing",
                )
            )
        elif ppe_type == PPEClass.GLOVES:
            results.append(_bind_gloves(person, rois, by_cls[PPEClass.GLOVES], cfg))

    return results


def naive_frame_or_box_bind(
    person_bbox: BBox,
    detections: Sequence[PPEDetection],
    required_ppe: Sequence[PPEClass] = (
        PPEClass.HELMET,
        PPEClass.VEST,
        PPEClass.GLOVES,
        PPEClass.GOGGLES,
    ),
    track_id: int = 0,
    min_ioa: float = 0.10,
) -> List[BindingResult]:
    """Наивная привязка по общему боксу человека (для абляционного сравнения Baseline / SAHI).

    Воспроизводит проблему 2: любой СИЗ, пересекающийся с боксом человека (включая каску в руке),
    ошибочно засчитывается как надетый.
    """
    results: List[BindingResult] = []
    for ppe_type in required_ppe:
        matched = [
            d for d in detections
            if d.cls_name == ppe_type and d.bbox.ioa(person_bbox) >= min_ioa
        ]
        if matched:
            best = max(matched, key=lambda d: d.conf)
            results.append(
                BindingResult(
                    track_id=track_id,
                    ppe_type=ppe_type,
                    status=WearStatus.WORN,
                    matched_detection=best,
                    zone_bbox=person_bbox,
                    reason="naive_person_box_overlap",
                    confidence=best.conf,
                )
            )
        else:
            results.append(
                BindingResult(
                    track_id=track_id,
                    ppe_type=ppe_type,
                    status=WearStatus.MISSING,
                    zone_bbox=person_bbox,
                    reason="naive_missing",
                    confidence=0.0,
                )
            )
    return results
