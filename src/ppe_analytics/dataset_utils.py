"""Утилиты унификации датасетов SH17 и Construction-PPE, нарезки ROI-кропов и статистики."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from ppe_analytics.schemas import TARGET_CLASS_NAMES

# Официальная схема классов SH17 (Ahmad & Rahimi, 2024/2025, sh17.yaml)
SH17_CLASSES: Dict[int, str] = {
    0: "person",
    1: "ear",
    2: "ear-mufs",
    3: "face",
    4: "face-guard",
    5: "face-mask",
    6: "foot",
    7: "tool",
    8: "glasses",
    9: "gloves",
    10: "helmet",
    11: "hands",
    12: "head",
    13: "medical-suit",
    14: "shoes",
    15: "safety-suit",
    16: "safety-vest",
}

# Маппинг SH17 -> унифицированные 4 класса СИЗ (0: helmet, 1: vest, 2: gloves, 3: goggles)
SH17_TO_UNIFIED: Dict[int, int] = {
    10: 0,  # helmet -> helmet
    16: 1,  # safety-vest -> vest
    9: 2,   # gloves -> gloves
    8: 3,   # glasses -> goggles
}

# Анатомические классы SH17 для нарезки обучающих ROI-кропов
SH17_ROI_ANCHOR_CLASSES: Dict[int, str] = {
    0: "person",
    3: "face",
    11: "hands",
    12: "head",
}

# Официальная схема Ultralytics Construction-PPE (construction-ppe.yaml)
CONSTRUCTION_PPE_CLASSES: Dict[int, str] = {
    0: "helmet",
    1: "gloves",
    2: "vest",
    3: "boots",
    4: "goggles",
    5: "Person",
    6: "no_helmet",
    7: "no_goggle",
    8: "no_gloves",
    9: "no_boots",
    10: "forklift",
    11: "no_vest",
}

# Маппинг Construction-PPE -> унифицированные 4 класса СИЗ
CONSTRUCTION_PPE_TO_UNIFIED: Dict[int, int] = {
    0: 0,  # helmet -> helmet
    2: 1,  # vest -> vest
    1: 2,  # gloves -> gloves
    4: 3,  # goggles -> goggles
}

CONSTRUCTION_PPE_VIOLATION_CLASSES: Dict[int, str] = {
    6: "no_helmet",
    7: "no_goggle",
    8: "no_gloves",
    11: "no_vest",
}


@dataclass
class YoloBox:
    """Аннотация в нормированном формате YOLO (class_id, cx, cy, w, h)."""

    class_id: int
    cx: float
    cy: float
    w: float
    h: float

    def to_xyxy(self, img_w: int, img_h: int) -> Tuple[float, float, float, float]:
        x1 = (self.cx - self.w / 2.0) * img_w
        y1 = (self.cy - self.h / 2.0) * img_h
        x2 = (self.cx + self.w / 2.0) * img_w
        y2 = (self.cy + self.h / 2.0) * img_h
        return (
            max(0.0, min(float(img_w), x1)),
            max(0.0, min(float(img_h), y1)),
            max(0.0, min(float(img_w), x2)),
            max(0.0, min(float(img_h), y2)),
        )

    def to_yolo_line(self) -> str:
        return f"{self.class_id} {self.cx:.6f} {self.cy:.6f} {self.w:.6f} {self.h:.6f}"


def xyxy_to_yolo(
    class_id: int,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    img_w: int,
    img_h: int,
) -> Optional[YoloBox]:
    """Преобразует пиксельный бокс (x1, y1, x2, y2) в нормированный YoloBox."""
    if img_w <= 0 or img_h <= 0:
        return None
    x1_c = max(0.0, min(float(img_w), x1))
    y1_c = max(0.0, min(float(img_h), y1))
    x2_c = max(0.0, min(float(img_w), x2))
    y2_c = max(0.0, min(float(img_h), y2))
    bw = x2_c - x1_c
    bh = y2_c - y1_c
    if bw <= 1.0 or bh <= 1.0:
        return None
    return YoloBox(
        class_id=class_id,
        cx=((x1_c + x2_c) / 2.0) / img_w,
        cy=((y1_c + y2_c) / 2.0) / img_h,
        w=bw / img_w,
        h=bh / img_h,
    )


def parse_yolo_label_file(label_path: Path) -> List[YoloBox]:
    """Читает YOLO-разметку (.txt) и возвращает список YoloBox."""
    boxes: List[YoloBox] = []
    if not label_path.exists():
        return boxes
    for raw_line in label_path.read_text(encoding="utf-8").splitlines():
        parts = raw_line.strip().split()
        if len(parts) < 5:
            continue
        cls_id = int(float(parts[0]))
        cx, cy, w, h = (float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4]))
        if w <= 0.0 or h <= 0.0:
            continue
        boxes.append(YoloBox(class_id=cls_id, cx=cx, cy=cy, w=w, h=h))
    return boxes


def write_yolo_label_file(label_path: Path, boxes: Sequence[YoloBox]) -> None:
    """Записывает список YoloBox в файл .txt."""
    label_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [b.to_yolo_line() for b in boxes]
    label_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def remap_boxes(boxes: Iterable[YoloBox], class_map: Dict[int, int]) -> List[YoloBox]:
    """Переводит метки классов в унифицированную 4-классовую схему, отбрасывая лишние."""
    remapped: List[YoloBox] = []
    for box in boxes:
        if box.class_id in class_map:
            remapped.append(
                YoloBox(
                    class_id=class_map[box.class_id],
                    cx=box.cx,
                    cy=box.cy,
                    w=box.w,
                    h=box.h,
                )
            )
    return remapped


def expand_box_xyxy(
    box_xyxy: Tuple[float, float, float, float],
    img_w: int,
    img_h: int,
    pad_ratio: float = 0.45,
    min_side: int = 96,
) -> Tuple[int, int, int, int]:
    """Расширяет анатомический бокс с отступом и минимальным размером для ROI-кропа."""
    x1, y1, x2, y2 = box_xyxy
    bw = max(1.0, x2 - x1)
    bh = max(1.0, y2 - y1)
    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0
    target_w = max(float(min_side), bw * (1.0 + 2.0 * pad_ratio))
    target_h = max(float(min_side), bh * (1.0 + 2.0 * pad_ratio))
    nx1 = int(round(max(0.0, cx - target_w / 2.0)))
    ny1 = int(round(max(0.0, cy - target_h / 2.0)))
    nx2 = int(round(min(float(img_w), cx + target_w / 2.0)))
    ny2 = int(round(min(float(img_h), cy + target_h / 2.0)))
    return (nx1, ny1, nx2, ny2)


def crop_image_and_boxes(
    image: np.ndarray,
    ppe_boxes: Sequence[YoloBox],
    crop_xyxy: Tuple[int, int, int, int],
    min_visible_ratio: float = 0.40,
) -> Tuple[Optional[np.ndarray], List[YoloBox]]:
    """Вырезает ROI-кроп и пересчитывает внутренние боксы СИЗ с фильтром по видимости."""
    img_h, img_w = image.shape[:2]
    cx1, cy1, cx2, cy2 = crop_xyxy
    cx1 = max(0, min(img_w - 1, cx1))
    cy1 = max(0, min(img_h - 1, cy1))
    cx2 = max(cx1 + 1, min(img_w, cx2))
    cy2 = max(cy1 + 1, min(img_h, cy2))

    crop_w = cx2 - cx1
    crop_h = cy2 - cy1
    if crop_w < 16 or crop_h < 16:
        return None, []

    crop_img = image[cy1:cy2, cx1:cx2]
    out_boxes: List[YoloBox] = []

    for box in ppe_boxes:
        bx1, by1, bx2, by2 = box.to_xyxy(img_w, img_h)
        orig_area = max(1e-6, (bx2 - bx1) * (by2 - by1))

        ix1 = max(bx1, float(cx1))
        iy1 = max(by1, float(cy1))
        ix2 = min(bx2, float(cx2))
        iy2 = min(by2, float(cy2))
        if ix2 <= ix1 or iy2 <= iy1:
            continue

        vis_ratio = ((ix2 - ix1) * (iy2 - iy1)) / orig_area
        if vis_ratio < min_visible_ratio:
            continue

        local_box = xyxy_to_yolo(
            class_id=box.class_id,
            x1=ix1 - cx1,
            y1=iy1 - cy1,
            x2=ix2 - cx1,
            y2=iy2 - cy1,
            img_w=crop_w,
            img_h=crop_h,
        )
        if local_box is not None:
            out_boxes.append(local_box)

    return crop_img, out_boxes


def save_resized_image(
    src_path: Path,
    dst_path: Path,
    max_side: Optional[int] = 1280,
    jpeg_quality: int = 92,
) -> bool:
    """Копирует изображение или один раз сжимает по длинной стороне для ускорения обучения."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if max_side is None or max_side <= 0:
        shutil.copy2(src_path, dst_path)
        return True
    img = cv2.imread(str(src_path))
    if img is None:
        return False
    h, w = img.shape[:2]
    longest = max(h, w)
    if longest > max_side:
        scale = max_side / float(longest)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        img = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(dst_path.with_suffix(".jpg")), img, [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality])
    return True


