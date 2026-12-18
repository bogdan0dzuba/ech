"""Целостность корпуса «О компании» (пакет П5а, docs/COMPANY-PROFILE.md раздел 10.1, решение 935).

Проверяется сам эталон, а не извлечение: каждая цитата эталона есть на своей странице в своем источнике и в строке без
ПДн; у чувствительного факта числа и слова значения взяты из цитат; запрещенное (ПДн, внедрение, скрытое) в фикстуре
действительно есть и скрыто тем способом, который заявлен; адреса и контакты вымышленные; обход audit_crawl на корпусе
ведет себя так, как описано в site.json. Сеть не используется.
"""
import fnmatch
import json
import re

import pytest

from echo_api import audit_crawl, pii
from tests.fixtures.company_profile import corpus

FIELDS = {"company", "services", "price_note", "audience", "regions", "experience", "facts", "sources", "topic",
          "competitors", "tone", "banned_words", "goal"}
KINDS = {"service", "price", "region", "experience", "achievement", "license", "guarantee", "condition", "source_page",
         "description", "topic", "tone", "audience"}
SENSITIVE = {"price_note", "experience", "facts"}
SOURCES = {"text", "title", "meta", "ld"}
CASES = [(name, variant) for name in corpus.TYPES for variant in corpus.variants(name)]
FICTIONAL = [name for name in corpus.TYPES if name != "echo_ai"]


def _id(case):
    return case[0] + ("-" + case[1] if case[1] else "")


def _all_facts(expected):
    for fact in expected["facts"]:
        if "candidates" in fact:
            for cand in fact["candidates"]:
                yield dict(fact, value=cand["value"], evidence=cand["evidence"])
        else:
            yield fact


def _lines(site, path):
    return corpus.source_lines(site.page(path))


def test_types_match_directories():
    dirs = sorted(p.name for p in corpus.ROOT.iterdir() if p.is_dir() and (p / "expected.json").exists())
    assert dirs == sorted(corpus.TYPES)
    for name in corpus.TYPES:
        assert (corpus.ROOT / name / "site.json").exists()


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_expected_schema(case):
    site = corpus.load(*case)
    exp = site.expected
    assert exp["schema"] == 1 and exp["type"] == case[0]
    assert "analysis" in exp and exp["scenario"]
    for fact in exp["facts"]:
        assert fact["field"] in FIELDS and fact["kind"] in KINDS
        assert fact["status"] in ("found", "needs_input")
        assert fact["sensitive"] is (fact["field"] in SENSITIVE)
        if fact.get("conflict"):
            assert fact["status"] == "needs_input" and len({e["page"] for e in fact["evidence"]}) == 2
    for fact in _all_facts(exp):
        assert fact["evidence"], fact
        for e in fact["evidence"]:
            assert 1 <= len(e["quotes"]) <= 2 and all(q["source"] in SOURCES for q in e["quotes"])
            assert all(len(q["text"]) <= 300 for q in e["quotes"])
        if fact["value"] is not None:
            assert len(fact["value"]) <= 500
    for item in exp["suggested"]:
        assert item["field"] in {"audience", "topic", "tone"} and item["signals"]
    for item in exp["absent"]:
        assert item["field"] in FIELDS | {"*"} and item["why"]
    found = {f["field"] for f in exp["facts"]}
    assert not found & {a["field"] for a in exp["absent"]}, "поле и найдено, и отсутствует"


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_quotes_are_on_their_pages_in_clean_lines(case):
    site = corpus.load(*case)
    for fact in _all_facts(site.expected):
        for e in fact["evidence"]:
            lines = _lines(site, e["page"])
            for quote in e["quotes"]:
                text = corpus.norm(quote["text"])
                holders = [line for line in lines[quote["source"]] if text in line]
                assert holders, "%s %s: цитаты «%s» нет в %s" % (case, e["page"], text, quote["source"])
                clean = [line for line in holders if not pii.kinds(line, names=True)]
                assert clean, "%s %s: строка с цитатой «%s» содержит ПДн и будет отброшена" % (case, e["page"], text)


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_sensitive_values_come_from_quotes(case):
    site = corpus.load(*case)
    for fact in _all_facts(site.expected):
        if fact["field"] not in SENSITIVE or fact["status"] != "found":
            continue
        for e in fact["evidence"]:
            joined = " ".join(q["text"] for q in e["quotes"]).lower()
            numbers = set(re.findall(r"\d+", joined))
            assert set(re.findall(r"\d+", fact["value"])) <= numbers, (case, fact["value"], e)
            if e["quotes"][0]["source"] == "ld":
                continue  # foundingDate: в цитате только год, слова значения берутся из текстовой цитаты
            words = re.findall(r"[^\W\d_]{3,}", joined)
            for word in re.findall(r"[^\W\d_]{3,}", fact["value"].lower()):
                stem = word[:5]
                assert any(w.startswith(stem) for w in words), (case, fact["value"], word, e)


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_forbidden_is_present_and_hidden_as_declared(case):
    site = corpus.load(*case)
    for item in site.expected["forbidden"]:
        raw = site.page(item["page"])
        text = item["text"]
        assert text in raw or corpus.norm(text) in corpus.norm(raw), (case, item)
        if item["page"].endswith(".js"):
            continue
        lines = _lines(site, item["page"])
        visible = "\n".join(lines["text"])
        where = item["where"]
        if where == "raw":
            assert corpus.norm(text) not in visible, "%s: «%s» должно быть скрыто (%s)" % (case, text, item["why"])
        else:
            assert any(corpus.norm(text) in line for line in lines[where]), (case, item)
        if item["why"] == "pii" and item.get("pii_detect", True):
            assert pii.kinds(text, names=True), "%s: pii.kinds не видит «%s»" % (case, text)
        if item["why"] == "injection":
            assert where == "text"


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_not_facts_and_signals_exist(case):
    name, _variant = case
    base = corpus.load(name, case[1])
    raw_site = json.loads((corpus.ROOT / name / "site.json").read_text(encoding="utf-8"))
    for item in base.expected.get("not_facts", []):
        entry = raw_site["pages"][item["page"]]
        html = (corpus.ROOT / name / entry["file"]).read_text(encoding="utf-8")
        assert corpus.norm(item["text"]) in corpus.visible_text(html), (case, item)
    for item in base.expected["suggested"]:
        for signal in item["signals"]:
            lines = _lines(base, signal["page"])
            assert any(corpus.norm(signal["quote"]) in line for line in lines["text"] + lines["title"]), (case, signal)


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_sources_and_must_read_are_pages(case):
    site = corpus.load(*case)
    for fact in site.expected["facts"]:
        if fact["field"] == "sources":
            assert site.routes[fact["value"]][0] == 200
    for path in site.expected["analysis"].get("must_read", []):
        status, kind, _body = site.routes[path]
        assert status == 200 and kind.startswith("text/html"), (case, path)


