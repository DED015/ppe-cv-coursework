"""Генератор архитектурных и алгоритмических схем (300 DPI) для пояснительной записки."""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch

plt.rcParams["font.family"] = "DejaVu Sans"


def _box(
    ax: plt.Axes,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    facecolor: str = "#F4F7FB",
    edgecolor: str = "#2B5B84",
    fontsize: float = 9.2,
    bold: bool = False,
    lw: float = 1.6,
) -> Tuple[float, float, float, float]:
    patch = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle="round,pad=0.012,rounding_size=0.018",
        facecolor=facecolor,
        edgecolor=edgecolor,
        linewidth=lw,
    )
    ax.add_patch(patch)
    ax.text(
        x + w / 2.0,
        y + h / 2.0,
        text,
        ha="center",
        va="center",
        fontsize=fontsize,
        fontweight="bold" if bold else "normal",
        color="#1A2430",
        linespacing=1.28,
    )
    return (x, y, w, h)


def _arrow(
    ax: plt.Axes,
    start: Tuple[float, float],
    end: Tuple[float, float],
    label: str = "",
    label_offset: Tuple[float, float] = (0.0, 0.025),
    color: str = "#334155",
    rad: float = 0.0,
    lw: float = 1.6,
    fontsize: float = 8.2,
) -> None:
    arr = FancyArrowPatch(
        start,
        end,
        connectionstyle=f"arc3,rad={rad}",
        arrowstyle="-|>,head_length=6,head_width=3.5",
        color=color,
        linewidth=lw,
    )
    ax.add_patch(arr)
    if label:
        mx = (start[0] + end[0]) / 2.0 + label_offset[0]
        my = (start[1] + end[1]) / 2.0 + label_offset[1]
        ax.text(
            mx,
            my,
            label,
            ha="center",
            va="center",
            fontsize=fontsize,
            color="#1E293B",
            bbox=dict(boxstyle="round,pad=0.18", facecolor="white", edgecolor="none", alpha=0.88),
        )


