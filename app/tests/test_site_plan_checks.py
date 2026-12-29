"""Аудит сайта и план оптимизации: новые проверки, ложные срабатывания, класс ответа, сравнение прогонов (Issue #970, решение 982).

На каждую проверку: срабатывает на границе условия, не срабатывает рядом с границей. Сети нет: сайт это словарь страниц
(tests/fixtures/badseo_site.py), обход идет через настоящий audit_crawl.
"""
import hashlib

import pytest

from echo_api import audit_crawl as ac
from echo_api import audit_pages, site_plan, site_plan_changes
from echo_api.site_probe import ProbeError, Response
from tests.fixtures import badseo_site as bad


def run(site=None, probe=None, **kw):
    site = site or bad.BadSite()
    probe = probe or bad.probe()
    crawl = ac.crawl(probe, fetch=site, sleep=lambda s: None, detail=True, **kw)
    return site_plan.build(probe, crawl, engine="wordpress", site_url=bad.HOST), crawl


def where_of(plan, cid):
    found = [i for i in plan["items"] if i["id"] == cid]
    return {r.split(" ", 1)[0].rstrip(":") for r in found[0]["where"]} if found else set()


def cover(plan):
    return {c["id"]: c for c in plan["coverage"]}


def parse(html, headers=(), status=200, url="https://a.ru/"):
    r = Response(url, status, [("content-type", "text/html")] + list(headers), html.encode(), False, [], 10)
    return ac.parse_page(url, r)


# ---- весь тестовый сайт ---------------------------------------------------------------------------

def test_bad_site_gives_exactly_the_expected_findings():
    plan, _crawl = run()
    got = {i["id"]: where_of(plan, i["id"]) for i in plan["items"]}
    for cid, expected in bad.EXPECTED.items():
        assert got.get(cid) == expected, (cid, got.get(cid))
    # из нового набора ничего лишнего: страницы-хорошие (/fine, главная) ни в одной из них не названы
    for cid in bad.EXPECTED:
        assert not {"/fine", "/"} & where_of(plan, cid), cid


def test_every_new_item_has_a_prompt_and_no_private_keys_leak():
    plan, _ = run()
    for it in plan["items"]:
        verb = "проверить" if it["kind"] == "recommendation" else "исправить"
        assert "_keys" not in it and it["prompt"].startswith("Нужно %s на сайте https://bad.example" % verb)
        assert it["title"] in it["prompt"] and it["fix"] in it["prompt"] and "Пароли и ключи не запрашивай" in it["prompt"]
        assert len(it["prompt"]) <= 2500


# ---- alt="" не пропуск ------------------------------------------------------------------------------

def test_decorative_empty_alt_is_not_a_missing_alt():
    assert parse("<img src=a alt=''>")["imgs_no_alt"] == 0
    assert parse("<img src=a alt>")["imgs_no_alt"] == 0  # атрибут есть, значение пустое
    assert parse("<img src=a>")["imgs_no_alt"] == 1
    assert parse("<img src=a alt=''><img src=b><img src=c alt='Диван'>")["imgs_no_alt"] == 1
    page = parse("<img src=a alt=''>")
    assert audit_pages._c_alt({"status": 200, **page}) is False  # нет срабатывания


# ---- порядок заголовков ------------------------------------------------------------------------------

@pytest.mark.parametrize("tags,skip", [
    ("<h1>a</h1><h2>b</h2><h3>c</h3>", False),
    ("<h1>a</h1><h3>b</h3>", True),            # граница: прыжок на 2 уровня
    ("<h1>a</h1><h2>b</h2><h4>c</h4>", True),
    ("<h2>a</h2><h3>b</h3><h2>c</h2><h3>d</h3>", False),  # возврат вверх допустим
    ("<h3>a</h3>", False),                      # первый заголовок любого уровня: не пропуск
    ("<h2>a</h2><h1>b</h1>", False),
    ("<p>без заголовков</p>", False),
])
def test_heading_order_skip(tags, skip):
    assert parse(tags)["heading_skip"] is skip


# ---- canonical из заголовка Link -------------------------------------------------------------------

def test_canonical_from_link_header():
    def hc(value):
        r = Response("https://a.ru/x/", 200, [("link", value)], b"", False, [], 1)
        return ac.header_canonical(r)

    assert hc('<https://a.ru/c>; rel="canonical"') == "https://a.ru/c"
    assert hc("</c>; rel=canonical") == "https://a.ru/c"
    assert hc('<https://a.ru/n>; rel="next", <https://a.ru/c>; rel="canonical"') == "https://a.ru/c"
    assert hc('<https://a.ru/c>; REL="Canonical alternate"') == "https://a.ru/c"
    assert hc('<https://a.ru/n>; rel="next"') is None
    assert hc('<https://a.ru/c>; title="rel=canonical"') is None  # слова в чужом параметре не считаются
    assert ac.header_canonical(Response("https://a.ru/", 200, [], b"", False, [], 1)) is None


