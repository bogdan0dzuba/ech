"""Файлы и адреса объединения страниц (docs/PAGE-MERGE.md): переадресации, раздел, ответ убранной страницы."""
import json
import time
from types import SimpleNamespace

import pytest

from echo_api.publishing import live_page
from echo_api.publishing import page_section as ps
from echo_api.publishing import redirects as rd
from echo_api.publishing.page_file import PageFileError

A, B = "/blog/a/", "/blog/b/"


def broken(code, kind, fn, *a):
    with pytest.raises(kind) as e:
        fn(*a)
    assert e.value.code == code


# ---------- переадресации ----------

@pytest.mark.parametrize("kind,before,line", [
    (rd.NETLIFY, b"/x /y 302\n", "/blog/a/ /blog/b/ 301\n"),
    (rd.NETLIFY, b"/x /y 302", "\n/blog/a/ /blog/b/ 301\n"),
    (rd.NETLIFY, b"", "/blog/a/ /blog/b/ 301\n"),
    (rd.NETLIFY, b"/x /y 302\r\n", "/blog/a/ /blog/b/ 301\r\n"),
    (rd.APACHE, b"RewriteEngine On\n", 'RedirectMatch 301 "^/blog/a/?$" "/blog/b/"\n')])
def test_line_is_added_and_taken_back(kind, before, line):
    after = rd.add(before, kind, A, B)
    assert after == before + line.encode() and rd.mentions(after, kind, A) and rd.mentions(after, kind, B)
    back = rd.drop(after, kind, A, B)
    assert back == before + (b"\n" if before and not before.endswith(b"\n") else b"")
    assert rd.drop(back, kind, A, B) == back  # правила уже нет


def test_json_rules():
    after = rd.add(b'{"/x/": "/y/"}', rd.JSON, A, B)
    assert json.loads(after) == {"/x/": "/y/", A: B} and json.loads(rd.drop(after, rd.JSON, A, B)) == {"/x/": "/y/"}
    assert json.loads(rd.add(b"", rd.JSON, A, B)) == {A: B}
    for bad in (b"[]", b"{", b'{"/a": 1}', b'{"/a": "/b", "/a": "/c"}', b"\xff"):
        broken("redirects_unreadable", rd.RedirectsError, rd.add, bad, rd.JSON, A, B)


@pytest.mark.parametrize("kind,rule", [
    (rd.NETLIFY, "/blog/a /z 302"), (rd.NETLIFY, "/z /blog/a/ 301"), (rd.NETLIFY, "https://acme.example/BLOG/a/ /z"),
    (rd.APACHE, "Redirect 301 /blog/a/ /z/"), (rd.APACHE, 'RedirectMatch 301 "^/blog/a/?$" "/z/"'),
    (rd.APACHE, "RedirectMatch permanent ^/z$ https://acme.example/blog/a"),
    (rd.JSON, '{"/blog/a": "/z/"}'), (rd.JSON, '{"/z/": "/blog/a/"}')])
def test_second_rule_about_the_same_page_is_refused(kind, rule):
    broken("rule_exists", rd.RedirectsError, rd.add, rule.encode(), kind, A, B)


@pytest.mark.parametrize("kind,rule", [
    (rd.NETLIFY, "# /blog/a/ /z"), (rd.NETLIFY, "/blog/a/more/ /z"), (rd.APACHE, "# Redirect /blog/a/ /z")])
def test_other_rules_do_not_disturb(kind, rule):
    assert rd.add(rule.encode(), kind, A, B).startswith(rule.encode() + b"\n")


@pytest.mark.parametrize("wide", ["/* /index.html 200", "/blog/* /news/:splat 301", "/blog/:slug /x 302",
                                  "https://acme.example/blog/* /y"])
def test_our_line_stands_above_a_wider_rule(wide):
    """В _redirects действует первое подходящее правило: строка под общим не сработала бы никогда."""
    before = ("/x /y\n%s\n/z /y\n" % wide).encode()
    after = rd.add(before, rd.NETLIFY, A, B)
    assert after.decode().splitlines() == ["/x /y", "/blog/a/ /blog/b/ 301", wide, "/z /y"]
    assert rd.drop(after, rd.NETLIFY, A, B) == before


