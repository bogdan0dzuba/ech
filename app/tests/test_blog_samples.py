"""Общие образцы импорта и блога на поддомене (Issue #620, A12-02, A10-03): что принимает импорт, собирает генератор.

Образцы: site/test/fixtures/client-articles (файлы статей). Этот тест разбирает их настоящим импортом (`parse_article`,
разметка `mdrender`) и сверяет итог с site/test/fixtures/client-articles.json: в нем ровно то, что сервер отдал бы в
выгрузке текстов блога (`echo_api.blog.articles`: slug, title, description, date, html, sha256). Генератор
(site/test/client-blog.test.mjs) собирает блог из того же JSON и проверяет, что каждая принятая импортом статья вышла
страницей, а html страницы равен html карточки. Правила формата генератор больше не повторяет: он собирает то, что
принял импорт, поэтому расхождение правил (title 61 знак, updated раньше date, описание 200 знаков, буква U+0451)
блог не останавливает.

Сменили образцы или разметку: `ECHO_REGEN_BLOG_SAMPLES=1 pytest tests/test_blog_samples.py` перезапишет JSON.
"""
import json
import os
from pathlib import Path

import pytest

from echo_api.publishing.importer import ImportFileError, parse_article

FIXTURES = Path(__file__).resolve().parents[2] / "site" / "test" / "fixtures"
SAMPLES = FIXTURES / "client-articles"
EXPECTED = FIXTURES / "client-articles.json"


def compute() -> dict:
    out = {"articles": [], "drafts": [], "rejected": []}
    for path in sorted(SAMPLES.rglob("*.md")):
        rel = path.relative_to(SAMPLES).as_posix()
        try:
            a = parse_article(path, SAMPLES)
        except ImportFileError as e:
            out["rejected"].append({"file": rel, "error": str(e)})
            continue
        if a.status != "published":
            out["drafts"].append(rel)
            continue
        out["articles"].append({"file": rel, "slug": a.slug, "title": a.title, "description": a.description,
                                "date": a.date.isoformat(), "html": a.html, "sha256": a.content_sha256})
    return out


def test_shared_samples_match_import():
    data = compute()
    if os.getenv("ECHO_REGEN_BLOG_SAMPLES") == "1":
        EXPECTED.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    assert expected == data, "образцы или разметка изменились: ECHO_REGEN_BLOG_SAMPLES=1 pytest tests/test_blog_samples.py"


def test_samples_cover_audit_cases():
    """Случаи аудита A12-02 импорт принимает: значит, генератор обязан их собрать (проверяет client-blog.test.mjs)."""
    data = compute()
    slugs = {a["slug"] for a in data["articles"]}
    assert {"title-61", "updated-ranshe", "opisanie-200", "bukva-yo", "ssylki"} <= slugs
    long_title = next(a for a in data["articles"] if a["slug"] == "title-61")
    assert len(long_title["title"]) == 61
    assert [r["file"] for r in data["rejected"]] == ["2026-12/10-bez-title.md"]
    assert data["drafts"] == ["2026-12/03-chernovik.md"]


@pytest.mark.parametrize("needle", ["evil.example", "tracker.example"])
def test_hostile_links_sample_has_no_live_foreign_link(needle):
    """A10-03: ссылка, которую разборщик карточки оставил текстом, в html нигде не становится ссылкой; картинка с чужого
    адреса остается картинкой (адрес показывает карточка, см. test_articles: изображение с адресом)."""
    html = next(a["html"] for a in compute()["articles"] if a["slug"] == "ssylki")
    if needle == "evil.example":
        assert 'href="https://evil.example' not in html and "evil.example\"" not in html
    else:
        assert 'src="https://tracker.example/pixel.png"' in html


def test_safe_url_shared_probes():
    """safe_url сервера и safeUrl генератора (site/lib/blog.mjs) отвечают одинаково на общем наборе проб (A10-03)."""
    from echo_api.publishing.mdrender import safe_url

    probes = json.loads((FIXTURES / "url-probes.json").read_text(encoding="utf-8"))["probes"]
    assert len(probes) >= 20
    for url, ok in probes:
        assert safe_url(url) is ok, url