def test_canonical_conflict_only_when_both_set_and_different():
    def conflict(html_canon, header):
        head = "<link rel=canonical href='%s'>" % html_canon if html_canon else ""
        h = [("link", '<%s>; rel="canonical"' % header)] if header else []
        site = bad.BadSite({**bad.PAGES, bad.HOST + "/conflict": (200, bad.page("Спор", links=["/"], head=head), h)})
        plan, _ = run(site)
        return "/conflict" in where_of(plan, "canonical_conflict")

    assert conflict("/conflict", bad.HOST + "/other") is True
    assert conflict("/conflict", bad.HOST + "/conflict") is False
    assert conflict("/conflict", "https://www.bad.example/conflict/") is False  # www и слеш это тот же адрес
    assert conflict(None, bad.HOST + "/other") is False  # адрес только в заголовке: конфликта нет
    assert conflict("/conflict", None) is False


def test_canonical_in_header_only_counts_as_canonical():
    p = parse("<h1>a</h1>", headers=[("link", '<https://a.ru/>; rel="canonical"')])
    assert audit_pages._c_canonical({**p}) is False  # canonical_missing не срабатывает


# ---- страница без исходящих ссылок -----------------------------------------------------------------

def test_no_outgoing_links_boundaries():
    plan, _ = run()
    assert where_of(plan, "no_outgoing_links") == {"/nolinks"}
    # одна ссылка на себя не выход
    only_self = bad.BadSite({**bad.PAGES, bad.HOST + "/nolinks": (200, bad.page("Тупик", links=["/nolinks"]), [])})
    assert where_of(run(only_self)[0], "no_outgoing_links") == {"/nolinks"}
    # одна ссылка на другую страницу сайта: порядок
    one = bad.BadSite({**bad.PAGES, bad.HOST + "/nolinks": (200, bad.page("Тупик", links=["/fine"]), [])})
    assert where_of(run(one)[0], "no_outgoing_links") == set()
    # только внешняя ссылка: внутренних нет
    ext = bad.BadSite({**bad.PAGES, bad.HOST + "/nolinks": (200, bad.page("Тупик", links=["https://other.ru/x"]), [])})
    assert where_of(run(ext)[0], "no_outgoing_links") == {"/nolinks"}


def test_no_outgoing_links_is_not_claimed_for_noindex_shell_or_cut_links():
    noindex = bad.BadSite({**bad.PAGES, bad.HOST + "/nolinks": (200, bad.page("Тупик", head="<meta name=robots content=noindex>"), [])})
    assert where_of(run(noindex)[0], "no_outgoing_links") == set()
    assert "/shell" not in where_of(run()[0], "no_outgoing_links")
    # единственная ссылка ведет глубже предела пути: страница не пуста, ссылку мы просто не взяли
    deep = bad.BadSite({**bad.PAGES, bad.HOST + "/nolinks": (200, bad.page("Тупик", links=["/a/b/c/d/e/f/g/h"]), [])})
    assert where_of(run(deep)[0], "no_outgoing_links") == set()


# ---- цикл переадресаций -----------------------------------------------------------------------------