def test_apache_compares_decoded_addresses():
    """RedirectMatch видит раскрытый адрес, а цель кодирует сам: %-запись в правиле не сработала бы."""
    after = rd.add(b"", rd.APACHE, A, "/uslugi/%D0%BA%D1%83%D1%85%D0%BD%D0%B8/")
    assert after.decode() == 'RedirectMatch 301 "^/blog/a/?$" "/uslugi/кухни/"\n'
    assert rd.drop(after, rd.APACHE, A, "/uslugi/%D0%BA%D1%83%D1%85%D0%BD%D0%B8/") == b""
    for bad in ("/a%20b/", "/a%22/", "/a%0A/", "/a%24/", "/%25d0/"):
        broken("bad_target", rd.RedirectsError, rd.add, b"", rd.APACHE, A, bad)


def test_changed_rule_is_not_ours_to_remove():
    for kind, data in ((rd.NETLIFY, b"/blog/a/ /other/ 301\n"), (rd.JSON, b'{"/blog/a/": "/other/"}'),
                       (rd.APACHE, b"Redirect 301 /blog/a/ /other/\n")):
        broken("rule_changed", rd.RedirectsError, rd.drop, data, kind, A, B)
    # сильная страница источником чужого правила не считается
    assert rd.drop(b"/z/ /blog/a/ 301\n", rd.NETLIFY, A, B) == b"/z/ /blog/a/ 301\n"


@pytest.mark.parametrize("target", ["/b c/", "/b\n/x/ /y/", '/b"', "/$1/", "https://chuzhoj.example/", "/b*",
                                    "/:splat"])
def test_address_that_the_file_would_read_differently(target):
    for kind in rd.KINDS:
        broken("bad_target", rd.RedirectsError, rd.add, b"", kind, A, target)


def test_where_the_rules_live():
    def named(**kw):
        return json.dumps({"echo_ai": 1, "format": {}, "redirects": kw}).encode()

    assert rd.locate(None, []) is None and rd.locate(b'{"dir": "x"}', []) is None
    assert rd.locate(None, ["public/_redirects"]) == ("public/_redirects", rd.NETLIFY)
    assert rd.locate(None, [".htaccess", "docs/_redirects"]) == (".htaccess", rd.APACHE)
    broken("redirects_ambiguous", rd.RedirectsError, rd.locate, None, ["_redirects", "public/.htaccess"])
    assert rd.locate(named(file="seo/r.json", kind="json"), ["_redirects"]) == ("seo/r.json", rd.JSON)
    assert rd.locate(named(file="a/.htaccess", kind="apache"), []) == ("a/.htaccess", rd.APACHE)
    for bad in (dict(file="../r.json", kind="json"), dict(file="/r.json", kind="json"), dict(file="r.yml", kind="json"),
                dict(file="x.txt", kind="netlify"), dict(file=".github/workflows/r.json", kind="json"),
                dict(file="r.json", kind="nginx"), dict(file="r.json"), dict(file=1, kind="json"),
                dict(file="node_modules/r.json", kind="json"), dict(file="r.json", kind="json", more=1)):
        broken("redirects_contract", rd.RedirectsError, rd.locate, named(**bad), [])
    for bad in (b"{", b"\xff", b'{"redirects": {}, "redirects": {}}'):
        broken("redirects_contract", rd.RedirectsError, rd.locate, bad, ["_redirects"])


# ---------- раздел ----------

SECTION = "## Замер\n\nНа замер возьмите рулетку, план квартиры и список техники для встраивания."
HEAD = "---\ntitle: Т\n---\n"


