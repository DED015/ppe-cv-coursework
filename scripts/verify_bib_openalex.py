"""Скрипт программной верификации DOI-источников через открытый API OpenAlex.

Проверяет существование DOI в OpenAlex (https://api.openalex.org), выводит
авторов, название, журнал, год, том/выпуск/страницы и число цитирований,
а также может проверять все поля doi в файле report/references.bib.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional


OPENALEX_BASE = "https://api.openalex.org/works/"


def fetch_openalex_by_doi(doi: str, timeout: float = 15.0) -> Optional[Dict[str, Any]]:
    """Запрашивает метаданные публикации в OpenAlex по DOI."""
    clean_doi = doi.strip().removeprefix("https://doi.org/").removeprefix("http://doi.org/")
    encoded = urllib.parse.quote(f"https://doi.org/{clean_doi}", safe="")
    url = f"{OPENALEX_BASE}{encoded}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PPECourseworkBibVerifier/1.0 (mailto:student@rut-miit.ru)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[ERROR] DOI {clean_doi}: {exc}", file=sys.stderr)
        return None

    authors = [
        a.get("author", {}).get("display_name", "")
        for a in data.get("authorships", [])
        if a.get("author", {}).get("display_name")
    ]
    primary_loc = data.get("primary_location") or {}
    source = primary_loc.get("source") or {}
    biblio = data.get("biblio") or {}
    return {
        "doi": clean_doi,
        "openalex_id": data.get("id"),
        "title": data.get("display_name"),
        "year": data.get("publication_year"),
        "authors": authors,
        "venue": source.get("display_name"),
        "issn": source.get("issn_l"),
        "volume": biblio.get("volume"),
        "issue": biblio.get("issue"),
        "first_page": biblio.get("first_page"),
        "last_page": biblio.get("last_page"),
        "cited_by_count": data.get("cited_by_count", 0),
        "type": data.get("type"),
    }


def extract_dois_from_bib(bib_path: Path) -> List[str]:
    """Извлекает все значения поля doi из BibTeX-файла."""
    text = bib_path.read_text(encoding="utf-8")
    pattern = re.compile(r"\bdoi\s*=\s*[\{\"]([^\}\"]+)[\}\"]", re.IGNORECASE)
    return [m.group(1).strip().replace(r"\_", "_") for m in pattern.finditer(text)]


def main() -> int:
    parser = argparse.ArgumentParser(description="Проверка DOI через OpenAlex API")
    parser.add_argument("--bib", type=Path, help="Путь к файлу references.bib")
    parser.add_argument("--dois", nargs="*", help="Список DOI для прямой проверки")
    parser.add_argument("--out-json", type=Path, help="Сохранить сводку в JSON")
    args = parser.parse_args()

    dois: List[str] = []
    if args.bib:
        dois.extend(extract_dois_from_bib(args.bib))
    if args.dois:
        dois.extend(args.dois)

    if not dois:
        print("Не указаны DOI (передайте --bib или --dois).", file=sys.stderr)
        return 1

    results: List[Dict[str, Any]] = []
    failed = 0
    for doi in dois:
        meta = fetch_openalex_by_doi(doi)
        if meta is None:
            failed += 1
            continue
        results.append(meta)
        auth_preview = ", ".join(meta["authors"][:3]) + (" et al." if len(meta["authors"]) > 3 else "")
        pages = (
            f"{meta['first_page']}-{meta['last_page']}"
            if meta.get("first_page") and meta.get("last_page")
            else str(meta.get("first_page") or "")
        )
        print(
            f"[OK] {meta['doi']} | {meta['year']} | cites={meta['cited_by_count']} | "
            f"{auth_preview} | {meta['title']} // {meta['venue']} "
            f"vol={meta['volume']} no={meta['issue']} p={pages}"
        )

    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(
            json.dumps(results, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    print(f"\nVerified: {len(results)}/{len(dois)} (failed={failed})")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
