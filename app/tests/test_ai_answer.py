"""Разбор ответов нейросетей обычным кодом (Issue #659, docs/AI-VISIBILITY.md, 3.5): набор поддельных ответов.

Чистые функции без сети и базы. Главное, что проверяется: ложные совпадения (`shop.ru` в `workshop.ru`, поддомены
чужих сайтов, название внутри адреса), кириллица в обеих записях, «ё», кавычки, дефисы, организационная форма, пустой
и обрезанный ответ (это «нет данных», а не «не упомянут»)."""
import json
import time

import pytest

from echo_api import ai_answer as aa
from echo_api import audit_ai, audit_service
from echo_api import domain_names as dn

C = aa.Competitor


def run(text, citations=None, **kw):
    kw.setdefault("domains", ["shop.ru"])
    return aa.analyze(text, citations, **kw)


# --- домены и IDNA 2008 ------------------------------------------------------------------------------------------

def test_idna_2008_differs_from_python_codec_for_sharp_s():
    """Кодек Python (IDNA 2003) превращает «ß» в «ss»; IDNA 2008 оставляет букву и дает punycode регистратора."""
    assert dn.ascii_domain("straße.de") == "xn--strae-oqa.de"
    assert "straße.de".encode("idna").decode() == "strasse.de"  # прежний код: другой адрес
    assert dn.name_forms("straße.de") == ["straße.de", "xn--strae-oqa.de"]
    for text in ("см. straße.de", "см. xn--strae-oqa.de"):
        assert dn.find_mention(text, "straße.de")[0] is True
    assert dn.find_mention("см. strasse.de", "straße.de") == (False, False)  # другой домен


def test_cyrillic_domain_in_both_forms_and_any_case():
    assert dn.name_forms("Пример.РФ") == ["xn--e1afmkfd.xn--p1ai", "пример.рф"]
    for text in ("сайт пример.рф", "сайт ПРИМЕР.РФ", "сайт xn--e1afmkfd.xn--p1ai", "https://пример.рф/о-нас"):
        assert dn.find_mention(text, "пример.рф")[0] is True, text
    assert dn.find_mention("https://xn--e1afmkfd.xn--p1ai/", "Пример.РФ") == (True, True)
    assert dn.find_mention("непример.рф", "пример.рф") == (False, False)
    assert dn.find_mention("пример.рфа", "пример.рф") == (False, False)
    assert dn.display_domain("xn--e1afmkfd.xn--p1ai") == "пример.рф"


@pytest.mark.parametrize("bad", [None, 5, "", "shop", "shop.ru\n", "a b.ru", "shop..ru", "-shop.ru", "10.0.0.1",
                                 "a" * 64 + ".ru", "x" * 300, "xn--zz.ru", "shop.ru/x", "http://shop.ru"])
def test_bad_domains_are_refused(bad):
    with pytest.raises(ValueError):
        dn.ascii_domain(bad)


@pytest.mark.parametrize("text", [
    "workshop.ru", "myshop.ru", "shop.ruu", "shop.ru.evil.example", "https://shop.ru.evil.example/x", "shop-ru",
    "blog.shop.ru", "shop.ru-sale.com", "xshop.ru", "_shop.ru", "shop.rus",
])
def test_false_domain_matches_are_not_mentions(text):
    assert dn.find_mention(text, "shop.ru") == (False, False), text


def test_true_domain_mentions_with_punctuation_and_scheme():
    assert dn.find_mention("Заходите на shop.ru.", "shop.ru") == (True, False)  # точка конца фразы
    assert dn.find_mention("(shop.ru), «shop.ru»", "shop.ru") == (True, False)
    assert dn.find_mention("см. www.shop.ru/page", "shop.ru") == (True, False)
    assert dn.find_mention("см. HTTPS://WWW.SHOP.RU/Page", "shop.ru") == (True, True)
    assert dn.find_mention("упомянут shop.ru, но ссылка http://other.ru", "shop.ru") == (True, False)


def test_old_names_still_exported_from_audit_modules():
    assert audit_ai.find_mention is dn.find_mention and audit_ai.ascii_domain is dn.ascii_domain
    assert audit_service.registrable_domain is dn.registrable_domain


def test_lowered_keeps_length_so_positions_match_the_original():
    text = "İstanbul ﬁle Ромашка"
    assert len(dn.lowered(text)) == len(text) and len(aa.fold(text)) == len(text)
    spans = dn.mention_spans(dn.lowered("İİİ shop.ru"), "shop.ru")
    assert spans == [(4, 11, False)]