@pytest.mark.parametrize("body", [
    "Текст.\n", "Текст.", "Текст.\n\n", "Текст.\r\n\r\nЕще.\r\n", "## Раздел\n\nТекст.\n\n## Источники\n\n- https://e.org/\n",
    "Текст.\n\n### Источники\n\n- https://e.org/\n", "## Источники\n\n- x\n\n## Вопросы\n\nТекст.\n"])
def test_section_goes_in_and_out(body):
    data = (HEAD + body).encode()
    after, piece = ps.insert(data, ps.normalize(SECTION))
    assert ps.remove(after, piece) == data
    text = after.decode().replace("\r\n", "\n")
    assert text.count(SECTION) == 1 and ("\r\n" in body) == (b"\r\n" in after)
    if "Источники" in body and "Вопросы" not in body:
        assert text.index("## Замер") < text.index("Источники")
    broken("bad_section", PageFileError, ps.insert, after, ps.normalize(SECTION))  # второй раз тот же раздел


def test_section_text_is_checked():
    assert ps.normalize(None) is None and ps.normalize("  \n ") is None
    for bad in ("## Только заголовок", "<div>x</div>", "Текст {{ site.title }} дальше", "а" * (ps.MAX_SECTION + 1)):
        broken("bad_section", PageFileError, ps.normalize, bad)
    assert ps.fragment(ps.normalize(SECTION)).startswith("На замер возьмите")


def test_unclear_page_is_left_alone():
    broken("unclear_body", PageFileError, ps.insert, (HEAD + "Текст <!-- x -->\n").encode(), SECTION)
    after, piece = ps.insert((HEAD + "Текст.\n").encode(), SECTION)
    broken("changed_since", PageFileError, ps.remove, after.replace("рулетку".encode(), b"x"), piece)
    assert ps.remove((HEAD + "Текст.\n").encode(), piece) == (HEAD + "Текст.\n").encode()  # раздела уже нет


@pytest.mark.parametrize("body", ["Чужой абзац", "Чужой абзац\n## Источники\n\n- https://e.org/\n",
                                  "Чужой абзац\r\n"])
def test_taking_one_section_out_does_not_glue_its_neighbours(body):
    data = (HEAD + body).encode()
    second = "Второй перенесенный абзац, он остается на странице."
    both, one = ps.insert(data, SECTION)
    both, two = ps.insert(both, second)
    left = ps.remove(both, one)
    assert ps._MD.render(left.decode()[len(HEAD):]) == ps._MD.render(ps.insert(data, second)[0].decode()[len(HEAD):])
    last = ps.remove(left, two)
    assert ps._MD.render(last.decode()[len(HEAD):]) == ps._MD.render(body)
    assert ps.remove(ps.remove(both, two), one) == data  # от последнего к первому: байт в байт


def test_markdown_does_not_go_into_an_html_page():
    data = (HEAD + "<h2>Т</h2>\n<p>Обычный абзац страницы, тело которой записано тегами.</p>\n").encode()
    broken("section_html", PageFileError, ps.insert, data, SECTION)


def test_unclosed_code_block_swallows_nothing():
    broken("bad_section", PageFileError, ps.insert, (HEAD + "Текст.\n\n```\nкод\n").encode(), SECTION)


def test_outline_skips_headings_inside_code():
    got = ps.outline((HEAD + "# Т\n\n## Первый *раз* ##\n\nРаз два.\n\n```\n## код\n```\n\n### Второй\n").encode())
    assert got["heads"] == ["Первый раз", "Второй"] and got["words"] > 3


# ---------- ответ живого сайта ----------

def site(status, location=None, text="<title>x</title>"):
    seen = []

    class Fetcher:
        def get(self, url, limit, follow=True):
            seen.append((url, follow))
            if status is None:
                raise OSError
            headers = [("Location", location)] if location else []
            return SimpleNamespace(status=status, headers=headers, text=text, url=url)

    return seen, lambda hosts: Fetcher()


OLD, NEW = "https://acme.example/blog/a/", "https://acme.example/blog/b/"