def generate_roi_crops_for_sample(
    image_path: Path,
    raw_boxes: Sequence[YoloBox],
    dataset_kind: str,
    out_images_dir: Path,
    out_labels_dir: Path,
    prefix: str,
    pad_ratio: float = 0.45,
    min_side: int = 128,
    max_crop_side: Optional[int] = 640,
) -> int:
    """Генерирует анатомические ROI-кропы (голова/руки/человек) для train-сплита."""
    if dataset_kind == "sh17":
        ppe_boxes = remap_boxes(raw_boxes, SH17_TO_UNIFIED)
        anchor_ids = {0, 3, 11, 12}  # person, face, hands, head
    elif dataset_kind == "construction_ppe":
        ppe_boxes = remap_boxes(raw_boxes, CONSTRUCTION_PPE_TO_UNIFIED)
        anchor_ids = {5}  # Person
    else:
        raise ValueError(f"Unsupported dataset_kind: {dataset_kind}")

    if not ppe_boxes:
        return 0

    img = cv2.imread(str(image_path))
    if img is None:
        return 0
    img_h, img_w = img.shape[:2]

    anchors = [b for b in raw_boxes if b.class_id in anchor_ids]
    # Если анатомических якорей нет, строим кропы вокруг мелких объектов (перчатки/очки)
    if not anchors:
        anchors = [b for b in ppe_boxes if b.class_id in {2, 3}]

    saved = 0
    for idx, anchor in enumerate(anchors):
        ax1, ay1, ax2, ay2 = anchor.to_xyxy(img_w, img_h)
        local_pad = 0.20 if anchor.class_id in {0, 5} else pad_ratio
        crop_xyxy = expand_box_xyxy(
            (ax1, ay1, ax2, ay2),
            img_w=img_w,
            img_h=img_h,
            pad_ratio=local_pad,
            min_side=min_side,
        )
        crop_img, crop_boxes = crop_image_and_boxes(img, ppe_boxes, crop_xyxy)
        if crop_img is None or not crop_boxes:
            continue

        if max_crop_side is not None and max(crop_img.shape[:2]) > max_crop_side:
            ch, cw = crop_img.shape[:2]
            scale = max_crop_side / float(max(ch, cw))
            crop_img = cv2.resize(
                crop_img,
                (max(1, int(round(cw * scale))), max(1, int(round(ch * scale)))),
                interpolation=cv2.INTER_AREA,
            )

        stem = f"{prefix}_{image_path.stem}_roi{idx}"
        out_img_path = out_images_dir / f"{stem}.jpg"
        out_lbl_path = out_labels_dir / f"{stem}.txt"
        out_images_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_img_path), crop_img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        write_yolo_label_file(out_lbl_path, crop_boxes)
        saved += 1

    return saved


