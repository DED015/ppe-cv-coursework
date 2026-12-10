"""Валидатор LaTeX-проекта (ГОСТ/ТЗ ВИШ РУТ МИИТ) и упаковщик архива для Overleaf."""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Set


CITE_RE = re.compile(r"\\cite(?:\[[^\]]*\])?\{([^}]+)\}")
LABEL_RE = re.compile(r"\\label\{([^}]+)\}")
REF_RE = re.compile(r"\\(?:ref|eqref|pageref)\{([^}]+)\}")
APP_LABEL_RE = re.compile(r"\\CourseAppendix\{[^}]*\}\{[^}]*\}\{([^}]+)\}")
LST_LABEL_RE = re.compile(r"label\s*=\s*\{?([a-zA-Z0-9_:-]+)\}?")
IMG_RE = re.compile(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}")
BIB_KEY_RE = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,")
PLACEHOLDER_RE = re.compile(
    r"\\newcommand\{\\(CourseworkTopic|StudentFullName|StudentGroup|SupervisorFullName|SupervisorPosition)\}\{([^}]*)\}"
)

DEFAULT_PLACEHOLDERS = {
    "НАЗВАНИЕ ТЕМЫ КУРСОВОЙ РАБОТЫ",
    "Фамилия Имя Отчество",
    "Номер группы",
    "Фамилия И. О.",
    "Должность, учёная степень и звание",
}


@dataclass
class ValidationReport:
    bib_keys: Set[str] = field(default_factory=set)
    cited_keys: Set[str] = field(default_factory=set)
    missing_citations: Set[str] = field(default_factory=set)
    unused_bib_keys: Set[str] = field(default_factory=set)
    defined_labels: Set[str] = field(default_factory=set)
    missing_refs: Set[str] = field(default_factory=set)
    missing_images: List[str] = field(default_factory=list)
    unfilled_title_fields: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


VERB_RE = re.compile(r"\\verb([^a-zA-Z\s]).*?\1")


def strip_latex_comments(tex: str) -> str:
    """Удаляет LaTeX-комментарии и литералы \\verb|...| перед анализом ссылок."""
    cleaned_lines: List[str] = []
    for line in tex.splitlines():
        out = []
        i = 0
        while i < len(line):
            if line[i] == "%" and (i == 0 or line[i - 1] != "\\"):
                break
            out.append(line[i])
            i += 1
        cleaned_lines.append("".join(out))
    return VERB_RE.sub("", "\n".join(cleaned_lines))