@pytest.mark.parametrize("status,location,target,want", [
    (301, "/blog/b/", NEW, "ok"), (308, "https://www.acme.example/blog/b", NEW, "ok"),
    (302, "/blog/b/", NEW, "not_permanent"), (307, "/blog/b/", NEW, "not_permanent"),
    (301, "/", NEW, "wrong_target"), (301, None, NEW, "wrong_target"), (301, "/blog/b/", None, "wrong_target"),
    (404, None, NEW, "not_found"), (404, None, None, "ok"), (410, None, None, "ok"),
    (200, None, NEW, "still_there"), (200, None, None, "still_there"), (500, None, None, "not_ready"),
    (None, None, None, "not_ready"), (301, "https://chuzhoj.example/blog/b/", NEW, "wrong_target")])
def test_what_the_old_address_answers(status, location, target, want):
    seen, factory = site(status, location)
    assert live_page.moved(OLD, target, fetcher_factory=factory) == want and seen == [(OLD, False)]


def test_redirect_inside_the_page_is_not_a_301():
    page = '<meta http-equiv="refresh" content="0; url=/blog/b/">'
    assert live_page.moved(OLD, NEW, fetcher_factory=site(200, text=page)[1]) == "soft_redirect"


def test_long_page_is_read_quickly():
    started = time.process_time()
    assert live_page.moved(OLD, NEW, fetcher_factory=site(200, text="<meta " * 300_000)[1]) == "still_there"
    assert time.process_time() - started < 2


def test_cyrillic_location_is_read_as_utf8():
    want = "https://acme.example/uslugi/кухни/"
    got = "/uslugi/кухни/".encode().decode("latin-1")
    assert live_page.moved(OLD, want, fetcher_factory=site(301, got)[1]) == "ok"
    assert live_page.moved(OLD, want, fetcher_factory=site(301, "/uslugi/%D0%BA%D1%83%D1%85%D0%BD%D0%B8/")[1]) == "ok"


@pytest.mark.parametrize("kind,data,want", [
    (rd.JSON, b'{"/old/": "/blog/a/"}', True), (rd.JSON, b'{"/blog/a/": "/new/"}', False),
    (rd.JSON, b"", False), (rd.NETLIFY, b"/old /blog/a 301", True),
    (rd.NETLIFY, b"/blog/a/ /new/ 301", False), (rd.NETLIFY, b"#/old /blog/a", False),
    (rd.NETLIFY, b"/old id=:id /blog/a/ 301", True), (rd.NETLIFY, b"/blog/a /blog/a/ 301", False),
    (rd.JSON, b'{"/blog/a": "/blog/a/"}', False),
    (rd.APACHE, b"Redirect 301 /old /blog/a/", True), (rd.APACHE, b"Redirect 301 /old /blog/b/", False)])
def test_rules_that_lead_to_a_page(kind, data, want):
    assert rd.leads(data, kind, "/blog/a/", "acme.example") is want


@pytest.mark.parametrize("kind,data", [
    (rd.JSON, '{"/old": "%s"}'), (rd.NETLIFY, "/old %s 301"), (rd.APACHE, "Redirect 301 /old %s"),
    (rd.APACHE, 'RedirectMatch 301 "^/old$" "%s"')])
@pytest.mark.parametrize("to,host,want", [
    ("https://chuzhoj.example/blog/a/", "acme.example", False),
    ("HTTP://chuzhoj.example/blog/a", "acme.example", False),
    ("//chuzhoj.example/blog/a/", "acme.example", False),
    ("https://acme.example/blog/a/", "acme.example", True),
    ("https://www.acme.example/blog/a/", "acme.example", True),
    ("https://acme.example/blog/a/", "www.acme.example", True),
    ("https://кухни.example/blog/a/", "xn--e1afg7a5b.example", False),
    ("https://кухни.example/blog/a/", "кухни.example".encode("idna").decode(), True),
    ("https://%{HTTP_HOST}/blog/a/", "acme.example", True)])
def test_rule_to_another_site_does_not_lead_to_the_page(kind, data, to, host, want):
    assert rd.leads((data % to).encode(), kind, "/blog/a/", host) is want