def test_redirect_loop_is_a_finding_and_a_long_chain_is_not():
    plan, crawl = run()
    assert where_of(plan, "redirect_loop") == {"/loop-a"}
    entry = next(p for p in crawl["pages"] if p["url"].endswith("/loop-a"))
    assert entry["status"] is None and entry["loop"] is True
    # цепочка из четырех разных адресов без повтора: ошибка «много переадресаций», но не цикл
    chain = {**bad.PAGES, bad.HOST + "/c1": ("redirect", bad.HOST + "/c2"), bad.HOST + "/c2": ("redirect", bad.HOST + "/c3"),
             bad.HOST + "/c3": ("redirect", bad.HOST + "/c4"), bad.HOST + "/c4": ("redirect", bad.HOST + "/c5"),
             bad.HOST + "/c5": (200, bad.page("Конец", links=["/"]), [])}
    chain[bad.HOME] = (200, bad.page("Главная магазина", links=["/c1"], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    plan, crawl = run(bad.BadSite(chain))
    assert where_of(plan, "redirect_loop") == set() and cover(plan)["redirect_loop"]["status"] == "ok"


def test_redirect_loop_helper_boundaries():
    assert ac._redirect_loop(["a", "b", "a"]) is True
    assert ac._redirect_loop(["a", "b", "c"]) is False
    assert ac._redirect_loop([]) is False and ac._redirect_loop(None) is False


def test_fetcher_error_keeps_chain_for_loop(monkeypatch):
    from echo_api import site_probe

    def once(self, scheme, host, port, path, ips, limit, extra=None):
        target = "/b" if path == "/a" else "/a"
        return 301, [("location", target)], b"", False

    monkeypatch.setattr(site_probe.Fetcher, "_once", once)
    f = site_probe.Fetcher(resolver=lambda h, p: ["93.184.216.34"], connector=lambda *a, **k: None, allowed_hosts={"a.ru"},
                           max_redirects=3)
    with pytest.raises(ProbeError) as e:
        f.get("https://a.ru/a", 1000)
    assert e.value.code == "too_many_redirects" and ac._redirect_loop(e.value.chain)


# ---- дубли описания и текста ------------------------------------------------------------------------

def test_duplicate_description_and_content_groups():
    plan, _ = run()
    d = next(i for i in plan["items"] if i["id"] == "dup_description")
    assert d["count"] == 2 and sorted(d["where"]) == ["/dup1 (то же у /dup2)", "/dup2 (то же у /dup1)"]
    assert where_of(plan, "dup_content") == {"/dup1", "/dup2"}
    # noindex и canonical на другой адрес в группу не входят
    assert not {"/dup-noindex", "/dup-canon"} & where_of(plan, "dup_description")
    assert not {"/dup-noindex", "/dup-canon"} & where_of(plan, "dup_content")


def test_duplicates_need_two_pages_and_exact_match():
    # описания отличаются одним словом: не дубль
    pages = {**bad.PAGES, bad.HOST + "/dup2": (200, bad.page("Кровати", links=["/"], desc="Одно и то же описание двух страниц магазина.", body=bad.BODY + " иначе"), [])}
    plan, _ = run(bad.BadSite(pages))
    assert "/dup2" not in where_of(plan, "dup_description") and "/dup2" not in where_of(plan, "dup_content")
    # регистр и пробелы описания не различают страницы
    pages = {**bad.PAGES, bad.HOST + "/dup2": (200, bad.page("Кровати", links=["/"], desc="  ОДНО и то же  описание двух страниц магазина", body=bad.BODY), [])}
    assert where_of(run(bad.BadSite(pages))[0], "dup_description") == {"/dup1", "/dup2"}


def test_shell_pages_are_not_duplicates_of_each_other():
    shell = bad.SHELL
    pages = {**bad.PAGES, bad.HOST + "/shell2": (200, shell, [])}
    pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/shell", "/shell2"], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    plan, _ = run(bad.BadSite(pages))
    assert where_of(plan, "dup_content") == set() and where_of(plan, "js_shell") == {"/shell", "/shell2"}


def test_content_hash_is_a_hash_not_text():
    p = parse("<html><head><title>Т</title></head><body><h1>Раз</h1><p>два   три</p><script>var x=1</script></body></html>")
    assert p["content_hash"] == hashlib.sha256("Раз два три ".encode()).hexdigest()
    assert "два три" not in repr({k: v for k, v in p.items() if k != "links"})
    assert parse("<html><head><title>Т</title></head><body></body></html>")["content_hash"] is None  # текста нет, группы не будет


# ---- признак JS-оболочки на всех страницах -------------------------------------------------------------

SHELL_OK = "<html><head><title>x</title></head><body><div id=%s></div><script src=a.js></script>%s</body></html>"


@pytest.mark.parametrize("root,words,shell", [
    ("root", 0, True), ("app", 19, True), ("__next", 19, True), ("__nuxt", 0, True),
    ("root", 20, False),           # граница: ровно 20 слов уже обычная страница
    ("main", 0, False),            # не корень приложения
])
def test_js_shell_boundaries(root, words, shell):
    assert parse(SHELL_OK % (root, "<p>%s</p>" % " ".join(["слово"] * words)))["js_shell"] is shell


def test_js_shell_needs_script_and_no_headings_links_images():
    assert parse("<html><body><div id=root></div></body></html>")["js_shell"] is False  # скрипта нет
    assert parse(SHELL_OK % ("root", "<h1>Заголовок</h1>"))["js_shell"] is False
    assert parse(SHELL_OK % ("root", "<a href='/x'>x</a>"))["js_shell"] is False
    assert parse(SHELL_OK % ("root", "<img src=a>"))["js_shell"] is False
    assert parse("<html><body><div id=root></div><script type='application/ld+json'>{}</script></body></html>")["js_shell"] is False
    assert parse("<html><body><app-root></app-root><script src=a.js></script></body></html>")["js_shell"] is True


def test_shell_pages_do_not_give_thin_content_or_missing_h1_or_orphans():
    plan, crawl = run()
    shell = next(p for p in crawl["pages"] if p["url"].endswith("/shell"))
    assert shell["js_shell"] is True
    assert audit_pages._c_thin(shell) is None and audit_pages._c_h1_missing(shell) is None
    assert "/shell" not in where_of(plan, "thin_content") and "/shell" not in where_of(plan, "h1_missing")
    c = cover(plan)
    assert c["orphans"]["status"] == "no_data" and "скрипт" in c["orphans"]["reason"]
    assert c["deep_pages"]["status"] == "no_data"
    assert c["js_shell"]["status"] == "problem"
    assert next(i for i in plan["items"] if i["id"] == "js_shell")["kind"] == "recommendation"


def test_without_shells_orphans_are_computed_again():
    pages = {k: v for k, v in bad.PAGES.items() if not k.endswith("/shell")}
    pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/fine", "/island"], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    pages[bad.HOST + "/island"] = (200, bad.page("Остров", links=["/"]), [])
    pages[bad.HOST + "/hidden"] = (200, bad.page("Спрятанная", links=["/"]), [])
    pages[bad.HOST + "/fine"] = (200, bad.page("Хорошая страница", links=["/", "/hidden"]), [])
    pages[bad.HOST + "/sitemap.xml"] = (200, "<urlset><url><loc>%s</loc></url></urlset>" % (bad.HOST + "/orphan"), [])
    pages[bad.HOST + "/orphan"] = (200, bad.page("Сирота", links=["/"]), [])
    plan, _ = run(bad.BadSite(pages), probe=bad.probe(sitemap={"status": "ok", "exists": True, "url": bad.HOST + "/sitemap.xml", "entries": 1}))
    assert cover(plan)["orphans"]["status"] == "problem" and "/orphan" in where_of(plan, "orphans")


# ---- класс ответа ------------------------------------------------------------------------------------

@pytest.mark.parametrize("status,headers,body,cls", [
    (200, [], "<html><title>Магазин</title></html>", "ok"),
    (404, [], "not found", "ok"),               # настоящая ошибка страницы это не защита
    (500, [], "oops", "ok"),
    (429, [], "slow down", "rate_limited"),
    (429, [("cf-mitigated", "challenge")], "x", "rate_limited"),  # 429 раньше защиты
    (403, [], "forbidden", "blocked"),
    (401, [], "login", "blocked"),
    (202, [], "wait", "blocked"),
    (200, [("cf-mitigated", "challenge")], "<html>ok</html>", "blocked"),
    (200, [], bad.WALL, "blocked"),             # заглушка с кодом 200
    (503, [], "<html><title>DDoS-Guard</title></html>", "blocked"),
    (503, [], "<html><title>Технические работы</title></html>", "ok"),  # 503 без признаков защиты это сбой сайта
])
def test_response_class(status, headers, body, cls):
    r = Response("https://a.ru/", status, [("content-type", "text/html")] + headers, body.encode(), False, [], 1)
    assert ac.response_class(r, body) == cls


def test_blocked_page_is_not_a_broken_link_and_not_parsed_as_a_site_page():
    plan, crawl = run()
    wall = next(p for p in crawl["pages"] if p["url"].endswith("/wall"))
    assert wall["response_class"] == "blocked"
    c = cover(plan)
    assert c["broken_links"]["status"] == "ok"                      # ссылка на /wall не битая
    assert "/wall" not in where_of(plan, "title_length") and "/wall" not in where_of(plan, "h1_missing")
    assert where_of(plan, "pages_blocked") == {"/wall"} and c["pages_blocked"]["status"] == "problem"
    # без отметки класса (старый вид данных) страница разбирается по-прежнему
    assert audit_pages._has_html({"status": 200}) is True
    assert audit_pages._c_status({"status": 403, "response_class": "blocked"}) is None
    assert audit_pages._c_status({"status": 403}) is True
    assert audit_pages._c_status({"status": 404, "response_class": "ok"}) is True


def test_rate_limit_stops_crawl_and_is_not_counted_as_error():
    pages = {**bad.PAGES, bad.HOST + "/skip": (429, "slow", [])}
    plan, crawl = run(bad.BadSite(pages))
    assert crawl["stop"] == "limited"
    limited = crawl["pages"][-1]
    assert limited["response_class"] == "rate_limited"
    assert "/skip" not in where_of(plan, "broken_links") and "page_status" not in {i["id"] for i in plan["items"]}


# ---- исключаемые пути --------------------------------------------------------------------------------

def test_clean_exclude_rules():
    rules, shown = ac.clean_exclude(["/admin/*", "*.pdf$", "  /cart  ", "cart", "", "/", "*", "/admin/*", 5, None, "/" + "x" * 200])
    assert shown == ["/admin/*", "*.pdf$", "/cart"] and len(rules) == 3
    assert len(ac.clean_exclude(["/p%d" % i for i in range(50)])[1]) == ac.MAX_EXCLUDE == 20
    assert ac.clean_exclude(["**", "/p"]) == (["/p"], ["/p"])  # шаблон, под который попал бы весь сайт
    assert ac.clean_exclude("/x") == ([], []) and ac.clean_exclude(None) == ([], [])


def test_excluded_paths_are_not_requested_and_orphans_become_no_data():
    site = bad.BadSite()
    plan, crawl = run(site, exclude_paths=["/dup*", "/shell"])
    assert not [u for u in site.calls if "/dup" in u or u.endswith("/shell")]
    assert crawl["excluded"] == 5 and crawl["exclude_paths"] == ["/dup*", "/shell"]
    assert not {"/dup1", "/dup2"} & where_of(plan, "dup_content")
    assert plan["crawl"]["excluded"] == 5
    assert cover(plan)["orphans"]["status"] == "no_data" and "исключена" in cover(plan)["orphans"]["reason"]
    # главная не исключается шаблоном, который ее задевает
    site = bad.BadSite()
    _plan, crawl = run(site, exclude_paths=["/*"])
    assert bad.HOME in site.calls and crawl["status"] == "ok"
    # без исключений поле нулевое и сироты считаются, как раньше
    # (страница защиты и цикл переадресаций это непрочитанные страницы: при них сироты тоже «нет данных», решение 1003)
    plan, crawl = run(bad.BadSite({k: v for k, v in bad.PAGES.items() if not k.endswith(("/shell", "/wall", "/loop-a", "/loop-b"))}))
    assert crawl["excluded"] == 0 and cover(plan)["orphans"]["status"] != "no_data"
    plan, crawl = run(bad.BadSite({k: v for k, v in bad.PAGES.items() if not k.endswith("/shell")}))
    assert cover(plan)["orphans"]["status"] == "no_data" and "не прочитана" in cover(plan)["orphans"]["reason"]


# ---- сравнение прогонов ------------------------------------------------------------------------------

def stamp(plan, previous):
    return site_plan_changes.attach(plan, previous)


def test_first_full_run_has_nothing_to_compare_and_keeps_baseline():
    plan, _ = run()
    out = stamp(plan, None)
    assert out["changes"]["status"] == "no_data" and "первый" in out["changes"]["reason"]
    assert out["baseline"] and out["baseline"]["items"]["dup_content"]["addrs"] == ["/dup1", "/dup2"]
    assert "baseline" not in site_plan_changes.public(out) and "baseline" in out


def test_second_run_shows_fixed_new_and_remaining():
    first, _ = run()
    first = stamp(first, None)
    fixed_pages = {**bad.PAGES, bad.HOST + "/skip": (200, bad.page("Страница с пропуском", links=["/"]), []),   # исправлено
                   bad.HOST + "/nolinks": (200, bad.page("Тупик", links=["/"]), []),                           # исправлено
                   bad.HOST + "/new": (200, bad.page("Новая", links=["/"], headings=["<h1>a</h1><h4>b</h4>"]), [])}  # новое
    fixed_pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/skip", "/decor", "/dup1", "/dup2", "/dup-noindex", "/dup-canon",
                                                                     "/conflict", "/nolinks", "/shell", "/loop-a", "/wall", "/fine", "/new"],
                                           head="<link rel=canonical href='%s'>" % bad.HOME), [])
    second, _ = run(bad.BadSite(fixed_pages))
    second = stamp(second, first)
    ch = second["changes"]
    assert ch["status"] == "ok" and ch["since"] == "2026-12-18T10:00:00Z"
    fixed = {(x["id"], x["address"]) for x in ch["fixed"]}
    new = {(x["id"], x["address"]) for x in ch["new"]}
    assert ("heading_skip", "/skip") in fixed and ("no_outgoing_links", "/nolinks") in fixed
    assert ("heading_skip", "/new") in new
    assert ("dup_content", "/dup1") not in fixed and ch["counts"]["remaining"] >= 6  # дубли, цикл, оболочка и другое осталось
    assert ch["counts"]["fixed"] == len(fixed) and ch["counts"]["new"] == len(new)
    assert all(x["title"] for x in ch["fixed"] + ch["new"])