@dataclass
class DatasetStats:
    """Сводная статистика датасета (число кадров, объектов и доли мелких объектов)."""

    total_images: int = 0
    images_with_labels: int = 0
    class_counts: Dict[str, int] = field(
        default_factory=lambda: {name: 0 for name in TARGET_CLASS_NAMES.values()}
    )
    size_buckets_at_640: Dict[str, Dict[str, int]] = field(
        default_factory=lambda: {
            name: {"small": 0, "medium": 0, "large": 0}
            for name in TARGET_CLASS_NAMES.values()
        }
    )

    def to_dict(self) -> Dict[str, object]:
        return {
            "total_images": self.total_images,
            "images_with_labels": self.images_with_labels,
            "class_counts": self.class_counts,
            "size_buckets_at_640": self.size_buckets_at_640,
        }


def compute_dataset_statistics(labels_dir: Path, ref_imgsz: int = 640) -> DatasetStats:
    """Считает распределение классов и COCO-категории размеров при масштабе ref_imgsz.

    Категории COCO (в пикселях квадрата при входном размере детектора 640x640):
    - small: area < 32^2 (1024 px^2)
    - medium: 32^2 <= area < 96^2 (9216 px^2)
    - large: area >= 96^2
    """
    stats = DatasetStats()
    label_files = sorted(labels_dir.glob("*.txt"))
    stats.total_images = len(label_files)

    for lf in label_files:
        boxes = parse_yolo_label_file(lf)
        if boxes:
            stats.images_with_labels += 1
        for box in boxes:
            cls_name = TARGET_CLASS_NAMES.get(box.class_id)
            if cls_name is None:
                continue
            stats.class_counts[cls_name] += 1
            area_px = (box.w * ref_imgsz) * (box.h * ref_imgsz)
            if area_px < 32.0 * 32.0:
                bucket = "small"
            elif area_px < 96.0 * 96.0:
                bucket = "medium"
            else:
                bucket = "large"
            stats.size_buckets_at_640[cls_name][bucket] += 1

    return stats