def validate_report(report_dir: Path, strict_submission: bool = False) -> ValidationReport:
    """Проверяет целостность main.tex, references.bib, меток и рисунков."""
    rep = ValidationReport()
    main_tex = report_dir / "main.tex"
    bib_file = report_dir / "references.bib"
    bst_file = report_dir / "gost-r-7.0.100-2018.bst"

    for req_file in (main_tex, bib_file, bst_file):
        if not req_file.exists():
            rep.errors.append(f"Отсутствует обязательный файл шаблона: {req_file.name}")

    if not main_tex.exists() or not bib_file.exists():
        return rep

    tex_raw = main_tex.read_text(encoding="utf-8")
    tex = strip_latex_comments(tex_raw)
    bib = bib_file.read_text(encoding="utf-8")

    # 1. Библиография
    rep.bib_keys = set(BIB_KEY_RE.findall(bib))
    for match in CITE_RE.findall(tex):
        for key in match.split(","):
            k = key.strip()
            if k:
                rep.cited_keys.add(k)

    rep.missing_citations = rep.cited_keys - rep.bib_keys
    rep.unused_bib_keys = rep.bib_keys - rep.cited_keys

    if rep.missing_citations:
        rep.errors.append(f"Неизвестные ключи цитирования: {sorted(rep.missing_citations)}")

    bib_count = len(rep.cited_keys) if strict_submission else len(rep.bib_keys)
    if bib_count < 10 or bib_count > 40:
        msg = (
            f"Нарушено требование ТЗ по числу источников (нужно 10..40): "
            f"в references.bib={len(rep.bib_keys)}, процитировано={len(rep.cited_keys)}"
        )
        if strict_submission:
            rep.errors.append(msg)
        else:
            rep.warnings.append(msg)

    if rep.unused_bib_keys:
        rep.warnings.append(
            f"В references.bib есть непроцитированные записи ({len(rep.unused_bib_keys)}): "
            f"{sorted(rep.unused_bib_keys)[:8]}"
        )

    # 2. Метки и перекрестные ссылки
    rep.defined_labels = (
        set(LABEL_RE.findall(tex))
        | set(APP_LABEL_RE.findall(tex))
        | set(LST_LABEL_RE.findall(tex))
    )
    referenced = set(REF_RE.findall(tex))
    rep.missing_refs = referenced - rep.defined_labels
    if rep.missing_refs:
        rep.errors.append(f"Битые перекрестные ссылки (нет \\label): {sorted(rep.missing_refs)}")

    # 3. Рисунки
    for img_rel in IMG_RE.findall(tex):
        img_path = report_dir / img_rel.strip()
        if not img_path.exists():
            # Проверяем стандартные расширения LaTeX
            found = any(img_path.with_suffix(ext).exists() for ext in (".png", ".pdf", ".jpg", ".jpeg"))
            if not found:
                rep.missing_images.append(img_rel.strip())
    if rep.missing_images:
        rep.errors.append(f"Не найдены файлы рисунков: {rep.missing_images}")

    # 4. Реквизиты титульного листа
    for cmd_name, cmd_val in PLACEHOLDER_RE.findall(tex):
        if cmd_val.strip() in DEFAULT_PLACEHOLDERS or not cmd_val.strip():
            rep.unfilled_title_fields.append(cmd_name)
    if rep.unfilled_title_fields:
        msg = f"Не заполнены реквизиты титульного листа: {rep.unfilled_title_fields}"
        if strict_submission:
            rep.errors.append(msg)
        else:
            rep.warnings.append(msg)

    return rep


def pack_overleaf_zip(report_dir: Path, output_zip: Path) -> int:
    """Упаковывает файлы отчета в чистый ZIP-архив для загрузки в Overleaf."""
    excluded_suffixes = {
        ".aux", ".bbl", ".blg", ".fdb_latexmk", ".fls", ".log", ".out", ".toc", ".synctex.gz", ".json"
    }
    excluded_names = {"OVERLEAF_GUIDE.md", "coursework-example.pdf"}

    output_zip.parent.mkdir(parents=True, exist_ok=True)
    added = 0
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(report_dir.rglob("*")):
            if path.is_dir():
                continue
            if path.suffix.lower() in excluded_suffixes or path.name in excluded_names:
                continue
            rel = path.relative_to(report_dir)
            zf.write(path, arcname=rel.as_posix())
            added += 1
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description="Валидация LaTeX-отчета и упаковка для Overleaf")
    parser.add_argument("--report-dir", type=Path, default=Path("report"))
    parser.add_argument("--output", type=Path, default=Path("overleaf_upload.zip"))
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Строгий режим сдачи (требует 10..40 процитированных источников и заполненный титульник)",
    )
    parser.add_argument("--no-zip", action="store_true", help="Только валидация без создания zip")
    args = parser.parse_args()

    rep = validate_report(args.report_dir, strict_submission=args.strict)
    print(f"BibTeX entries: {len(rep.bib_keys)} | Cited in main.tex: {len(rep.cited_keys)}")
    print(f"Labels defined: {len(rep.defined_labels)}")

    for w in rep.warnings:
        print(f"[WARN] {w}")
    for e in rep.errors:
        print(f"[ERROR] {e}", file=sys.stderr)

    if not rep.ok:
        return 1

    if not args.no_zip:
        count = pack_overleaf_zip(args.report_dir, args.output)
        print(f"[OK] Packed {count} files into {args.output}")
    else:
        print("[OK] Validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