def test_partial_run_is_not_compared_and_does_not_erase_the_full_baseline():
    first = stamp(run()[0], None)
    partial, crawl = run(bad.BadSite(), max_pages=4)
    assert crawl["stop"] == "cap" and partial["baseline"] is None
    partial = stamp(partial, first)
    assert partial["changes"]["status"] == "no_data" and "неполный" in partial["changes"]["reason"]
    assert partial["baseline"] == first["baseline"]                    # прежний полный срез перенесен дальше
    third = stamp(run()[0], partial)                                   # следующий полный прогон сравнится с первым
    assert third["changes"]["status"] == "ok" and third["changes"]["counts"]["fixed"] == 0 and third["changes"]["counts"]["new"] == 0


def test_failed_plan_keeps_the_previous_baseline():
    first = stamp(run()[0], None)
    failed = stamp(site_plan.failed("https://bad.example", "сбой"), first)
    assert failed["baseline"] == first["baseline"] and failed["changes"]["status"] == "no_data"


def test_other_site_address_is_not_compared():
    first = stamp(run()[0], None)
    plan, crawl = run()
    plan["site_url"] = "https://other.example"
    plan["baseline"]["site_url"] = "https://other.example"
    out = stamp(plan, first)
    assert out["changes"]["status"] == "no_data" and "первый" in out["changes"]["reason"]


