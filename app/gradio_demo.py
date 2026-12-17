"""Интерактивное веб-демо на Gradio для гибридного мультимодального пайплайна контроля СИЗ."""

from __future__ import annotations

import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import gradio as gr
from PIL import Image

from ppe_analytics.config import PipelineConfig, load_config
from ppe_analytics.pipeline import PPEAnalyticsPipeline
from ppe_analytics.vlm_verifier import MockVLMVerifier, QwenVLVerifier

MODE_MAP: Dict[str, str] = {
    "Baseline YOLO26s (Config A)": "baseline",
    "Pose-ROI Cascade (Config C)": "cascade",
    "Full Hybrid + ByteTrack + Qwen3-VL (Config D)": "hybrid",
}

ZONE_PRESETS: Dict[str, List[Tuple[float, float]]] = {
    "Стандартная рабочая зона (90% кадра)": [(0.05, 0.20), (0.95, 0.20), (0.95, 0.98), (0.05, 0.98)],
    "Центральная опасная зона": [(0.20, 0.25), (0.80, 0.25), (0.80, 0.95), (0.20, 0.95)],
    "Весь кадр": [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)],
}


class DemoRuntime:
    """Кэширует тяжелые веса YOLO и Qwen3-VL между запросами в Gradio."""

    def __init__(self, weights_dir: Path, config_path: Path) -> None:
        self.weights_dir = weights_dir
        self.config_path = config_path
        self._vlm: Optional[object] = None

    def _build_cfg(
        self,
        required_ppe: Sequence[str],
        confirm_seconds: float,
        enable_cards: bool,
    ) -> PipelineConfig:
        cfg = load_config(self.config_path) if self.config_path.exists() else PipelineConfig()
        full_pt = self.weights_dir / "yolo26s_ppe_full.pt"
        cascade_pt = self.weights_dir / "yolo26s_ppe_cascade.pt"
        if full_pt.exists():
            cfg.models.ppe_full_model = str(full_pt)
        if cascade_pt.exists():
            cfg.models.ppe_cascade_model = str(cascade_pt)
        cfg.tracking_fsm.required_ppe = list(required_ppe) if required_ppe else ["helmet", "vest"]
        cfg.tracking_fsm.confirm_seconds = float(confirm_seconds)
        # В гибридном режиме оставляем стадию карточек включенной: при снятой галочке
        # сработает быстрый MockVLMVerifier и все равно построит коллажи Set-of-Mark.
        cfg.vlm.enabled = enable_cards
        return cfg

    def get_vlm(self, cfg: PipelineConfig, use_real_vlm: bool) -> object:
        if not use_real_vlm:
            return MockVLMVerifier()
        if self._vlm is None or isinstance(self._vlm, MockVLMVerifier):
            self._vlm = QwenVLVerifier(cfg.vlm)
        return self._vlm

    def run_analysis(
        self,
        video_file: Optional[str],
        mode_label: str,
        required_ppe: List[str],
        zone_preset: str,
        custom_zone_json: str,
        confirm_seconds: float,
        use_real_vlm: bool,
        max_frames: int,
    ) -> Tuple[Optional[str], str, List[Tuple[Image.Image, str]], Optional[str], str]:
        if not video_file:
            return None, "Загрузите видеофайл (MP4/AVI/MOV) для анализа.", [], None, "{}"

        mode = MODE_MAP.get(mode_label, "hybrid")
        cfg = self._build_cfg(required_ppe, confirm_seconds, enable_cards=(mode == "hybrid"))

        danger_zone = ZONE_PRESETS.get(zone_preset, ZONE_PRESETS["Стандартная рабочая зона (90% кадра)"])
        if custom_zone_json.strip():
            try:
                parsed = json.loads(custom_zone_json)
                if isinstance(parsed, list) and len(parsed) >= 3:
                    danger_zone = [(float(p[0]), float(p[1])) for p in parsed]
            except Exception:
                pass

        vlm_verifier = self.get_vlm(cfg, use_real_vlm=(use_real_vlm and mode == "hybrid"))
        pipeline = PPEAnalyticsPipeline(cfg=cfg, mode=mode, vlm_verifier=vlm_verifier)

        work_dir = Path(tempfile.mkdtemp(prefix="ppe_gradio_"))
        raw_out_mp4 = work_dir / "annotated_raw.mp4"
        web_out_mp4 = work_dir / "annotated_web.mp4"
        out_json = work_dir / "incidents.json"
        cards_dir = work_dir / "cards"

        summary = pipeline.process_video(
            video_path=video_file,
            output_video_path=raw_out_mp4,
            output_json_path=out_json,
            cards_dir=cards_dir,
            danger_zone_normalized=danger_zone,
            max_frames=int(max_frames) if max_frames and max_frames > 0 else None,
            run_vlm_deferred=True,
        )

        # Перекодируем в H.264 через ffmpeg при наличии, чтобы браузер стабильно воспроизводил MP4
        final_video = str(raw_out_mp4)
        try:
            import subprocess

            proc = subprocess.run(
                ["ffmpeg", "-y", "-i", str(raw_out_mp4), "-vcodec", "libx264", "-pix_fmt", "yuv420p", str(web_out_mp4)],
                capture_output=True,
                timeout=120,
            )
            if proc.returncode == 0 and web_out_mp4.exists():
                final_video = str(web_out_mp4)
        except Exception:
            pass

        gallery: List[Tuple[Image.Image, str]] = []
        card_files: List[Path] = []
        for idx, card_path in enumerate(summary.get("incident_cards", []), start=1):
            p = Path(card_path)
            if p.exists():
                card_files.append(p)
                ev_list = summary.get("events", [])
                caption = f"Инцидент #{idx}"
                if idx - 1 < len(ev_list) and ev_list[idx - 1].get("vlm_report"):
                    caption = ev_list[idx - 1]["vlm_report"].get("incident_report_ru", caption)
                gallery.append((Image.open(p), caption))

        cards_zip_path: Optional[str] = None
        if card_files:
            zip_out = work_dir / "incident_cards.zip"
            with zipfile.ZipFile(zip_out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in card_files:
                    zf.write(p, arcname=f"cards/{p.name}")
                if out_json.exists():
                    zf.write(out_json, arcname="incidents.json")
            cards_zip_path = str(zip_out)

        metrics_md = (
            f"### Результаты анализа ({mode_label})\n"
            f"- **Обработано кадров:** {summary['frames_processed']} "
            f"({summary['video_duration_sec']} с)\n"
            f"- **Скорость CV-ядра:** {summary['cv_fps']} FPS\n"
            f"- **Срабатываний (до VLM):** {summary['total_alerts']}\n"
            f"- **Подтверждено VLM:** {summary['vlm_confirmed_alerts']} | "
            f"**Отсеяно ложных (FP):** {summary['vlm_rejected_fp']}\n"
            f"- **Переключений статуса (Flicker):** {summary['flicker_count']}\n"
        )
        json_pretty = json.dumps(summary, ensure_ascii=False, indent=2)
        return final_video, metrics_md, gallery, cards_zip_path, json_pretty


def build_gradio_app(
    weights_dir: str | Path = "weights",
    config_path: str | Path = "configs/pipeline.yaml",
) -> gr.Blocks:
    """Создает интерфейс Gradio 5 для демонстрации пайплайна контроля СИЗ."""
    runtime = DemoRuntime(weights_dir=Path(weights_dir), config_path=Path(config_path))

    with gr.Blocks(title="Контроль СИЗ на стройплощадке (YOLO26 + Qwen3-VL)") as demo:
        gr.Markdown(
            "# Гибридный мультимодальный пайплайн контроля СИЗ\n"
            "Сравнение **Baseline YOLO26s**, **Pose-guided ROI-каскада** и "
            "**полного гибрида (ByteTrack + Опасная зона + FSM + Qwen3-VL)**."
        )
        with gr.Row():
            with gr.Column(scale=1):
                video_in = gr.Video(label="Видео со стройплощадки (.mp4)")
                mode_in = gr.Dropdown(
                    choices=list(MODE_MAP.keys()),
                    value="Full Hybrid + ByteTrack + Qwen3-VL (Config D)",
                    label="Режим пайплайна",
                )
                ppe_in = gr.CheckboxGroup(
                    choices=["helmet", "vest", "gloves", "goggles"],
                    value=["helmet", "vest", "gloves", "goggles"],
                    label="Обязательные СИЗ в зоне",
                )
                zone_preset_in = gr.Dropdown(
                    choices=list(ZONE_PRESETS.keys()),
                    value="Стандартная рабочая зона (90% кадра)",
                    label="Пресет опасной зоны",
                )
                custom_zone_in = gr.Textbox(
                    label="Свои вершины зоны (JSON [[x,y],...], опционально)",
                    placeholder="[[0.1, 0.2], [0.9, 0.2], [0.9, 0.95], [0.1, 0.95]]",
                )
                confirm_sec_in = gr.Slider(
                    minimum=0.5, maximum=5.0, value=2.0, step=0.5,
                    label="Порог гистерезиса T_confirm (сек)",
                )
                real_vlm_in = gr.Checkbox(
                    value=True,
                    label="Включить реальную верификацию Qwen3-VL (на GPU)",
                )
                max_frames_in = gr.Number(
                    value=300, precision=0,
                    label="Макс. кадров (0 = весь ролик)",
                )
                run_btn = gr.Button("Запустить анализ", variant="primary")

            with gr.Column(scale=2):
                video_out = gr.Video(label="Размеченный видеопоток")
                metrics_out = gr.Markdown(label="Сводные метрики")

        with gr.Row():
            gallery_out = gr.Gallery(
                label="Карточки инцидентов Set-of-Mark с привязкой Qwen3-VL",
                columns=2,
                height="auto",
            )
        with gr.Row():
            cards_zip_out = gr.File(
                label="Скачать все карточки нарушений и JSON-журнал (.zip)",
                interactive=False,
            )
        with gr.Accordion("JSON-журнал нарушений", open=False):
            json_out = gr.Code(language="json", label="incidents.json")

        run_btn.click(
            fn=runtime.run_analysis,
            inputs=[
                video_in,
                mode_in,
                ppe_in,
                zone_preset_in,
                custom_zone_in,
                confirm_sec_in,
                real_vlm_in,
                max_frames_in,
            ],
            outputs=[video_out, metrics_out, gallery_out, cards_zip_out, json_out],
        )

    return demo


def launch_demo(
    weights_dir: str | Path = "weights",
    config_path: str | Path = "configs/pipeline.yaml",
    share: bool = True,
) -> None:
    """Запускает Gradio-сервер (для Colab используйте share=True)."""
    app = build_gradio_app(weights_dir=weights_dir, config_path=config_path)
    app.launch(share=share, debug=False)


if __name__ == "__main__":
    launch_demo(share=False)
