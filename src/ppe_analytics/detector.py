"""Единый интерфейс детекторов СИЗ: Full-Frame (Config A), SAHI (Config B) и ROI-каскад (Config C/D)."""

from __future__ import annotations

from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from ppe_analytics.schemas import AnatomicalROI, BBox, PPEClass, PPEDetection, TARGET_CLASS_NAMES


def generate_tile_grid(
    img_w: int,
    img_h: int,
    slice_w: int = 512,
    slice_h: int = 512,
    overlap_w: float = 0.20,
    overlap_h: float = 0.20,
) -> List[Tuple[int, int, int, int]]:
    """Строит сетку перекрывающихся тайлов (x1, y1, x2, y2), покрывающих весь кадр."""
    if img_w <= 0 or img_h <= 0:
        return []

    sw = min(max(32, slice_w), img_w)
    sh = min(max(32, slice_h), img_h)
    step_x = max(16, int(round(sw * (1.0 - max(0.0, min(0.8, overlap_w))))))
    step_y = max(16, int(round(sh * (1.0 - max(0.0, min(0.8, overlap_h))))))

    def _axis_starts(total: int, win: int, step: int) -> List[int]:
        if total <= win:
            return [0]
        starts = list(range(0, total - win + 1, step))
        if starts[-1] + win < total:
            starts.append(total - win)
        return starts

    xs = _axis_starts(img_w, sw, step_x)
    ys = _axis_starts(img_h, sh, step_y)
    return [(x, y, min(img_w, x + sw), min(img_h, y + sh)) for y in ys for x in xs]


def reproject_crop_detections(
    crop_dets: Sequence[PPEDetection],
    crop_bbox: BBox,
    source: str = "roi_cascade",
) -> List[PPEDetection]:
    """Переводит локальные координаты детекций из кропа/тайла в координаты исходного кадра."""
    ox, oy = crop_bbox.x1, crop_bbox.y1
    return [
        PPEDetection(
            cls_name=det.cls_name,
            bbox=BBox(
                x1=det.bbox.x1 + ox,
                y1=det.bbox.y1 + oy,
                x2=det.bbox.x2 + ox,
                y2=det.bbox.y2 + oy,
            ),
            conf=det.conf,
            source=source,
        )
        for det in crop_dets
    ]


def class_aware_nms(
    detections: Sequence[PPEDetection],
    iou_threshold: float = 0.45,
) -> List[PPEDetection]:
    """Выполняет классический жадный NMS независимо для каждого класса СИЗ."""
    by_class: Dict[PPEClass, List[PPEDetection]] = {}
    for det in detections:
        by_class.setdefault(det.cls_name, []).append(det)

    kept: List[PPEDetection] = []
    for cls_dets in by_class.values():
        ordered = sorted(cls_dets, key=lambda d: d.conf, reverse=True)
        while ordered:
            best = ordered.pop(0)
            kept.append(best)
            ordered = [d for d in ordered if best.bbox.iou(d.bbox) < iou_threshold]

    kept.sort(key=lambda d: d.conf, reverse=True)
    return kept


def parse_ultralytics_det_results(
    results_obj: object,
    source: str = "full",
) -> List[PPEDetection]:
    """Преобразует Ultralytics Results (одного изображения) в список PPEDetection."""
    boxes = getattr(results_obj, "boxes", None)
    if boxes is None or len(boxes) == 0:
        return []

    xyxy_arr = boxes.xyxy.cpu().numpy()
    conf_arr = boxes.conf.cpu().numpy()
    cls_arr = boxes.cls.int().cpu().numpy()

    dets: List[PPEDetection] = []
    for idx in range(len(xyxy_arr)):
        cls_id = int(cls_arr[idx])
        cls_name_str = TARGET_CLASS_NAMES.get(cls_id)
        if cls_name_str is None:
            continue
        x1, y1, x2, y2 = (float(v) for v in xyxy_arr[idx])
        dets.append(
            PPEDetection(
                cls_name=PPEClass(cls_name_str),
                bbox=BBox(x1=x1, y1=y1, x2=x2, y2=y2),
                conf=max(0.0, min(1.0, float(conf_arr[idx]))),
                source=source,
            )
        )
    return dets


class _BaseYOLODetector:
    """Базовая обертка над Ultralytics YOLO с ленивой загрузкой и инъекцией для тестов."""

    def __init__(
        self,
        model_path: str,
        conf: float = 0.30,
        iou: float = 0.45,
        imgsz: int = 640,
        device: str | int = 0,
        predict_fn: Optional[Callable[[Sequence[np.ndarray]], Sequence[Sequence[PPEDetection]]]] = None,
    ) -> None:
        self.model_path = model_path
        self.conf = conf
        self.iou = iou
        self.imgsz = imgsz
        self.device = device
        self._predict_fn = predict_fn
        self._model = None

    def _ensure_model(self) -> None:
        if self._model is None and self._predict_fn is None:
            from ultralytics import YOLO

            self._model = YOLO(self.model_path)

    def _predict_batch(self, images: Sequence[np.ndarray], source: str) -> List[List[PPEDetection]]:
        if not images:
            return []
        if self._predict_fn is not None:
            return [list(item) for item in self._predict_fn(images)]

        self._ensure_model()
        # Инференс на нескольких кропах передаем списком для ускорения батча на GPU
        results = self._model.predict(
            list(images),
            imgsz=self.imgsz,
            conf=self.conf,
            iou=self.iou,
            device=self.device,
            verbose=False,
        )
        return [parse_ultralytics_det_results(res, source=source) for res in results]