def test_checks_without_data_in_either_run_are_not_fixed_or_new():
    first = stamp(run()[0], None)
    second, _ = run()
    # во втором прогоне проверка не получила данных: ее находки не «исправлены»
    for c in second["coverage"]:
        if c["id"] == "dup_content":
            c["status"] = "no_data"
    second["items"] = [i for i in second["items"] if i["id"] != "dup_content"]
    second["baseline"]["checked"].remove("dup_content")
    second["baseline"]["items"].pop("dup_content")
    ch = stamp(second, first)["changes"]
    assert not [x for x in ch["fixed"] if x["id"] == "dup_content"] and ch["not_compared"] >= 1


def test_baseline_over_the_cap_gives_no_comparison_instead_of_a_wrong_one():
    items = [{"id": "x%d" % i, "title": "t", "_keys": ["/p%d" % j for j in range(300)]} for i in range(11)]
    snap = site_plan_changes.snapshot(items, [], "t", "u")
    assert snap["capped"] is True and snap["items"] == {}
    assert site_plan_changes.compare(snap, snap)["status"] == "no_data"
    many = [{"id": "y", "title": "t", "_keys": ["/p%d" % j for j in range(site_plan_changes.MAX_ADDRS + 1)]}]
    assert site_plan_changes.snapshot(many, [], "t", "u")["capped"] is True