def write_unified_dataset_yaml(dataset_root: Path, yaml_path: Path) -> Path:
    """Создает YAML-конфигурацию объединенного 4-классового датасета для Ultralytics."""
    yaml_text = (
        f"path: {dataset_root.as_posix()}\n"
        "train: images/train\n"
        "val: images/val\n"
        "\n"
        "names:\n"
        "  0: helmet\n"
        "  1: vest\n"
        "  2: gloves\n"
        "  3: goggles\n"
    )
    yaml_path.parent.mkdir(parents=True, exist_ok=True)
    yaml_path.write_text(yaml_text, encoding="utf-8")
    return yaml_path


def merge_split_into_unified(
    src_images_dir: Path,
    src_labels_dir: Path,
    dst_images_dir: Path,
    dst_labels_dir: Path,
    dataset_kind: str,
    prefix: str,
    keep_empty: bool = False,
    max_side: Optional[int] = 1280,
) -> int:
    """Копирует (с опциональным pre-resize) изображения и ремаппит разметку в единый каталог."""
    if dataset_kind == "sh17":
        cmap = SH17_TO_UNIFIED
    elif dataset_kind == "construction_ppe":
        cmap = CONSTRUCTION_PPE_TO_UNIFIED
    else:
        raise ValueError(f"Unsupported dataset_kind: {dataset_kind}")

    dst_images_dir.mkdir(parents=True, exist_ok=True)
    dst_labels_dir.mkdir(parents=True, exist_ok=True)

    valid_exts = {".jpg", ".jpeg", ".png", ".webp"}
    copied = 0
    for img_path in sorted(src_images_dir.iterdir()):
        if img_path.suffix.lower() not in valid_exts:
            continue
        lbl_path = src_labels_dir / f"{img_path.stem}.txt"
        raw_boxes = parse_yolo_label_file(lbl_path)
        unified_boxes = remap_boxes(raw_boxes, cmap)
        if not unified_boxes and not keep_empty:
            continue

        out_stem = f"{prefix}_{img_path.stem}"
        dst_img = dst_images_dir / (
            f"{out_stem}.jpg" if (max_side is not None and max_side > 0) else f"{out_stem}{img_path.suffix.lower()}"
        )
        if not save_resized_image(img_path, dst_img, max_side=max_side):
            continue
        write_yolo_label_file(dst_labels_dir / f"{out_stem}.txt", unified_boxes)
        copied += 1

    return copied


def save_stats_json(stats: DatasetStats, output_path: Path) -> None:
    """Сохраняет сводку статистики датасета в JSON."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(stats.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