# --- бренд -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Рекомендуем ромашка как лучший вариант",
    "Рекомендуем РОМАШКА!",
    "Рекомендуем «Ромашка».",
    "Рекомендуем “Ромашка”, а также",
    'Рекомендуем "Ромашка"',
    "Рекомендуем ООО «Ромашка» и других",
    "Рекомендуем ООО Ромашка",
    "(Ромашка)",
])
def test_brand_found_with_case_quotes_and_org_form(text):
    assert run(text, brands=["ООО «Ромашка»"])["brand"] is True, text


def test_brand_yo_and_hyphens_fold():
    assert run("Салон красоты Алена открыт", brands=["Алёна"])["brand"] is True
    assert run("Салон красоты Алёна открыт", brands=["Алена"])["brand"] is True
    assert run("Кафе-бар Лотос открыт", brands=["Кафе бар Лотос"])["brand"] is True
    assert run("Кафе бар Лотос открыт", brands=["Кафе-бар «Лотос»"])["brand"] is True
    assert run("Кафе — бар Лотос открыт", brands=["Кафе-бар Лотос"])["brand"] is True
    assert run("Mail.ru Group", brands=["Mail.ru Group"], domains=["x-site.ru"])["brand"] is True
    assert run("AT & T and others", brands=["AT&T"], domains=["x-site.ru"])["brand"] is True


@pytest.mark.parametrize("text", [
    "Ромашкин сад", "Ромашки в поле", "Ромашка1", "суперромашка", "Ромашка_плюс", "в Ромашке", "ромашкой",
])
def test_brand_needs_word_boundaries_and_exact_forms(text):
    """Границы слова и точные формы: падежи («в Ромашке») добавляются вариантами названия, а не угадываются."""
    assert run(text, brands=["Ромашка"])["brand"] is False, text


def test_brand_variants_list_covers_cases_and_transliteration():
    brands = ["Ромашка", "Ромашке", "Romashka"]
    assert run("Обратитесь в Ромашке", brands=brands)["brand"] is True
    assert run("Romashka store", brands=brands)["brand"] is True
    assert run("Romashka store", brands=["Ромашка"])["brand"] is False  # транслитерация только из списка вариантов


def test_brand_variants_strip_organisation_form():
    assert aa.brand_variants("ООО «Ромашка»") == ["ооо «ромашка»", "ромашка"]
    assert aa.brand_variants("Ромашка, LLC") == ["ромашка, llc", "ромашка"]
    assert aa.brand_variants("Общество с ограниченной ответственностью Ромашка")[-1] == "ромашка"
    assert aa.brand_variants("Ромашка") == ["ромашка"]
    assert aa.brand_variants("ИП Иванов Иван")[-1] == "иванов иван"
    assert aa.brand_variants("ООО Акционерное общество Ромашка")[-1] == "ромашка"
    assert aa.brand_variants("Группа ООО Ромашка") == ["группа ооо ромашка"]  # форма в середине остается


@pytest.mark.parametrize("bad, code", [(None, "alias_bad"), (5, "alias_bad"), ("", "alias_bad"), ("«»", "alias_bad"),
                                       ("ИП", "alias_short"), ("ab", "alias_short"), ("а б", "alias_short"),
                                       ("я" * 101, "alias_long"), ("я" * 500, "alias_long")])
def test_bad_aliases_are_refused(bad, code):
    with pytest.raises(ValueError, match=code):
        aa.alias_core(bad)
    with pytest.raises(ValueError, match=code):
        aa.brand_variants(bad)


def test_org_form_alone_never_matches_other_companies():
    """«ООО» без названия не вариант: иначе «ООО Лотос» считалось бы упоминанием клиента."""
    for only_form in ("ООО", "ИП ООО", "Общество с ограниченной ответственностью", "LLC"):
        with pytest.raises(ValueError, match="alias_org"):
            aa.brand_variants(only_form)
    assert run("ООО Лотос работает", brands=["ООО Ромашка"])["brand"] is False


def test_brand_inside_an_address_or_domain_is_not_a_brand_mention():
    out = run("См. https://romashka-shop.ru/Ромашка и shop.ru", brands=["Ромашка", "romashka"])
    assert out["brand"] is False and out["domain"] is True  # название внутри адреса и записи домена это ссылка и домен
    out = run("ромашка.рф работает", brands=["Ромашка"], domains=["ромашка.рф"])
    assert out["brand"] is False and out["domain"] is True
    assert run("Ромашка работает, ромашка.рф", brands=["Ромашка"], domains=["ромашка.рф"])["brand"] is True