def test_all_page_addresses_reach_the_baseline_not_only_the_first_twenty():
    pages = dict(bad.PAGES)
    pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/p%d" % i for i in range(30)], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    for i in range(30):
        pages[bad.HOST + "/p%d" % i] = (200, bad.page("Страница %d" % i, links=["/"], headings=["<h1>a</h1><h3>b</h3>"]), [])
    plan, _ = run(bad.BadSite(pages))
    skip = next(i for i in plan["items"] if i["id"] == "heading_skip")
    assert skip["count"] == 30 and len(skip["where"]) == 20
    assert len(plan["baseline"]["items"]["heading_skip"]["addrs"]) == 30


# ---- приемка «сломай» PR 982: страницы без данных не «исправлены», оболочка с noscript, мелочи ----------------------

def _second(pages, probe=None):
    first = stamp(run()[0], None)
    second, crawl = run(bad.BadSite(pages), probe=probe)
    return stamp(second, first), crawl


def _pair(ch, key="fixed"):
    return {(x["id"], x["address"]) for x in ch[key]}


@pytest.mark.parametrize("answer", [ProbeError("timeout", "долго"), (502, "bad gateway", []), (200, bad.WALL, [])],
                         ids=["timeout", "5xx", "bot-wall-200"])
def test_page_without_data_in_the_second_run_is_not_reported_as_fixed(answer):
    pages = {**bad.PAGES, bad.HOST + "/skip": answer, bad.HOST + "/decor": answer}
    out, crawl = _second(pages)
    assert crawl["stop"] is None and out["baseline"] is not None  # обход полный: сравнение идет, но по страницам без данных молчит
    ch = out["changes"]
    assert ch["status"] == "ok"
    assert not {"/skip", "/decor"} & {x["address"] for x in ch["fixed"]}
    assert ch["unread"] >= 4  # heading_skip и canonical_missing у /skip, images_alt и canonical_missing у /decor


def test_page_unread_in_the_first_run_is_not_new_in_the_second_and_unread_pages_do_not_hide_real_fixes():
    first_pages = {**bad.PAGES, bad.HOST + "/skip": ProbeError("timeout", "долго")}
    first = stamp(run(bad.BadSite(first_pages))[0], None)
    second, _ = run()
    ch = stamp(second, first)["changes"]
    assert ("heading_skip", "/skip") not in _pair(ch, "new") and ch["unread"] >= 1
    # настоящее исправление при прочитанной странице по-прежнему «исправлено» (при том же сайте во втором прогоне)
    fixed_pages = {**bad.PAGES, bad.HOST + "/decor": (200, bad.page("Страница с картинками", links=["/"], extra="<img src=a.png alt=''>"), [])}
    out, _ = _second(fixed_pages)
    assert ("images_alt", "/decor") in _pair(out["changes"]) and out["changes"]["unread"] == 0


