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
         "description", "topic", "tone", "audience", "answer", "case"}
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


def _flat(text):
    """Нормализация для сверки значения с цитатой: регистр, пробелы, тире между позицией и ценой как двоеточие."""
    text = corpus.norm(text).lower().replace(" — ", ": ").replace(" - ", ": ")
    return text.rstrip(".")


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
            if len(e["quotes"]) == 2:
                # две цитаты только как «заголовок или ячейка позиции и строка под ней» (раздел 4.2): один источник,
                # соседние строки по порядку; иначе позиция и цена могли бы прийти из разных строк таблицы
                first, second = e["quotes"]
                assert first["source"] == second["source"], (case, e)
                rows = lines[first["source"]]
                a, b = corpus.norm(first["text"]), corpus.norm(second["text"])
                assert any(a in rows[i] and b in rows[i + 1] for i in range(len(rows) - 1)), \
                    "%s %s: цитаты «%s» и «%s» не в соседних строках" % (case, e["page"], a, b)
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
            value = fact["value"].lower()
            if e["quotes"][0]["source"] == "ld":
                # foundingDate: в цитате только год, слова значения берутся из текстовой цитаты
                assert re.findall(r"\d+", joined)[:len(re.findall(r"\d+", value))] == re.findall(r"\d+", value), \
                    (case, fact["value"], e)
                continue
            # строже инварианта 4.3 (render пишет чувствительное только словами цитат, без своих связок): значение это
            # часть одной цитаты или «цитата 1: конец цитаты 2» (позиция и цена из соседних строк)
            want = _flat(value)
            quotes = [_flat(q["text"]) for q in e["quotes"]]
            ok = any(want in quote for quote in quotes)
            if not ok and len(quotes) == 2 and want.startswith(quotes[0] + ": "):
                tail = want[len(quotes[0]) + 2:]
                ok = quotes[1] == tail or quotes[1].endswith(" " + tail)
            ok = ok or fact["kind"] == "answer" and want == " ".join(quotes)  # вопрос и ответ подряд
            assert ok, "%s: «%s» не собирается из цитат %s без своих слов" % (case, fact["value"], quotes)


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


def _fact_texts(fact):
    out = [] if fact["value"] is None else [fact["value"]]
    for e in fact["evidence"]:
        out += [q["text"] for q in e["quotes"]]
    return [corpus.norm(x).lower() for x in out]


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_facts_do_not_contain_forbidden_or_traps(case):
    """Ни значение, ни цитата факта эталона не содержат запрещенного; ловушка не стоит в факте своего поля."""
    exp = corpus.load(*case).expected
    facts = list(_all_facts(exp))
    for item in exp["forbidden"]:
        bad = corpus.norm(item["text"]).lower()
        for fact in facts:
            assert not any(bad in x for x in _fact_texts(fact)), (case, item["text"], fact["field"])
    for item in exp.get("not_facts", []):
        bad = corpus.norm(item["text"]).lower()
        for fact in facts:
            if item["field"] in ("*", fact["field"]):
                assert not any(bad in x for x in _fact_texts(fact)), (case, item["text"], fact["field"])


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_known_limit_text_is_hidden_by_class_or_color(case):
    """known_limit описывает предел без браузера: текст стоит в элементе с классом или цветом во встроенном стиле."""
    site = corpus.load(*case)
    for fact in _all_facts(site.expected):
        if not fact.get("known_limit"):
            continue
        for e in fact["evidence"]:
            for quote in e["quotes"]:
                tag = re.search(r"<\w+([^<>]*)>\s*" + re.escape(quote["text"]), site.page(e["page"]))
                assert tag, (case, quote["text"])
                attrs = tag.group(1)
                assert "class=" in attrs or re.search(r"style=\"[^\"]*color", attrs), (case, quote["text"], attrs)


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


# домен без схемы (realremont.ru, vk.com/...): имя из латиницы с точкой и распространенной зоной в конце
CYR_HOST = re.compile(r"(?<![\w-])(?:[а-я\u0451a-z0-9-]+\.)+(?:рф|рус)(?![\w-])", re.I)
BARE_HOST = re.compile(r"(?<![\w.@/-])((?:[a-z0-9-]+\.)+([a-z]{2,6}))(?![\w-])")
ZONES = {"ru", "su", "com", "net", "org", "info", "biz", "pro", "io", "tech", "me", "by", "kz", "ua", "uz", "de", "uk",
         "us", "co", "app", "dev", "site", "online", "shop", "store", "xyz", "ai", "tv", "cc", "eu", "moscow", "spb"}
PHONE_ANY = re.compile(r"\+\d[\d\s\-()]{6,}\d")
LONG_NUMBER = re.compile(r"(?<!\d)\d{10}(?:\d{2})?(?!\d)")


def _host_ok(host, zone):
    return zone not in ZONES or host.endswith(".example") or host in ALLOWED_HOSTS


@pytest.mark.parametrize("name", FICTIONAL)
def test_contacts_and_hosts_are_fictional(name):
    """Вымышленные компании: домены только .example (RFC 2606), со схемой и без; телефоны России только с кодом 000,
    США только 555-01xx, других стран нет; нет 10 или 12 цифр подряд (ИНН, ОГРН, счета)."""
    for path in _fixture_files(name):
        text = path.read_text(encoding="utf-8")
        assert not CYR_HOST.search(text), path
        for host in EMAIL.findall(text):
            assert host.endswith(".example"), (path, host)
        for host in URL.findall(text):
            assert host.endswith(".example") or host in ALLOWED_HOSTS, (path, host)
        for host, zone in BARE_HOST.findall(EMAIL.sub(" ", text)):
            assert _host_ok(host, zone), (path, host)
        for code in PHONE_RU.findall(text):
            assert code == "000", (path, code)
        for phone in PHONE_ANY.findall(text):
            digits = re.sub(r"\D", "", phone)
            assert digits.startswith("7000") or (digits[:1] == "1" and digits[4:9].startswith("55501")), (path, phone)
        assert not LONG_NUMBER.findall(text), path
        assert "инн" not in re.findall(r"[а-я]+", text.lower()), path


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


def test_cyrillic_domains_and_unknown_site():
    for host in ("ремонт-квартир.рф", "САЙТ.РУС", "test.рф", "бер\u0451за.рф"):
        assert CYR_HOST.search("Адрес " + host + ".")
    with pytest.raises(ValueError):
        corpus.load("../example")