def test_longer_competitor_name_beats_inner_client_name():
    comp = [C("Ромашка плюс", names=("Ромашка плюс",))]
    out = run("Лучший выбор: Ромашка плюс.", brands=["Ромашка"], competitors=comp)
    assert out["brand"] is False and [c["label"] for c in out["competitors"]] == ["Ромашка плюс"]
    out = run("Лучший выбор: Ромашка плюс и Ромашка.", brands=["Ромашка"], competitors=comp)
    assert out["brand"] is True and out["order"] == [{"who": "competitor", "label": "Ромашка плюс"}, {"who": "client"}]
    out = run("Выбор: Ромашка плюс.", brands=["Ромашка плюс сервис"], competitors=[C("Ромашка", names=("Ромашка",))])
    assert out["brand"] is False and out["competitors"] == [{"label": "Ромашка", "via": ["name"]}]


# --- ссылки ------------------------------------------------------------------------------------------------------

def test_links_from_text_and_citations_are_classified():
    comp = [C("Лотос", domains=("lotos.ru",))]
    out = run("Смотрите (https://shop.ru/a), https://www.lotos.ru/menu. Еще: www.other.org/x!",
              [{"url": "https://blog.shop.ru/post", "title": "t"}, "lotos.ru/price", "http://zzz.example/q",
               "https://shop.ru/a"], competitors=comp)
    rows = [(r["host"], r["class"], r["from"]) for r in out["links"]]
    assert rows == [
        ("shop.ru", "client", "text"), ("lotos.ru", "competitor", "text"), ("other.org", "other", "text"),
        ("blog.shop.ru", "client", "citation"), ("lotos.ru", "competitor", "citation"),
        ("zzz.example", "other", "citation"), ("shop.ru", "client", "citation"),
    ]
    assert out["site_linked"] is True and out["domain_linked"] is True
    assert out["competitors"] == [{"label": "Лотос", "via": ["domain", "link"]}]


def test_link_to_subdomain_is_a_site_link_but_not_a_domain_mention():
    out = run("Читайте https://blog.shop.ru/post")
    assert out["domain"] is False and out["site_linked"] is True


@pytest.mark.parametrize("url", [
    "https://shop.ru.evil.example/x", "https://workshop.ru", "https://evil.example/shop.ru", "https://notshop.ru",
    "https://shop.ru@evil.example/", "https://evil.example?u=shop.ru",
])
def test_lookalike_addresses_are_not_client_links(url):
    out = run("Ссылка: " + url)
    assert out["site_linked"] is False, url
    assert all(r["class"] == "other" for r in out["links"])
    out = run("текст", [url])
    assert out["site_linked"] is False, url


def test_shared_hosting_suffix_does_not_make_neighbours_the_client():
    out = run("https://other.tilda.ws/a и https://shop.tilda.ws/b", domains=["shop.tilda.ws"])
    assert [(r["host"], r["class"]) for r in out["links"]] == [("other.tilda.ws", "other"), ("shop.tilda.ws", "client")]


def test_cyrillic_links_are_classified_by_registrable_domain():
    out = run("https://блог.пример.рф/статья https://ПРИМЕР.РФ/x", domains=["пример.рф"])
    assert [(r["host"], r["class"]) for r in out["links"]] == [(dn.ascii_domain("блог.пример.рф"), "client"),
                                                              ("xn--e1afmkfd.xn--p1ai", "client")]


def test_garbage_citations_are_counted_and_ignored():
    out = run("текст ответа", [None, 5, "", "   ", "mailto:a@b.ru", "javascript:alert(1)", "http://", "http://10.0.0.1/",
                               "https://localhost/", "ftp://shop.ru/x", "x" * 3000, {"title": "без адреса"}, ["список"],
                               "https://shop.ru/ok"])
    assert [r["host"] for r in out["links"]] == ["shop.ru"] and out["links_ignored"] == 13


def test_citations_are_capped():
    cites = ["https://s%d.example/x" % i for i in range(500)]
    out = run("текст ответа", cites)
    assert len(out["links"]) == aa.MAX_CITATIONS


def test_truncated_url_in_text_is_not_a_link():
    out = run("Смотрите https://sho", )
    assert out["links"] == [] and out["links_ignored"] == 1 and out["site_linked"] is False


# --- конкуренты и порядок ----------------------------------------------------------------------------------------