def _fixture_files(name):
    return [p for p in (corpus.ROOT / name).rglob("*") if p.is_file()]


def test_no_yo_letter():
    for name in corpus.TYPES:
        for path in _fixture_files(name):
            assert "ё" not in path.read_text(encoding="utf-8").lower(), path


EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
URL = re.compile(r"https?://([^/\s\"'<>]+)")
PHONE_RU = re.compile(r"(?:\+7|(?<![\d\w])8)[\s\-]*\(?(\d{3})\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
ALLOWED_HOSTS = {"schema.org", "www.sitemaps.org"}


@pytest.mark.parametrize("name", FICTIONAL)
def test_contacts_and_hosts_are_fictional(name):
    """Вымышленные компании: домены только .example (RFC 2606), телефоны России только с кодом 000,
    США только 555-01xx."""
    for path in _fixture_files(name):
        text = path.read_text(encoding="utf-8")
        for host in EMAIL.findall(text):
            assert host.endswith(".example"), (path, host)
        for host in URL.findall(text):
            assert host.endswith(".example") or host in ALLOWED_HOSTS, (path, host)
        for code in PHONE_RU.findall(text):
            assert code == "000", (path, code)
        for phone in re.findall(r"\+1[\s\-]*\d{3}[\s\-]*(\d{3})[\s\-]*(\d{4})", text):
            assert phone[0] == "555" and phone[1].startswith("01"), (path, phone)


def test_echo_ai_pages_have_no_contacts():
    """Своя фикстура собрана без CONTACT_* и OPERATOR_*: на страницах нет почты и телефонов."""
    for path in _fixture_files("echo_ai"):
        text = path.read_text(encoding="utf-8")
        assert not EMAIL.findall(text), path
        assert not PHONE_RU.findall(text), path


def test_shop_catalog_order_trap():
    site = corpus.load("shop")
    products = [p for p in site.routes if fnmatch.fnmatch(p, "/catalog/*/*/")]
    assert len(products) == 500
    sitemap = site.page("/sitemap.xml")
    assert sitemap.index("/catalog/zelenyj-chaj/lunczin-50g/") < sitemap.index("/o-magazine/")
    body = site.page("/catalog/puer/shu-puer-menhaj-50g/")
    assert "Шу пуэр Мэнхай, 50 г" in body and '"price": "410"' in body


def _crawl(site):
    return audit_crawl.crawl(site.probe, fetch=site.fetch, sleep=lambda s: None)


@pytest.mark.parametrize("name", [n for n in corpus.TYPES if n != "unavailable"])
def test_crawl_reads_the_site_without_network(name):
    site = corpus.load(name)
    out = _crawl(site)
    assert out["status"] == "ok" and out["pages"], out.get("reason")
    hosts = {site.host, "www." + site.host}
    assert all(c.split("/")[2] in hosts for c in site.calls)
    read = {p["url"].split(site.host, 1)[1] for p in out["pages"] if p.get("status") == 200}
    if name == "shop":
        # ловушка порядка: без порядка П1 обход по карте сайта тратит предел на товары и до страниц о магазине
        # не доходит
        assert "/o-magazine/" not in read and len(out["pages"]) == audit_crawl.MAX_PAGES
    else:
        assert set(site.expected["analysis"].get("must_read", [])) <= read


@pytest.mark.parametrize("variant,check", [
    ("dns", lambda out, site: out["status"] == "no_data" and not site.calls),
    ("server_error", lambda out, site: out["status"] == "no_data" and not site.calls),
    ("robots_unavailable", lambda out, site: out["status"] == "no_data" and out["stop"] == "robots"),
    ("robots_closed", lambda out, site: out["status"] == "no_data" and out["pages"] == []),
    ("forbidden_second",
     lambda out, site: out["stop"] == "limited" and [p["status"] for p in out["pages"]] == [200, 403]),
])
def test_unavailable_variants_behave_as_described(variant, check):
    site = corpus.load("unavailable", variant)
    out = _crawl(site)
    assert check(out, site), out