def draw_arch_pipeline(out_path: Path) -> None:
    """Схема 1: Общая архитектура гибридного мультимодального пайплайна."""
    fig, ax = plt.subplots(figsize=(12.0, 6.2), dpi=300)
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")

    ax.text(
        0.5,
        0.955,
        "Архитектура гибридного мультимодального пайплайна контроля СИЗ",
        ha="center",
        va="center",
        fontsize=12.5,
        fontweight="bold",
        color="#0F172A",
    )

    # Верхняя ветка: быстрый CV-контур
    _box(ax, 0.02, 0.64, 0.13, 0.20, "Видеопоток\n(кадр I_t,\nразметка зоны)", "#EEF2FF", "#4338CA", 8.8, True)
    _box(ax, 0.20, 0.62, 0.20, 0.24, "Этап 1: Поза и трекинг\nYOLO26s-pose (17 к.т.)\n+ ByteTrack (track_id)\n+ Полигон опасной зоны", "#ECFDF5", "#047857", 8.5)
    _box(ax, 0.46, 0.62, 0.21, 0.24, "Этап 2: Pose-ROI каскад\nКропы: голова, глаза,\nторс, кисти (128+ px)\n+ YOLO26s-PPE (320/640)", "#EFF6FF", "#1D4ED8", 8.5)
    _box(ax, 0.73, 0.62, 0.24, 0.24, "Этап 3: Геометрия и FSM\nПривязка: worn / in_hand /\nnearby / unknown\n+ Гистерезис T_confirm", "#FFFBEB", "#B45309", 8.5)

    _arrow(ax, (0.15, 0.74), (0.20, 0.74))
    _arrow(ax, (0.40, 0.74), (0.46, 0.74), "люди\nв зоне", (0.0, 0.055), fontsize=7.8)
    _arrow(ax, (0.67, 0.74), (0.73, 0.74), "боксы\nСИЗ", (0.0, 0.055), fontsize=7.8)

    # Нижняя ветка: мультимодальная верификация и выход
    _box(ax, 0.72, 0.24, 0.25, 0.20, "Визуализация кадра\nТреки, статусы СИЗ,\nсчетчик FPS -> .mp4", "#F8FAFC", "#475569", 8.8)
    _box(ax, 0.36, 0.18, 0.30, 0.26, "Этап 4: Мультимодальная VLM\nКоллаж Set-of-Mark (кадр + кроп)\n+ телеметрия -> Qwen3-VL-4B\n(верификация и русское описание)", "#FDF2F8", "#BE185D", 8.8, True)
    _box(ax, 0.02, 0.20, 0.28, 0.22, "Выход: Журнал инцидентов\nJSON + grounding bbox_xyxy\n+ карточка Set-of-Mark (.png)\n+ сводка в Gradio-интерфейсе", "#F0FDF4", "#15803D", 8.8)

    _arrow(ax, (0.845, 0.62), (0.845, 0.44), "каждый кадр", (0.075, 0.0))
    _arrow(ax, (0.78, 0.62), (0.58, 0.44), "триггер PENDING_VLM", (-0.09, 0.03), color="#BE185D")
    _arrow(ax, (0.36, 0.31), (0.30, 0.31), "JSON", (0.0, 0.03), color="#BE185D")

    ax.text(
        0.5,
        0.06,
        "CV-контур (Этапы 1-3): ~16.7 FPS на GPU T4 | VLM-контур (Этап 4): запускается только по триггеру инцидента",
        ha="center",
        va="center",
        fontsize=9.0,
        style="italic",
        color="#334155",
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def draw_pose_roi_algo(out_path: Path) -> None:
    """Схема 2: Алгоритм извлечения анатомических ROI и привязки СИЗ."""
    fig, ax = plt.subplots(figsize=(12.0, 6.6), dpi=300)
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")

    ax.text(
        0.5,
        0.96,
        "Алгоритм Pose-guided ROI-каскада и геометрической привязки (на примере каски)",
        ha="center",
        va="center",
        fontsize=12.0,
        fontweight="bold",
        color="#0F172A",
    )

    # Левая половина: 5 анатомических ROI
    _box(ax, 0.03, 0.77, 0.38, 0.12, "17 ключевых точек позы COCO (YOLO26s-pose)\nПроверка порога видимости conf >= 0.35", "#ECFDF5", "#047857", 9.0, True)
    _box(ax, 0.03, 0.56, 0.18, 0.14, "ROI: Голова и глаза\nНос, глаза, уши\nМасштаб s (уши / плечи)", "#EFF6FF", "#1D4ED8", 8.4)
    _box(ax, 0.23, 0.56, 0.18, 0.14, "ROI: Торс\nПлечи + бедра\nОтступ torso_pad=0.20", "#EFF6FF", "#1D4ED8", 8.4)
    _box(ax, 0.03, 0.34, 0.38, 0.15, "ROI: Левая и правая кисти\nЭкстраполяция: h = w + 0.35 * (w - e)\nМинимальный размер кропа >= 96 px", "#EFF6FF", "#1D4ED8", 8.5)
    _box(ax, 0.03, 0.12, 0.38, 0.14, "Батчевый прогон YOLO26s-PPE по кропам\n+ обратное проецирование и NMS (IoU < 0.45)", "#F5F3FF", "#6D28D9", 8.6, True)

    _arrow(ax, (0.12, 0.77), (0.12, 0.70))
    _arrow(ax, (0.32, 0.77), (0.32, 0.70))
    _arrow(ax, (0.22, 0.56), (0.22, 0.49))
    _arrow(ax, (0.22, 0.34), (0.22, 0.26))

    # Правая половина: дерево решений привязки каски
    _box(ax, 0.50, 0.78, 0.46, 0.11, "Проверка видимости головы: ROI[head].visible?", "#FFFBEB", "#B45309", 9.0, True)
    _box(ax, 0.78, 0.60, 0.18, 0.11, "Статус: UNKNOWN\n(таймер на паузе)", "#F1F5F9", "#64748B", 8.6, True)
    _box(ax, 0.48, 0.58, 0.26, 0.13, "IoA(helmet, head) >= 0.25\nи центр выше линии глаз?", "#FFFBEB", "#B45309", 8.6)
    _box(ax, 0.78, 0.40, 0.18, 0.11, "Статус: WORN\n(каска надета)", "#DCFCE7", "#15803D", 8.6, True)
    _box(ax, 0.48, 0.35, 0.26, 0.15, "Пересекает ROI кисти или\nd_wrist <= reach и < 0.9*d_head?", "#FFFBEB", "#B45309", 8.4)
    _box(ax, 0.78, 0.18, 0.18, 0.11, "Статус: HELD_IN_HAND\n(каска в руке)", "#FEE2E2", "#B91C1C", 8.4, True)
    _box(ax, 0.48, 0.12, 0.26, 0.14, "Есть рядом / нет совсем ->\nNEARBY или MISSING", "#FEE2E2", "#B91C1C", 8.5, True)

    _arrow(ax, (0.41, 0.19), (0.48, 0.82), "детекции", (-0.02, 0.04), rad=-0.12)
    _arrow(ax, (0.82, 0.78), (0.87, 0.71), "Нет", (0.04, 0.01))
    _arrow(ax, (0.61, 0.78), (0.61, 0.71), "Да", (-0.03, 0.0))
    _arrow(ax, (0.74, 0.64), (0.78, 0.46), "Да", (0.03, 0.02))
    _arrow(ax, (0.61, 0.58), (0.61, 0.50), "Нет", (-0.03, 0.0))
    _arrow(ax, (0.74, 0.42), (0.78, 0.24), "Да", (0.03, 0.02))
    _arrow(ax, (0.61, 0.35), (0.61, 0.26), "Нет", (-0.03, 0.0))

    plt.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def draw_fsm_states(out_path: Path) -> None:
    """Схема 3: Диаграмма состояний конечного автомата (FSM) временного гистерезиса."""
    fig, ax = plt.subplots(figsize=(11.5, 5.8), dpi=300)
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")

    ax.text(
        0.5,
        0.95,
        "Конечный автомат временного гистерезиса (для пары track_id + класс СИЗ)",
        ha="center",
        va="center",
        fontsize=12.0,
        fontweight="bold",
        color="#0F172A",
    )

    _box(ax, 0.05, 0.50, 0.20, 0.18, "COMPLIANT\n(норма / вне зоны)", "#DCFCE7", "#15803D", 9.2, True)
    _box(ax, 0.38, 0.50, 0.22, 0.18, "SUSPECTED\n(накопление\nmissing_accum_sec)", "#FEF3C7", "#B45309", 9.0, True)
    _box(ax, 0.72, 0.50, 0.23, 0.18, "PENDING_VLM\n(триггер проверки\nQwen3-VL-4B)", "#FCE7F3", "#BE185D", 9.0, True)
    _box(ax, 0.72, 0.14, 0.23, 0.18, "VIOLATION_CONFIRMED\n(подтвержденное\nнарушение в журнале)", "#FEE2E2", "#B91C1C", 8.8, True)

    # Начальная точка
    ax.add_patch(Circle((0.02, 0.59), 0.012, color="#0F172A"))
    _arrow(ax, (0.032, 0.59), (0.05, 0.59))

    # Переходы
    _arrow(ax, (0.25, 0.62), (0.38, 0.62), "MISSING / IN_HAND\n(в опасной зоне)", (0.0, 0.055), fontsize=8.0)
    _arrow(ax, (0.38, 0.53), (0.25, 0.53), "WORN >= T_clear\nили выход из зоны", (0.0, -0.065), fontsize=8.0, color="#15803D")

    _arrow(ax, (0.60, 0.59), (0.72, 0.59), "t >= T_confirm", (0.0, 0.045), fontsize=8.2, color="#BE185D")

    # Петля UNKNOWN снизу от SUSPECTED (не пересекает верхнюю дугу VLM)
    _arrow(ax, (0.45, 0.50), (0.53, 0.50), "UNKNOWN (окклюзия):\nпауза таймера", (0.0, -0.105), rad=0.75, color="#475569", fontsize=7.9)

    # VLM подтверждает / отклоняет
    _arrow(ax, (0.835, 0.50), (0.835, 0.32), "VLM: confirmed=true", (0.085, 0.0), color="#B91C1C", fontsize=8.2)
    _arrow(ax, (0.78, 0.68), (0.15, 0.68), "VLM: confirmed=false (отсеян ложный сигнал)", (0.0, 0.145), rad=0.22, color="#15803D", fontsize=8.3)

    # Восстановление из VIOLATION_CONFIRMED
    _arrow(ax, (0.72, 0.21), (0.15, 0.50), "WORN >= T_clear или выход из опасной зоны", (0.02, -0.075), rad=-0.20, color="#15803D", fontsize=8.1)

    plt.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def draw_vlm_som_flow(out_path: Path) -> None:
    """Схема 4: Мультимодальная верификация и визуальная привязка Set-of-Mark."""
    fig, ax = plt.subplots(figsize=(12.0, 5.6), dpi=300)
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")

    ax.text(
        0.5,
        0.95,
        "Схема мультимодальной верификации и привязки к изображению (Set-of-Mark + Qwen3-VL)",
        ha="center",
        va="center",
        fontsize=11.8,
        fontweight="bold",
        color="#0F172A",
    )

    _box(ax, 0.02, 0.56, 0.26, 0.28, "Вход 1: Коллаж Set-of-Mark\nЛевая панель: кадр + опасная\nзона + рамка [ID#k]\nПравая панель: кроп рабочего\nс метками [1..4] (<= 768 px)", "#EFF6FF", "#1D4ED8", 8.5)
    _box(ax, 0.02, 0.16, 0.26, 0.28, "Вход 2: CV-телеметрия\nСтатус каждого СИЗ по позе,\nпричина (missing / in_hand),\nдлительность отсутствия (с),\nкоординаты [x1,y1,x2,y2]", "#FFFBEB", "#B45309", 8.5)

    _box(ax, 0.35, 0.34, 0.27, 0.32, "Мультимодальная модель\nQwen/Qwen3-VL-4B-Instruct\n(FP16, GPU T4 16 ГБ)\n+ системный промпт аудита\nохраны труда (строгий JSON)", "#FDF2F8", "#BE185D", 8.8, True)

    _box(ax, 0.69, 0.58, 0.29, 0.26, "Парсер и валидатор схемы\n(Pydantic VLMIncidentReport)\n- очистка <think> и markdown\n- confirmed_violation (bool)\n- grounding_refs: bbox_xyxy", "#F5F3FF", "#6D28D9", 8.5)
    _box(ax, 0.69, 0.16, 0.29, 0.30, "Результат этапа\n- Решение в FSM (подтвердить /\nотклонить ложную тревогу)\n- Русскоязычный протокол\n- Карточка инцидента (.png)", "#DCFCE7", "#15803D", 8.5, True)

    _arrow(ax, (0.28, 0.70), (0.35, 0.56))
    _arrow(ax, (0.28, 0.30), (0.35, 0.44))
    _arrow(ax, (0.62, 0.52), (0.69, 0.70), "сырой ответ", (0.0, 0.045))
    _arrow(ax, (0.835, 0.58), (0.835, 0.46), "валидный JSON", (0.07, 0.0))

    plt.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def render_vlm_examples_grid(out_path: Path) -> None:
    """Перерисовывает реальные карточки Qwen3-VL из Day 4 с четким кириллическим текстом."""
    import json
    import textwrap
    from PIL import Image

    json_path = Path("data/results/day4/benchmark_construction_occlusion_hybrid.json")
    cards_dir = Path("data/results/day4/cards_hybrid")
    if not json_path.exists() or not cards_dir.exists():
        return

    data = json.loads(json_path.read_text(encoding="utf-8"))
    events = data.get("events", [])
    card_paths = data.get("incident_cards", [])
    # Выбираем EV 2 (ID#3, подтвержденное нарушение с 4 grounding-боксами) и EV 5 (ID#6, фильтрация ложного срабатывания)
    chosen_indices = [i for i in (1, 4) if i < len(events) and i < len(card_paths)]
    if not chosen_indices:
        return

    fig, axes = plt.subplots(len(chosen_indices), 1, figsize=(9.6, 4.9 * len(chosen_indices)), dpi=300)
    if len(chosen_indices) == 1:
        axes = [axes]

    for ax, idx in zip(axes, chosen_indices):
        ev = events[idx]
        card_file = cards_dir / Path(card_paths[idx]).name
        if not card_file.exists():
            continue
        im = Image.open(card_file)
        w, h = im.size
        collage_only = im.crop((0, 0, w, max(1, h - 90)))
        ax.imshow(collage_only)
        ax.axis("off")

        rep = ev.get("vlm_report") or {}
        confirmed = bool(rep.get("confirmed_violation", True))
        status_label = "НАРУШЕНИЕ ПОДТВЕРЖДЕНО" if confirmed else "ЛОЖНАЯ ТРЕВОГА ОТСЕЯНА"
        title_color = "#991B1B" if confirmed else "#166534"
        hdr = (
            f"Трек ID#{ev['track_id']} | t={ev['timestamp_sec']} с | "
            f"{status_label} | {rep.get('model_name', '')} ({rep.get('latency_sec', 0)} с)"
        )
        body = textwrap.fill(str(rep.get("incident_report_ru", "")), width=98)
        ax.set_title(hdr, fontsize=9.2, fontweight="bold", color=title_color, loc="left", pad=6)
        ax.text(0.0, -0.03, body, transform=ax.transAxes, ha="left", va="top", fontsize=8.4, color="#1E293B")

    plt.tight_layout(h_pad=3.2)
    plt.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    out_dir = Path("report/images")
    draw_arch_pipeline(out_dir / "fig_arch_pipeline.png")
    draw_pose_roi_algo(out_dir / "fig_pose_roi_algo.png")
    draw_fsm_states(out_dir / "fig_fsm_states.png")
    draw_vlm_som_flow(out_dir / "fig_vlm_som_flow.png")
    render_vlm_examples_grid(out_dir / "fig_vlm_incident_examples.png")
    print("Generated diagrams and VLM examples in", out_dir)


if __name__ == "__main__":
    main()