def test_competitors_by_name_domain_and_link_with_order():
    comp = [C("Лотос", names=("ООО «Лотос»", "Lotos"), domains=("lotos.ru",)), C("Гвоздика", names=("Гвоздика",)),
            C("Тюльпан", domains=("tulip.ru",))]
    text = "Сначала lotos.ru, затем Ромашка, а потом ГВОЗДИКА. Лотос тоже."
    out = run(text, ["https://tulip.ru/a"], brands=["Ромашка"], competitors=comp)
    assert out["competitors"] == [{"label": "Лотос", "via": ["name", "domain"]}, {"label": "Гвоздика", "via": ["name"]},
                                  {"label": "Тюльпан", "via": ["link"]}]
    assert out["order"] == [{"who": "competitor", "label": "Лотос"}, {"who": "client"},
                            {"who": "competitor", "label": "Гвоздика"}]  # Тюльпан без позиции в тексте: не в порядке


def test_order_uses_original_text_positions_for_both_names_and_domains():
    comp = [C("Лотос", names=("Лотос",), domains=("lotos.ru",))]
    out = run("Есть Лотос, а есть shop.ru и lotos.ru", brands=["Ромашка"], competitors=comp)
    assert out["order"] == [{"who": "competitor", "label": "Лотос"}, {"who": "client"}]
    out = run("Есть shop.ru, а есть Лотос", competitors=comp)
    assert out["order"] == [{"who": "client"}, {"who": "competitor", "label": "Лотос"}]


def test_competitor_domain_lookalikes_are_not_competitors():
    comp = [C("Лотос", domains=("lotos.ru",))]
    out = run("mylotos.ru и lotos.ru.evil.example и https://lotos.ru.evil.example/", competitors=comp)
    assert out["competitors"] == []


def test_client_domain_wins_over_same_registrable_competitor_entry():
    out = run("https://shop.ru/x", competitors=[C("Двойник", domains=("shop.ru",))])
    assert out["links"][0]["class"] == "client" and out["competitors"] == []


# --- пустой и обрезанный ответ -----------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [None, "", "   \n\t", 12, [], b"bytes"])
def test_empty_answer_is_no_data_not_not_mentioned(text):
    out = run(text, ["https://shop.ru/x"], brands=["Ромашка"])
    assert out["status"] == "empty"
    for key in ("brand", "domain", "domain_linked", "site_linked"):
        assert out[key] is None, key
    assert out["links"] == [] and out["competitors"] == [] and out["order"] == []


def test_truncated_answer_keeps_what_was_found_and_does_not_deny_the_rest():
    text = "Лучше всего Ромашка и сайт shop.ru, а дальше ответ оборван на полусл"
    out = run(text, brands=["Ромашка"], complete=False)
    assert out["status"] == "partial" and out["brand"] is True and out["domain"] is True
    assert out["domain_linked"] is None and out["site_linked"] is None  # ненайденное в обрезанном: нет данных
    out = run("Лучше всего другая компания, дальше ответ оборван на полусл", brands=["Ромашка"], complete=False)
    assert out["status"] == "partial" and out["brand"] is None and out["domain"] is None
    out = run("Лучше всего другая компания.", brands=["Ромашка"])
    assert out["status"] == "ok" and out["brand"] is False and out["domain"] is False and out["site_linked"] is False


def test_too_long_answer_is_cut_and_marked_partial():
    text = "слово " * (aa.MAX_TEXT // 6) + "слово " * 100 + " shop.ru"
    out = run(text)
    assert out["status"] == "partial" and out["domain"] is None  # хвост за пределом не разбирался


def test_result_is_json_and_has_no_answer_text():
    out = run("Ромашка секретный текст shop.ru https://shop.ru/a", ["https://x.example"], brands=["Ромашка"])
    dumped = json.dumps(out, ensure_ascii=False)
    assert "секретный" not in dumped and json.loads(dumped) == out


def test_bad_configuration_raises_instead_of_silently_matching_nothing():
    with pytest.raises(ValueError):
        run("текст", domains=[])
    with pytest.raises(ValueError):
        run("текст", domains=["не домен"])
    with pytest.raises(ValueError):
        run("текст", competitors=[C("X", domains=("a b",))])
    with pytest.raises(ValueError):
        run("текст", brands=["ИП"])


def test_hostile_input_stays_fast():
    start = time.monotonic()
    text = ("Ромашка " * 12000) + ("shop.ru " * 5000) + "https://x.example/" + "a" * 50000
    out = run(text, ["https://s%d.example" % i for i in range(1000)], brands=["Ромашка", "ромашка плюс"],
              competitors=[C("Лотос", names=("Лотос",), domains=("lotos.ru",))])
    assert out["brand"] is True and out["domain"] is True
    assert time.monotonic() - start < 5