class FullFramePPEDetector(_BaseYOLODetector):
    """Config A: однопроходный полнокадровый детектор СИЗ."""

    def detect(self, frame: np.ndarray) -> List[PPEDetection]:
        batch = self._predict_batch([frame], source="full")
        return batch[0] if batch else []


class SahiPPEDetector(_BaseYOLODetector):
    """Config B: детектор СИЗ с нарезкой кадра на перекрывающиеся тайлы (SAHI)."""

    def __init__(
        self,
        model_path: str,
        conf: float = 0.30,
        iou: float = 0.45,
        imgsz: int = 640,
        slice_width: int = 512,
        slice_height: int = 512,
        overlap_width_ratio: float = 0.20,
        overlap_height_ratio: float = 0.20,
        include_full_frame: bool = True,
        device: str | int = 0,
        predict_fn: Optional[Callable[[Sequence[np.ndarray]], Sequence[Sequence[PPEDetection]]]] = None,
    ) -> None:
        super().__init__(
            model_path=model_path,
            conf=conf,
            iou=iou,
            imgsz=imgsz,
            device=device,
            predict_fn=predict_fn,
        )
        self.slice_width = slice_width
        self.slice_height = slice_height
        self.overlap_width_ratio = overlap_width_ratio
        self.overlap_height_ratio = overlap_height_ratio
        self.include_full_frame = include_full_frame

    def detect(self, frame: np.ndarray) -> List[PPEDetection]:
        img_h, img_w = frame.shape[:2]
        tiles = generate_tile_grid(
            img_w=img_w,
            img_h=img_h,
            slice_w=self.slice_width,
            slice_h=self.slice_height,
            overlap_w=self.overlap_width_ratio,
            overlap_h=self.overlap_height_ratio,
        )

        crops: List[np.ndarray] = [frame[y1:y2, x1:x2] for (x1, y1, x2, y2) in tiles]
        crop_boxes: List[BBox] = [BBox(x1=x1, y1=y1, x2=x2, y2=y2) for (x1, y1, x2, y2) in tiles]

        if self.include_full_frame:
            crops.append(frame)
            crop_boxes.append(BBox(x1=0.0, y1=0.0, x2=float(img_w), y2=float(img_h)))

        # Прогон батчами по 8 тайлов, чтобы не перегрузить память GPU на 4K-кадрах
        all_dets: List[PPEDetection] = []
        batch_size = 8
        for start in range(0, len(crops), batch_size):
            batch_imgs = crops[start : start + batch_size]
            batch_boxes = crop_boxes[start : start + batch_size]
            preds = self._predict_batch(batch_imgs, source="sahi")
            for det_list, cbox in zip(preds, batch_boxes):
                all_dets.extend(reproject_crop_detections(det_list, cbox, source="sahi"))

        return class_aware_nms(all_dets, iou_threshold=self.iou)


class CascadeROIPPEDetector(_BaseYOLODetector):
    """Config C/D: батчевый каскадный детектор по анатомическим ROI-кропам людей."""

    def __init__(
        self,
        model_path: str,
        conf: float = 0.30,
        iou: float = 0.45,
        imgsz_roi: int = 320,
        device: str | int = 0,
        full_detector: Optional[FullFramePPEDetector] = None,
        predict_fn: Optional[Callable[[Sequence[np.ndarray]], Sequence[Sequence[PPEDetection]]]] = None,
    ) -> None:
        super().__init__(
            model_path=model_path,
            conf=conf,
            iou=iou,
            imgsz=imgsz_roi,
            device=device,
            predict_fn=predict_fn,
        )
        self.full_detector = full_detector

    def detect_from_crops(
        self,
        frame: np.ndarray,
        roi_crops: Iterable[Tuple[np.ndarray, AnatomicalROI]],
        combine_with_full: bool = True,
    ) -> List[PPEDetection]:
        """Запускает батчевый инференс на анатомических кропах и сводит с полным кадром."""
        crop_imgs: List[np.ndarray] = []
        crop_boxes: List[BBox] = []
        for crop_img, roi in roi_crops:
            if crop_img.size == 0:
                continue
            crop_imgs.append(crop_img)
            crop_boxes.append(roi.crop_bbox)

        all_dets: List[PPEDetection] = []
        if crop_imgs:
            batch_preds = self._predict_batch(crop_imgs, source="roi_cascade")
            for det_list, cbox in zip(batch_preds, crop_boxes):
                all_dets.extend(reproject_crop_detections(det_list, cbox, source="roi_cascade"))

        if combine_with_full and self.full_detector is not None:
            all_dets.extend(self.full_detector.detect(frame))

        return class_aware_nms(all_dets, iou_threshold=self.iou)
