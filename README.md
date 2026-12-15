# Комплексный мультимодальный пайплайн видеоаналитики контроля СИЗ на строительных площадках

Курсовая работа по компьютерному зрению (ВИШ РУТ (МИИТ), 2026).

## Что решает проект

Стандартная однопроходная детекция СИЗ на камерах наблюдения страдает от трех проблем:
1. **Мелкие объекты:** перчатки и защитные очки на общих планах занимают слишком мало пикселей.
2. **Ложная привязка:** каска в руках рабочего или лежащая на земле засчитывается как надетая.
3. **Видеошум и перекрытия:** кратковременная потеря объекта на 1-2 кадра вызывает ложные тревоги.

Разработанный **гибридный мультимодальный пайплайн** объединяет:
- **Этап 1 (Люди, поза, трекинг, опасная зона):** `YOLO26s-pose` (17 ключевых точек COCO с RLE-головой) + `ByteTrack` + полигональная проверка опасной зоны.
- **Этап 2 (Pose-guided ROI-каскад + геометрическая привязка):** вырезание и масштабирование анатомических областей (голова, полоса глаз, торс, экстраполированные кисти рук), детекция 4 классов СИЗ (`helmet`, `vest`, `gloves`, `goggles`) обученной моделью `YOLO26s-PPE` и геометрическая проверка "надето vs рядом/в руке".
- **Этап 3 (Временной гистерезис):** 3-состоятельный конечный автомат (FSM) с паузой таймера при окклюзиях (`UNKNOWN`).
- **Этап 4 (Мультимодальная VLM по триггеру):** `Qwen3-VL` (Set-of-Mark кадр + кроп рабочего) для верификации спорных инцидентов и генерации структурированной текстовой расшифровки на русском языке с привязкой к координатам и ID рабочего.

## Структура репозитория

```text
.
├── configs/                 # Конфигурация пайплайна (pipeline.yaml)
├── src/ppe_analytics/       # Модульный Python-пакет ядра видеоаналитики
├── notebooks/               # Ноутбуки для Google Colab / Kaggle (GPU T4)
│   ├── 01_data_and_training.ipynb
│   ├── 02_ablation_and_benchmarks.ipynb
│   └── 03_video_pipeline_and_gradio_demo.ipynb
├── app/                     # Интерактивное Gradio-демо для защиты
├── tests/                   # Локальные модульные тесты (pytest)
├── scripts/                 # Валидация библиографии OpenAlex, схемы, упаковка Overleaf
├── data/videos/             # Инструкция по открытым тестовым видео и шаблон разметки
└── report/                  # Пояснительная записка LaTeX (шаблон ВИШ РУТ МИИТ, XeLaTeX)
```

## Быстрый старт

### Локально (тесты, валидация отчета и упаковка для Overleaf)
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt
.\.venv\Scripts\python.exe -m pytest tests/ -v
.\.venv\Scripts\python.exe scripts/pack_overleaf.py --report-dir report --output overleaf_upload.zip
```

### В облаке (Google Colab / Kaggle GPU T4 16 ГБ)
1. [01_data_and_training.ipynb](https://colab.research.google.com/github/DED015/ppe-cv-coursework/blob/main/notebooks/01_data_and_training.ipynb) (открыть в Colab) - подготовка объединенного датасета `SH17` + `Construction-PPE`, генерация ROI-кропов и обучение `YOLO26s`.
2. [02_ablation_and_benchmarks.ipynb](https://colab.research.google.com/github/DED015/ppe-cv-coursework/blob/main/notebooks/02_ablation_and_benchmarks.ipynb) (открыть в Colab) - абляционное исследование 4 конфигураций (`Baseline` / `SAHI` / `Pose-ROI Cascade` / `Full Hybrid + Qwen3-VL`).
3. [03_video_pipeline_and_gradio_demo.ipynb](https://colab.research.google.com/github/DED015/ppe-cv-coursework/blob/main/notebooks/03_video_pipeline_and_gradio_demo.ipynb) (открыть в Colab) - запуск видеоаналитики и интерактивного веб-демо на `Gradio`.

## Пояснительная записка (LaTeX / Overleaf)

Исходники пояснительной записки находятся в [report/main.tex](report/main.tex) и [report/references.bib](report/references.bib). Подробная инструкция по сборке в Overleaf (компилятор `XeLaTeX`) сохранена в [report/OVERLEAF_GUIDE.md](report/OVERLEAF_GUIDE.md).