def test_snapshot_keeps_known_and_read_addresses_and_drops_them_over_the_cap():
    plan, _ = run()
    snap = plan["baseline"]
    assert "/skip" in snap["read"] and "/loop-a" in snap["known"] and "/loop-a" not in snap["read"]
    assert "/wall" in snap["known"] and "/wall" not in snap["read"]  # заглушка защиты страницей сайта не прочитана
    big = site_plan_changes.snapshot([], [], "t", "u", known=["/p%d" % i for i in range(site_plan_changes.MAX_KEYS)], read=["/x"])
    assert big["capped"] is True and big["known"] == [] and big["read"] == []


METRIKA = ('<noscript><div><img src="https://mc.yandex.ru/watch/1" style="position:absolute" alt="" /></div></noscript>'
           '<noscript><a href="/x">без скрипта</a></noscript>')


def test_js_shell_with_counter_pixel_in_noscript_and_without_closing_head():
    shell = "<html><head><title>App</title></head><body><div id=root></div><script src=/a.js></script>%s</body></html>" % METRIKA
    assert parse(shell)["js_shell"] is True
    no_head_end = "<!doctype html><html><head><title>App</title><meta charset=utf-8><body><div id=root></div><script src=/a.js></script>"
    assert parse(no_head_end)["js_shell"] is True
    # картинка и ссылка вне noscript оболочку отменяют, как раньше
    assert parse(no_head_end + "<img src=a.png>")["js_shell"] is False
    assert parse(no_head_end + "<a href='/x'>x</a>")["js_shell"] is False
    assert parse(no_head_end + "<a href='tel:+70000000000'>x</a>")["js_shell"] is False
    # якорная ссылка и javascript: ссылки страницей с содержимым не считаются
    assert parse(no_head_end + "<a href='#top'>x</a><a href='javascript:void(0)'>y</a>")["js_shell"] is True
    # корень приложения это не элемент head
    assert parse("<html><head><title>App</title><script id=app src=/a.js></script></head><body></body></html>")["js_shell"] is False


def test_headings_inside_noscript_template_and_svg_do_not_count():
    html = "<h1>a</h1><h2>b</h2><template><h4>x</h4></template><noscript><h5>n</h5></noscript><svg><h6>s</h6></svg>"
    assert parse(html)["heading_skip"] is False
    assert parse("<h1>a</h1><h3>b</h3>")["heading_skip"] is True


def test_two_records_of_one_page_are_not_a_duplicate_of_themselves():
    pages = dict(bad.PAGES)
    pages[bad.HOST + "/fine/"] = ("redirect", bad.HOST + "/fine")
    pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/fine/", "/fine"], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    plan, _ = run(bad.BadSite(pages))
    assert where_of(plan, "dup_content") == set() and where_of(plan, "dup_description") == set()


def test_clean_exclude_drops_patterns_that_match_every_address():
    assert ac.clean_exclude(["**", "*/*", "/**", "/*$", "*$"]) == ([], [])
    rules, shown = ac.clean_exclude(["/blog*", "**"])
    assert shown == ["/blog*"] and len(rules) == 1
    assert ac.clean_exclude(["/$"])[1] == ["/$"]  # только главная: такой шаблон допустим, главная все равно не исключается


def test_home_is_never_excluded_even_by_a_pattern_that_matches_it():
    site = bad.BadSite()
    _plan, crawl = run(site, exclude_paths=["/$"])
    assert bad.HOME in site.calls and crawl["status"] == "ok" and crawl["excluded"] == 0


def test_found_does_not_count_excluded_addresses():
    plain = run(bad.BadSite())[1]
    cut = run(bad.BadSite(), exclude_paths=["/dup*"])[1]
    assert cut["excluded"] == 4 and cut["found"] == plain["found"] - 4


def test_canonical_is_read_from_the_fifth_link_header_and_rel_is_case_insensitive():
    other = [("link", '<https://a.ru/o%d>; rel="next"' % i) for i in range(4)]
    r = lambda hs: Response("https://a.ru/", 200, [("content-type", "text/html")] + hs, b"<html></html>", False, [], 1)  # noqa: E731
    assert ac.header_canonical(r(other + [("link", '<https://a.ru/c>; rel="canonical"')])) == "https://a.ru/c"
    assert ac.header_canonical(r(other + [("link", '<https://a.ru/z>; rel="next"'), ("link", '<https://a.ru/c>; rel="canonical"')])) is None
    assert ac.header_canonical(r([("link", '<https://a.ru/c>; rel="Canonical"')])) == "https://a.ru/c"


