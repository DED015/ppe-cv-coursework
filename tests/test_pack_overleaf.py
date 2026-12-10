"""Локальные юнит-тесты валидатора LaTeX и упаковщика Overleaf."""

from __future__ import annotations

import zipfile
from pathlib import Path

from scripts.pack_overleaf import pack_overleaf_zip, validate_report


def test_validate_and_pack_minimal_report(tmp_path: Path) -> None:
    rep_dir = tmp_path / "report"
    (rep_dir / "images").mkdir(parents=True)
    (rep_dir / "images" / "arch.png").write_bytes(b"PNGDATA")
    (rep_dir / "gost-r-7.0.100-2018.bst").write_text("% bst stub\n", encoding="utf-8")

    bib_entries = "\n".join(
        f"@article{{ref{i}, author={{Author {i}}}, title={{Paper {i}}}, year={{2025}}}}"
        for i in range(1, 13)
    )
    (rep_dir / "references.bib").write_text(bib_entries, encoding="utf-8")

    cites = ",".join(f"ref{i}" for i in range(1, 13))
    tex = (
        "\\newcommand{\\CourseworkTopic}{Тестовая тема}\n"
        "\\newcommand{\\StudentFullName}{Иванов Иван Иванович}\n"
        "\\newcommand{\\StudentGroup}{ВИШ-301}\n"
        "\\newcommand{\\SupervisorFullName}{Петров П. П.}\n"
        "\\newcommand{\\SupervisorPosition}{доцент, к.т.н.}\n"
        "\\begin{document}\n"
        f"Ссылка \\cite{{{cites}}} и рисунок \\ref{{fig:arch}}.\n"
        "\\includegraphics{images/arch.png}\\label{fig:arch}\n"
        "\\end{document}\n"
    )
    (rep_dir / "main.tex").write_text(tex, encoding="utf-8")

    res = validate_report(rep_dir, strict_submission=True)
    assert res.ok, res.errors
    assert len(res.cited_keys) == 12

    zip_path = tmp_path / "overleaf.zip"
    packed = pack_overleaf_zip(rep_dir, zip_path)
    assert packed == 4
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert {"main.tex", "references.bib", "gost-r-7.0.100-2018.bst", "images/arch.png"} == names


def test_validate_catches_missing_cite_ref_and_image(tmp_path: Path) -> None:
    rep_dir = tmp_path / "report"
    rep_dir.mkdir()
    (rep_dir / "gost-r-7.0.100-2018.bst").write_text("% bst\n", encoding="utf-8")
    (rep_dir / "references.bib").write_text("@article{ok1, title={Ok}}\n", encoding="utf-8")
    (rep_dir / "main.tex").write_text(
        "\\cite{ok1,missing_key} \\verb|\\cite{ignored_key}| \\ref{missing_lbl} \\includegraphics{images/nope.png}\n",
        encoding="utf-8",
    )

    res = validate_report(rep_dir, strict_submission=False)
    assert not res.ok
    assert "missing_key" in res.missing_citations
    assert "ignored_key" not in res.missing_citations
    assert "missing_lbl" in res.missing_refs
    assert "images/nope.png" in res.missing_images