def test_anchors_are_collected_with_limits_and_not_leaked_into_the_plan_or_baseline():
    page = parse("<a href='/a'>  Диваны   в  наличии </a><a href='/b'><img src=x alt=''></a><a href='/a'>повтор</a>"
                 "<a href='/c'>%s</a>" % ("слово " * 100))
    assert page["anchors"]["/a"] == "Диваны в наличии" and "/b" not in page["anchors"]  # первый текст, пустой не берется
    assert len(page["anchors"]["/c"]) <= ac.MAX_ANCHOR
    plan, crawl = run()
    assert any(p.get("anchors") for p in crawl["pages"] if "anchors" in p)
    assert "anchors" not in str(plan) and "anchors" not in str(plan["baseline"])


def test_cut_page_is_not_claimed_to_have_no_outgoing_links():
    pages = {**bad.PAGES, bad.HOST + "/nolinks": (200, bad.page("Тупик", links=[]), [], True)}  # ответ обрезан по пределу чтения
    plan, crawl = run(bad.BadSite(pages))
    nolinks = next(p for p in crawl["pages"] if p["url"].endswith("/nolinks"))
    assert nolinks["links_hidden"] is True and "/nolinks" not in where_of(plan, "no_outgoing_links")


def test_truncated_pages_are_not_compared_by_text_hash():
    body = bad.BODY + " один и тот же текст"
    pages = {**bad.PAGES, bad.HOST + "/t1": (200, bad.page("Первая", links=["/"], body=body), [], True),
             bad.HOST + "/t2": (200, bad.page("Вторая", links=["/"], body=body), [], True)}
    pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/t1", "/t2", "/dup1", "/dup2"], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    plan, _ = run(bad.BadSite(pages))
    assert not {"/t1", "/t2"} & where_of(plan, "dup_content")


def test_pages_with_a_non_2xx_answer_and_shells_are_not_duplicates():
    desc = "Одно и то же описание двух страниц магазина"
    pages = {k: v for k, v in bad.PAGES.items() if "dup" not in k}
    pages[bad.HOST + "/s1"] = (200, "<html><head><title>A</title><meta name=description content='%s'></head><body><div id=root>Загрузка</div>"
                                    "<script src=/a.js></script></body></html>" % desc, [])
    pages[bad.HOST + "/s2"] = (200, "<html><head><title>B</title><meta name=description content='%s'></head><body><div id=root>Загрузка</div>"
                                    "<script src=/a.js></script></body></html>" % desc, [])
    pages[bad.HOST + "/n1"] = (304, bad.page("Первая", links=["/"], desc=desc, body=bad.BODY), [])
    pages[bad.HOST + "/n2"] = (200, bad.page("Вторая", links=["/"], desc=desc, body=bad.BODY), [])
    pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/s1", "/s2", "/n1", "/n2"], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    plan, _ = run(bad.BadSite(pages))
    assert where_of(plan, "dup_description") == set() and where_of(plan, "dup_content") == set()


def test_blocked_503_page_is_not_a_broken_link_and_not_a_sitemap_error():
    pages = {**bad.PAGES, bad.HOST + "/wall503": (503, bad.WALL, []),
             bad.HOST + "/sitemap.xml": (200, "<urlset><url><loc>%s/wall503</loc></url><url><loc>%s/gone</loc></url></urlset>" % (bad.HOST, bad.HOST),
                                         [("content-type", "application/xml")])}
    pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/wall503", "/gone"], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    probe = bad.probe(sitemap={"status": "ok", "exists": True, "url": bad.HOST + "/sitemap.xml", "entries": 2})
    plan, crawl = run(bad.BadSite(pages), probe=probe)
    wall = next(p for p in crawl["pages"] if p["url"].endswith("/wall503"))
    assert wall["response_class"] == "blocked"
    assert "/wall503" not in where_of(plan, "broken_links") and "/wall503" not in where_of(plan, "sitemap_errors")
    assert "/gone" in where_of(plan, "broken_links") and "/gone" in where_of(plan, "sitemap_errors")  # настоящая 404 по-прежнему видна


def test_row_address_drops_the_colon_after_the_page():
    assert site_plan._row_addr("/conflict: в коде страницы /a") == "/conflict"
    assert site_plan._row_addr("/p (то же у /q)") == "/p"
    assert site_plan._row_addr("Карта сайта не найдена") == "Карта сайта не найдена"


def test_every_address_of_a_page_check_reaches_the_baseline_beyond_twenty_pages():
    pages = dict(bad.PAGES)
    pages[bad.HOME] = (200, bad.page("Главная магазина", links=["/q%d" % i for i in range(30)], head="<link rel=canonical href='%s'>" % bad.HOME), [])
    for i in range(30):
        pages[bad.HOST + "/q%d" % i] = (200, bad.page("", links=["/"]), [])  # нет title
    plan, _ = run(bad.BadSite(pages))
    item = next(i for i in plan["items"] if i["id"] == "title_missing")
    assert item["count"] == 30 and len(plan["baseline"]["items"]["title_missing"]["addrs"]) == 30
