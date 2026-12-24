"""Внутренние ссылки в тексте вышедших страниц (Issue #1359, этап 2): место в файле, согласие, PR, проверка, возврат.

Настоящий PostgreSQL, поддельный GitHub; живая страница это файл ветки main, переведенный в HTML."""
import re
import time
import uuid
from types import SimpleNamespace

import pytest
from markdown_it import MarkdownIt
from sqlalchemy import select, update
from test_page_edit import (  # noqa: F401
    SEEN,
    Deps,
    H,
    again,
    approve,
    cabinet,
    fresh,
    main_file,
    make_env,
    refused,
    rollback,
    slot,
    told_only_about_articles,  # noqa: F401 - фикстура для всех тестов файла
)
from test_publisher import make_client
from test_site_repo_publisher import PATH, SITE

from echo_api import page_edit as pe
from echo_api import page_watch
from echo_api.models import (
    AuditLog,
    Membership,
    PageEdit,
    PageEditSetting,
    PageTask,
    PageWatchPage,
    Site,
    SiteIndexPage,
    now,
)
from echo_api.publishing import live_page
from echo_api.publishing import page_links as pl
from echo_api.publishing.github_repo import blob_sha
from echo_api.publishing.page_file import PageFileError

SOURCE = SITE + "/blog/kak-vybrat/"
TARGET = SITE + "/blog/pismo-postavshchiku/"
HREF = "/blog/pismo-postavshchiku/"
TOPIC = "Письмо поставщику: образец"
BODY = """Первый абзац о кухнях и их размерах, он ни о чем другом не говорит.

Перед заказом отправьте **короткое** письмо поставщику и дождитесь ответа.

- письмо поставщику в списке

## Источники

Письмо поставщику из источников.
"""


def doc(body, head="title: 'Кухни'\ndescription: Старое описание"):
    return ("---\n%s\n---\n\n%s" % (head, body)).encode()


FILE = doc(BODY)
WRAPPED = "[письмо поставщику](%s)" % HREF


# ---------- место в файле ----------

def spots(body, topic=TOPIC, limit=2):
    return [(p.mode, p.text) for p in pl.places(doc(body), topic, limit)]


def test_words_of_the_paragraph_become_the_link():
    wrap, line = pl.places(FILE, TOPIC)
    assert (wrap.mode, wrap.text) == ("wrap", "письмо поставщику")
    assert (wrap.before, wrap.after) == ("Перед заказом отправьте короткое ", " и дождитесь ответа.")
    out, ops = pl.add(FILE, wrap, TARGET)
    assert out.decode() == FILE.decode().replace("** письмо поставщику", "** " + WRAPPED)
    assert pl.take(out, ops) == FILE and pl.put(FILE, ops) == out
    assert (line.mode, line.text) == ("line", TOPIC) and line.before.endswith("дождитесь ответа.")
    out, ops = pl.add(FILE, line, TARGET)
    assert out.decode() == FILE.decode().replace(
        "дождитесь ответа.\n", "дождитесь ответа.\n\nЧитайте также: [%s](%s).\n" % (TOPIC, HREF))
    assert pl.take(out, ops) == FILE


@pytest.mark.parametrize("change", [lambda b: b.replace(b"\n", b"\r\n"), lambda b: b"\xef\xbb\xbf" + b,
                                    lambda b: b.rstrip(b"\n")])
def test_other_bytes_stay(change):
    data = change(doc("Отправьте письмо поставщику сегодня."))
    for place in pl.places(data, TOPIC):
        out, ops = pl.add(data, place, TARGET)
        assert pl.take(out, ops) == data
        assert out.count(b"\r\n") == (0 if b"\r\n" not in data else out.count(b"\n"))


@pytest.mark.parametrize("body", [
    "- письмо поставщику", "1. письмо поставщику", "> письмо поставщику", "    письмо поставщику",
    "# Письмо поставщику",
    "Письмо поставщику\n===", "| письмо поставщику | да |", "Наше [письмо поставщику](/x/) тут",
    "Смотри `письмо поставщику`",
    "```\nписьмо поставщику\n\nписьмо поставщику\n```", "~~~\nписьмо поставщику\n\n```\n\nписьмо поставщику\n~~~",
    "Письмо поставщику {.cls}", "Письмо поставщику \\\\ и", "Письмо поставщику a@b.ru", "Письмо поставщику https://a.ru",
    "Письмо поставщику:", "Письмо поставщику <b>да</b>", "## Литература\n\nПисьмо поставщику", "[ref]: /письмо",
    "<div>\nПисьмо поставщику\n</div>", '<div class="x">\n\nПисьмо поставщику\n\n</div>',
    "<details>\n  <summary>а</summary>\n\nПисьмо поставщику\n\n</details>", "Письмо поставщику\n- пункт",
    "Письмо $поставщику$"])
def test_places_that_are_not_plain_text_are_skipped(body):
    assert spots(body) == []


@pytest.mark.parametrize("body", [
    "<!-- письмо\n\nписьмо поставщику\n\n-->", "<pre>\n\nписьмо поставщику\n\n</pre>", "{% raw %}\n\nПисьмо поставщику",
    "{{< x >}}\n\nПисьмо поставщику", "$$\n\nписьмо поставщику\n\n$$"])
def test_unclear_body_is_refused(body):
    with pytest.raises(PageFileError) as e:
        pl.places(doc(body), TOPIC)
    assert e.value.code == "unclear_body"


def test_text_after_closed_html_is_fine():
    body = '<div>\n\n<p>а</p>\n<img src="a.png">\n</div>\n\n<br/>\n\nГотовое письмо поставщику тут.'
    assert spots(body)[0] == ("wrap", "письмо поставщику")


TAIL = "\n\nИванов И. И. Письмо поставщику, 2020."


@pytest.mark.parametrize("title", [
    "## Источники", "## Список литературы", "### Использованные источники:", "Полезные ссылки\n---", "Источники\n===",
    "## Источники\n\n### Письмо и книги", "<h2 class='x'>Источники</h2>", "**Источники**", "__Источники:__",
    "Источники:", "Абзац\n## Источники", "## References"])
def test_section_of_sources_is_not_a_place(title):
    found = pl.places(doc("Кухни.\n\n" + title + TAIL), TOPIC)
    assert [(p.mode, p.before) for p in found] == [("line", "Кухни.")]


@pytest.mark.parametrize("title", ["## Источники\n\n## Как писать", "### Источники\n\n## Как писать", "## Цены",
                                   "## Источники\n\nКак писать\n---", "Мы проверили **источники** сами."])
def test_text_after_the_sources_is_a_place(title):
    assert spots(title + TAIL)[0] == ("wrap", "Письмо поставщику")


def test_new_paragraph_does_not_split_a_definition():
    data = doc("Письмо поставщику\n\n: определение")
    assert [p.mode for p in pl.places(data, TOPIC)] == ["wrap"]
    with pytest.raises(PageFileError):
        pl.locate(data, "line", len(data.decode().split("\n\n:")[0]), "Письмо")


@pytest.mark.parametrize("line", ["`" * 100_000 + "<!--", "а " + "`" * 20_000 + "<!--", "{{" + "`a" * 60_000,
    "`" * 200_000, "а " * 60_000, "<" * 200_000,
                                  "![a" * 60_000])
def test_hostile_file_is_read_quickly(line):
    began = time.monotonic()
    try:
        pl.places(doc(line), TOPIC)
    except PageFileError:
        pass
    assert time.monotonic() - began < 3


def test_huge_file_is_refused():
    with pytest.raises(PageFileError) as e:
        pl.places(doc("а" * pl.MAX_BYTES), TOPIC)
    assert e.value.code == "too_big"


def test_preview_shows_what_the_reader_sees():
    data = doc("Письмо поставщику и *еще*\nписьмо поставщику за ~5 минут, цена* дана &mdash; send_mail_now.")
    para = pl.paragraphs(data.decode())[0]
    place = pl._place(para, para.text.rindex("письмо"), para.text.rindex("письмо") + 17)
    assert (place.before, place.after) == ("Письмо поставщику и еще ", " за ~5 минут, цена* дана \u2014 send_mail_now.")


def test_size_limit_counts_the_link():
    data = doc("Письмо поставщику.\n\n")
    data += b"\n" * (pl.MAX_BYTES - len(data))
    with pytest.raises(PageFileError) as e:
        pl.add(data, pl.places(data, TOPIC)[0], TARGET)
    assert e.value.code == "too_big"
    with pytest.raises(PageFileError):
        pl.put(data, [[0, "а"]])


def test_file_of_a_header_alone():
    assert pl.places(b"---\ntitle: a\n---", TOPIC) == []


def test_code_that_shows_tags_does_not_hide_the_text():
    body = "```html\n<!-- шаблон -->\n<pre>\n```\n\n| `<style>` | тег |\n\nГотовое письмо поставщику тут."
    assert spots(body)[0] == ("wrap", "письмо поставщику")


@pytest.mark.parametrize("body, topic, words", [
    ("Образец такого письма для поставщика ниже.", TOPIC, "Образец такого письма для поставщика"),
    ("Письмо, поставщику.", TOPIC, None),  # знак препинания внутри ссылку рвет
    ("Письмо и еще много разных слов поставщику.", TOPIC, None),
    ("Просто письмо.", TOPIC, None),  # одно слово из трех: не о том
    ("Ответ!письмо поставщику", TOPIC, None),  # `![` стало бы картинкой
    ("Наш SDR-менеджер звонит.", "SDR-менеджер", "SDR-менеджер"),
    ("Два cafés рядом.", "caf", None),
    ("Два cafe\u0301 рядом.", "cafe", None),  # ударение отдельным знаком
])
def test_which_words_are_taken(body, topic, words):
    assert [t for m, t in spots(body, topic) if m == "wrap"] == ([words] if words else [])


def test_link_that_breaks_the_markup_is_refused():
    data = doc("Это **письмо поставщику**ом важно.")
    place = next(p for p in pl.places(doc("Это **письмо поставщику** ом важно."), TOPIC) if p.mode == "wrap")
    with pytest.raises(PageFileError) as e:
        pl.add(data, place, TARGET)
    assert e.value.code == "bad_place"


def test_line_text_and_final_stop():
    assert pl.line_text('Как "писать" [письма] | Сайт.') == "Как писать письма Сайт"
    place = next(p for p in pl.places(doc("Абзац текста."), "Что такое SDR?") if p.mode == "line")
    out = pl.add(doc("Абзац текста."), place, TARGET)[0].decode()
    assert out.endswith("Читайте также: [Что такое SDR?](%s)" % HREF)


@pytest.mark.parametrize("text, found", [
    ("[a](%s)" % HREF, True), ("[a](%s%s)" % (SITE, HREF.rstrip("/")), True), ("[a](%s#x)" % HREF, True),
    ("[a](/blog/pismo-postavshchiku-2/)", False), ("[a](%sdalshe/)" % HREF, False), ("текст", False),
    ("[a](/en%s)" % HREF, False), ("[a](https://other.example%s)" % HREF, False),
    ("[a](https://www.acme.example%s)" % HREF, True)])
def test_known_link(text, found):
    assert pl.has(doc(text), TARGET) is found


@pytest.mark.parametrize("path", ["/uslugi/%EF%F0%EE/", "/a%2Fb/", "/a%2fb/"])
def test_address_that_cannot_be_rewritten(st, path):
    """Старая кодировка и `%2F` при перекодировании стали бы другой страницей, а сверка этого не заметила бы."""
    with pytest.raises(PageFileError) as e:
        pl.href_of(SITE + path)
    assert e.value.code == "bad_target"
    refused("bad_target", find, st, url=SITE + path)
    refused("bad_target", propose, st, url=SITE + path)
    assert len({pl.page_id(SITE + p) for p in (path, "/uslugi/%EF%BF%BD%EF%BF%BD%EF%BF%BD/", "/a/b/")}) == 3


def test_cyrillic_address():
    url = "https://xn--e1afmkfd.xn--p1ai/блог/письмо/"
    assert re.fullmatch(r"[/%A-F0-9]+", pl.href_of(url)) and pl.has(doc("[a](%s)" % pl.href_of(url)), url)
    assert pl.has(doc("[a](/блог/письмо/)"), url) and pl.has(doc("[a](https://пример.рф/блог/письмо)"), url)
    assert pl.page_id("https://www.пример.рф/блог/") == pl.page_id("http://xn--e1afmkfd.xn--p1ai/%D0%B1%D0%BB%D0%BE%D0%B3")
    assert pl.page_id("mailto:a@b.ru") == pl.page_id("https://[x") == ""


def test_place_from_the_request_is_not_trusted():
    text = FILE.decode()
    at = text.index("письмо поставщику и")
    assert pl.locate(FILE, "wrap", at, "письмо поставщику")[0].text == "письмо поставщику"
    for mode, where, words in [
            ("wrap", at, "письмо"[:3]), ("wrap", at + 1, "исьмо"), ("wrap", at, "письмо покупателю"),
            ("wrap", 0, "---"),
            ("wrap", text.index("письмо поставщику в списке"), "письмо поставщику"),
            ("wrap", text.index("Кухни"), "Кухни"),
            ("wrap", text.index("Письмо поставщику из"), "Письмо"), ("line", 5, "Текст"), ("wrap", 10 ** 6, "x"),
            ("wrap", text.index("**короткое"), "**короткое**"), ("wrap", text.index("короткое"), "короткое** письмо")]:
        with pytest.raises(PageFileError) as e:
            pl.locate(FILE, mode, where, words)
        assert e.value.code == "bad_place", (mode, where, words)
    lines = doc("Письмо\nпоставщику тут.")
    with pytest.raises(PageFileError):
        pl.locate(lines, "wrap", lines.decode().index("Письмо"), "Письмо\nпоставщику")
    end = text.index("ответа.") + len("ответа.")
    for words in ("[x](javascript:1)", "", "а\nб", " а", "а\u202eб", "а\u200bб", "а\x01б"):
        with pytest.raises(PageFileError) as e:
            pl.locate(FILE, "line", end, words)
        assert e.value.code == "bad_value"


# ---------- живая страница ----------

def head_of(html, headers=()):
    fetcher = SimpleNamespace(get=lambda url, limit: SimpleNamespace(status=200, url=SOURCE, text=html,
                                                                     headers=list(headers)))
    return live_page.head(SOURCE, fetcher_factory=lambda hosts: fetcher)


@pytest.mark.parametrize("h1", ["Письмо<br>поставщику", "Письмо<br/>поставщику",
                                "<div>Письмо</div><div>поставщику</div>",
                                "<p>Письмо<p>поставщику", "Пись&shy;мо постав\u200bщику",
                                "<span>Пись</span>мо поставщику"])
def test_heading_is_read_as_seen(st, h1):
    st.deps.heads[TARGET] = head_of("<h1>%s</h1>" % h1)
    found = find(st)
    assert found["title"] == "Письмо поставщику"
    assert [p["text"] for p in found["sources"][0]["places"]] == ["письмо поставщику", "Письмо поставщику"]


def test_live_page_links_and_robots():
    head = head_of('<h1>Кухни  и  цены</h1><a href="../pismo-postavshchiku">а</a><a rel="nofollow" href="/b/">б</a>'
                   '<a href="//[x">в</a><a href="https://other.example/c/?q=1#z">г</a>'
                   '<meta name="robots" content="noindex, follow">',
                   [("X-Robots-Tag", "googlebot: nofollow")])
    assert head.links == {"acme.example/blog/pismo-postavshchiku", "other.example/c"}
    assert {"noindex", "nofollow"} <= head.robots and head.h1 == "Кухни и цены"
    assert head_of('<base href="/d/"><a href="e/">x</a>').links == {"acme.example/d/e"}
    assert head_of('<base href="/d/"><base href="/z/"><a href="e/">x</a>').links == {"acme.example/d/e"}
    assert head_of('<meta name="googlebot" content="noindex">').robots == {"noindex"}
    assert head_of('<base href="http://[x"><a href="/e/">x</a>').links == {"acme.example/e"}
    assert head_of('<link rel="canonical" href="http://[x">').state == "mismatch"
    hidden = '<noscript><a href="/e/">x</a></noscript><template><a href="/f/">x</a></template>'
    assert head_of(hidden).links == frozenset()


@pytest.mark.parametrize("meta, header, rules", [
    ("index, follow, max-image-preview:none, max-snippet:-1", "", {"index", "follow"}),
    ("none", "", {"none"}), ("", "yandex: noindex, nofollow", set()),
    ("", "googlebot: noindex, nofollow", {"noindex", "nofollow"}),
    ("", "noindex", {"noindex"}), ("", "unavailable_after: 25 Jun 2030 15:00:00 PST, noindex", {"noindex"}),
    ("", "unavailable_after: Fri, 25 Jun 2030 15:00:00 GMT, noindex", {"noindex"})])
def test_robots_rules_that_apply_to_google(meta, header, rules):
    assert head_of('<meta name="robots" content="%s">' % meta, [("X-Robots-Tag", header)]).robots == rules


# ---------- путь правки ----------

class LinkDeps(Deps):
    """Страница-источник это собранный файл ветки main, страница-цель открыта и называется TOPIC."""

    nofollow = False

    def head(self, url):
        self.seen.append(url)
        if url in self.heads:
            return self.heads[url]
        slug = url.rstrip("/").rsplit("/", 1)[1]
        files = self.gh.branches["main"]["files"]
        if self.built:
            self.shown = dict(files)
        data = self.shown.get(PATH.replace("kak-vybrat", slug))
        if data is None:
            return live_page.Head("not_found")
        text = data.decode()
        html = "<title>Кухни</title>" + MarkdownIt().enable("strikethrough").render(text[pl.body_start(text):])
        if self.nofollow:
            html = html.replace("<a ", '<a rel="nofollow" ')
        fetcher = SimpleNamespace(get=lambda u, limit: SimpleNamespace(status=200, url=url, text=html, headers=[]))
        return live_page.head(url, fetcher_factory=lambda hosts: fetcher)


def link_env(db, data=FILE, **kw):
    e = make_env(db, data=data, **kw)
    e.deps = LinkDeps(e.gh)
    e.deps.heads[TARGET] = live_page.Head("ok", TOPIC + " | Сайт", None, h1=TOPIC)
    return e


@pytest.fixture
def st(db):
    return link_env(db)


def find(e, source=SOURCE, url=TARGET):
    slot(e.db)
    return pe.find_links(e.db, client_id=e.cid, url=url, source=source, deps=e.deps)


def propose(e, n=0, url=TARGET, source=SOURCE, **over):
    pe._LINK_AT.clear()  # в тестах время не идет
    place = over.pop("place", None)
    if place is None:
        data = main_file(e)
        p = pl.places(data, TOPIC)[n]
        place = {"mode": p.mode, "at": p.at, "text": p.text, "file_sha": blob_sha(data)}
    slot(e.db)
    return pe.propose_link(e.db, client_id=e.cid, user_id=e.uid, url=url, source=source, deps=e.deps,
                           **{**place, **over})


def test_owner_agrees_and_the_link_is_on_the_page(st):
    found = find(st)
    assert (found["url"], found["title"]) == (TARGET, TOPIC)
    [source] = found["sources"]
    assert source["url"] == SOURCE and [p["mode"] for p in source["places"]] == ["wrap", "line"]
    p = source["places"][0]
    edit = propose(st, place={"mode": p["mode"], "at": p["at"], "text": p["text"], "file_sha": source["file_sha"]})
    assert st.gh.writes() == [] and edit.status == "proposed"
    approve(st, edit)
    assert fresh(st, edit).status == "verified" and len(st.gh.merges) == 1
    assert main_file(st).decode() == FILE.decode().replace("** письмо поставщику", "** " + WRAPPED)
    pr = st.gh.prs[1]
    assert pr["head"] == "echo/edit-" + edit.mark
    title, body = pe._pull_text(edit)
    assert title == "Внутренняя ссылка: kak-vybrat" and TARGET in body and "`письмо поставщику`" in body
    seen = pe.view(st.db, st.cid)["edits"][0]
    assert seen["link"] == {"url": TARGET, "title": TOPIC, "mode": "wrap", "text": "письмо поставщику",
                            "before": "Перед заказом отправьте короткое ", "after": " и дождитесь ответа."}
    journal = st.db.scalars(select(AuditLog).where(AuditLog.action.like("page_edit.%"))).all()
    assert not any("поставщ" in str(j.detail) or "blog" in str(j.detail) for j in journal)


@pytest.mark.parametrize("n", [0, 1])
def test_rollback_removes_the_link(st, n):
    edit = propose(st, n)
    approve(st, edit)
    assert HREF.encode() in main_file(st)
    st.deps.built = False
    back = rollback(st, edit)
    assert fresh(st, back).status == "merged" and main_file(st) == FILE  # страница еще со ссылкой
    st.deps.built = True
    assert again(st, back).status == "verified" and fresh(st, edit).status == "rolled_back"
    assert "убирает ссылку" in pe._pull_text(back)[1]


def test_link_is_verified_only_when_the_page_links(st):
    st.deps.nofollow = True
    edit = propose(st)
    approve(st, edit)
    assert fresh(st, edit).status == "merged"
    st.deps.nofollow = False
    assert again(st, edit).status == "verified"


def test_changed_file_is_not_merged(st):
    edit = propose(st)
    st.gh.foreign_file(PATH, FILE + b"x")
    approve(st, edit)
    assert (fresh(st, edit).status, edit.error) == ("stale", "changed") and st.gh.writes() == []
    refused("stale", propose, st, file_sha="0" * 40)


@pytest.mark.parametrize("change, status", [
    (lambda f: f + "Еще абзац".encode(), "verified"),
    (lambda f: f.replace(HREF.encode(), b"/blog/other/"), "diverged")])
def test_owner_merges_and_edits(st, change, status):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    st.gh.merge(1)
    st.gh.foreign_file(PATH, change(main_file(st)))
    assert again(st, edit).status == status


@pytest.mark.parametrize("change, status", [
    (lambda f: f + "Еще абзац".encode(), "verified"),
    (lambda f: f + ("[а](%s)" % HREF).encode(), "diverged")])
def test_owner_changes_the_rollback(st, change, status):
    edit = propose(st)
    approve(st, edit)
    st.gh.protected = True
    back = rollback(st, edit)
    st.gh.merge(2)
    st.gh.foreign_file(PATH, change(main_file(st)))
    assert again(st, back).status == status


def test_two_links_of_one_page_do_not_replace_each_other(st):
    st.deps.built = False
    st.deps.shown = {PATH: FILE}
    first = propose(st)
    approve(st, first)
    st.deps.shown = {PATH: main_file(st)}
    second = propose_other(st)
    approve(st, second)
    assert [fresh(st, x).status for x in (first, second)] == ["merged", "merged"]
    st.deps.built = True
    assert [again(st, x).status for x in (first, second)] == ["verified", "verified"]
    early = rollback(st, first)  # файл уже с двумя ссылками: первую убирают после второй
    assert (fresh(st, early).status, early.error) == ("stale", "changed_since")
    rollback(st, second)
    rollback(st, first)
    assert main_file(st) == FILE


def propose_other(st):
    other = SITE + "/kontakty/"  # страница вне раздела статей, но того же сайта
    st.deps.heads[other] = live_page.Head("ok", "Размеры кухни")
    data = main_file(st)
    p = pl.places(data, "Размеры кухни")[-1]
    return propose(st, url=other, place={"mode": p.mode, "at": p.at, "text": p.text, "file_sha": blob_sha(data)})


# ---------- отказы ----------

@pytest.mark.parametrize("url", ["https://other.example/blog/a/", SITE + "/", SITE, "http://acme.example/blog/a/",
                                 SITE + "/blog/a/?x=1", SITE + "/a/#b",
                                 SITE + "/a/../b/", SITE + "/a/%2E%2e/b/", SITE + "/a//b/",
                                 "javascript:alert(1)", "https://[x", ""])
def test_target_is_a_page_of_the_same_site(st, url):
    refused("bad_target", find, st, url=url)
    refused("bad_target", propose, st, url=url)
    assert st.gh.calls == [] and st.deps.seen == []


@pytest.mark.parametrize("source", ["https://other.example/blog/a/", SITE + "/", SITE + "/kontakty/"])
def test_source_is_a_page_of_the_section(st, source):
    refused("not_in_format", find, st, source=source)
    refused("not_in_format", propose, st, source=source)
    assert st.gh.calls == [] and st.deps.seen == []


def test_page_does_not_link_to_itself(st):
    refused("same_page", find, st, url=SOURCE)
    refused("same_page", propose, st, url=SOURCE)


@pytest.mark.parametrize("head, code", [
    (live_page.Head("not_found"), "target_not_found"), (live_page.Head("not_ready"), "target_not_ready"),
    (live_page.Head("mismatch"), "target_mismatch"),
    (live_page.Head("ok", TOPIC, robots=frozenset({"noindex"})), "target_closed"),
    (live_page.Head("ok", TOPIC, robots=frozenset({"none"})), "target_closed")])
def test_dead_or_closed_target(st, head, code):
    st.deps.heads[TARGET] = head
    refused(code, find, st)
    refused(code, propose, st)


@pytest.mark.parametrize("over, code", [
    ({"state": "not_found"}, "page_not_found"), ({"robots": frozenset({"noindex"})}, "source_closed"),
    ({"robots": frozenset({"nofollow"})}, "source_closed"), ({"robots": frozenset({"none"})}, "source_closed"),
    ({"links": frozenset({"acme.example/blog/pismo-postavshchiku"})}, "already_linked")])
def test_source_page_that_gives_nothing(st, over, code):
    st.deps.heads[SOURCE] = live_page.Head(**{"state": "ok", "title": "Кухни", **over})
    refused(code, find, st)
    refused(code, propose, st)


def test_text_must_come_from_this_file(st):
    st.deps.heads[SOURCE] = live_page.Head("ok", "Кухни", text="совсем другой текст")
    refused("text_not_used", propose, st)
    refused("text_not_used", find, st)
    st.deps.heads[SOURCE] = live_page.Head("ok", "Кухни", text=live_page.norm_text(
        "Перед заказом отправьте короткое письмо поставщику и дождитесь ответа."))
    st.gh.foreign_file(PATH, doc(BODY.replace("## Источники", "Письмо поставщику, еще не на сайте.\n\n## Источники")))
    [place] = find(st)["sources"][0]["places"]
    assert (place["mode"], place["before"]) == ("wrap", "Перед заказом отправьте короткое ")


def test_file_that_already_links(db):
    e = link_env(db, data=doc("Есть [ссылка](%s).\n\nОтправьте письмо поставщику." % HREF))
    e.deps.heads[SOURCE] = live_page.Head("ok", "Кухни", text="отправьте письмо поставщику.")  # на сайте ее еще нет
    refused("already_linked", find, e)
    refused("already_linked", propose, e)


def test_mdx_and_file_without_paragraphs(db):
    e = link_env(db, data=doc("- только список"))
    refused("no_place", find, e)
    e.gh.branches["main"]["files"] = {PATH.replace(".md", ".mdx"): FILE}
    refused("file_unsupported", find, e)
    refused("file_unsupported", propose, e, place={"mode": "wrap", "at": 0, "text": "x", "file_sha": blob_sha(FILE)})


def test_without_permission_nothing_is_read(db):
    e = link_env(db, on=False)
    refused("permission_off", find, e)
    refused("permission_off", propose, e)
    assert e.gh.calls == [] and e.deps.seen == []


def test_reads_are_rate_limited(st):
    find(st)
    refused("rate_limited", pe.find_links, st.db, client_id=st.cid, url=TARGET, source=SOURCE, deps=st.deps)


def test_place_is_taken_right_after_the_search(st):
    """Между подбором и щелчком проходит секунда: пауза чтений (10 секунд) выбору не мешает, частым повторам мешает."""
    pe._LINK_AT.clear()
    source = find(st)["sources"][0]
    p = source["places"][0]
    ask = {"client_id": st.cid, "user_id": st.uid, "url": TARGET, "source": SOURCE, "file_sha": source["file_sha"],
           "mode": p["mode"], "at": p["at"], "text": p["text"], "deps": st.deps}
    assert pe.propose_link(st.db, **ask).status == "proposed"
    st.gh.calls.clear()
    refused("busy", pe.propose_link, st.db, **ask)
    assert st.gh.calls == []


@pytest.mark.parametrize("head", ["title: 'К'\ndescription: >-\n  две\n  строки", "description: ''", "title:\n  - x"])
def test_header_does_not_matter_for_a_link(db, head):
    e = link_env(db, data=doc(BODY, head))
    edit = propose(e)
    approve(e, edit)
    assert fresh(e, edit).status == "verified" and edit.before_title == "Кухни"


def test_header_changed_after_the_merge_is_not_a_difference(st):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    st.gh.merge(1)
    st.gh.foreign_file(PATH, main_file(st).replace("description: Старое".encode(),
        "description: >-\n  Старое".encode()))
    assert again(st, edit).status == "verified"


@pytest.mark.parametrize("text", ["за ~5 минут", "цена* дана", "через send_mail_now", "письма &mdash; да",
    "~~было~~ стало"])
def test_ordinary_marks_in_the_paragraph(db, text):
    e = link_env(db, data=doc("Отправьте письмо поставщику %s." % text))
    assert propose(e).status == "proposed"


def test_only_places_that_will_be_accepted_are_shown(st):
    st.deps.heads[TARGET] = live_page.Head("ok", "", h1="Письмо\x00 поставщику &copy; 2026")
    found = find(st)
    assert found["title"] == "Письмо поставщику &copy; 2026"
    assert [p["mode"] for p in found["sources"][0]["places"]] == ["wrap"]
    assert propose(st).links[0]["title"] == found["title"]
    st.deps.heads[TARGET] = live_page.Head("ok", "")  # заголовка нет совсем: подставить нечего
    refused("no_place", find, st)


def test_previous_permission_asks_to_read_the_new_text(st):
    assert pe.view(st.db, st.cid)["renew"] is False
    st.db.execute(update(PageEditSetting).values(version="2026-12-22.1"))
    st.db.commit()
    seen = pe.view(st.db, st.cid)
    assert (seen["enabled"], seen["renew"]) == (False, True)
    refused("permission_off", find, st)


# ---------- подбор страниц ----------

def watch(e, slug, title, bucket=page_watch.INDEXED, cid=None, site=None):
    url = "%s/blog/%s/" % (SITE, slug)
    cid = cid or e.cid
    e.db.add(PageWatchPage(client_id=cid, url=url, bucket=bucket, inspected_at=now()))
    e.db.add(SiteIndexPage(client_id=cid, site_id=site or e.site, url=url, kind="page", title=title))
    e.db.commit()
    e.gh.foreign_file(PATH.replace("kak-vybrat", slug), FILE)
    return url


def test_sources_are_read_pages_closest_by_topic(st):
    watch(st, "kak-vybrat", "Кухни и письма")
    best = watch(st, "zapros", "Как написать письмо поставщику")
    watch(st, "ne-chitan", "Письмо поставщику", bucket="not_crawled")
    watch(st, "chuzhoe", "Погода")
    watch(st, "pismo-postavshchiku", TOPIC)  # сама страница-цель
    other = make_client(st.db, slug="page-links-other")
    site = st.db.scalar(select(Site.id).where(Site.client_id == other))
    watch(st, "sosed", "Письмо поставщику: образец", cid=other, site=site)
    st.db.add(SiteIndexPage(client_id=st.cid, site_id=st.site, url=SITE + "/blog/sosed/", kind="page", title=TOPIC))
    st.db.commit()  # у нас эта страница не проверена, а в индексе она только у соседа
    found = find(st, source=None)["sources"]
    assert [s["url"] for s in found] == [best, SOURCE] and found[0]["title"] == "Как написать письмо поставщику"


def test_source_with_an_open_edit_or_many_links_is_not_offered(st, monkeypatch):
    watch(st, "kak-vybrat", "Письмо поставщику")
    edit = propose(st)
    assert find(st, source=None)["sources"] == []
    other = make_client(st.db, slug="page-links-owner")  # такая же правка чужого сайта подбору не мешает
    own = edit.client_id, edit.site_id
    site = st.db.scalar(select(Site.id).where(Site.client_id == other))
    st.db.execute(update(PageEdit).values(client_id=other, site_id=site))
    st.db.commit()
    assert len(find(st, source=None)["sources"]) == 1
    st.db.execute(update(PageEdit).values(client_id=own[0], site_id=own[1]))
    st.db.commit()
    approve(st, edit)
    st.db.execute(update(PageEdit).values(links=[{**edit.links[0], "url": SITE + "/x/"}]))
    st.db.commit()
    st.gh.foreign_file(PATH, FILE)
    assert len(find(st, source=None)["sources"]) == 1
    monkeypatch.setattr(pe, "LINKS_FROM", 1)
    assert find(st, source=None)["sources"] == []


def test_bad_source_does_not_stop_the_search_and_reads_are_bounded(st, monkeypatch):
    for n in range(8):
        watch(st, "s%d" % n, "Письмо поставщику")
    st.gh.branches["main"]["files"].pop(PATH.replace("kak-vybrat", "s0"))
    assert [s["url"][-3:-1] for s in find(st, source=None)["sources"]] == ["s1", "s2", "s3"]
    monkeypatch.setattr(pe, "SOURCES_READ", 2)
    assert [s["url"][-3:-1] for s in find(st, source=None)["sources"]] == ["s1"]
    monkeypatch.setattr(pe, "SOURCES_TIME", -1.0)
    assert find(st, source=None)["sources"] == []


def test_source_google_does_not_hold_is_refused(st):
    watch(st, "kak-vybrat", "Кухни", bucket="crawled_not_indexed")
    refused("source_not_read", find, st)
    refused("source_not_read", propose, st)
    other = make_client(st.db, slug="page-links-bucket")  # состояние у чужого клиента ничего не решает
    st.db.execute(update(PageWatchPage).values(client_id=other))
    st.db.commit()
    assert find(st)["sources"]


# ---------- очередь и кабинет ----------

def test_queue_item_of_the_target_goes_to_work_and_then_done(st, monkeypatch):
    def decide(db, client_id, url, kind, status, user_id, role="client"):
        db.add(PageTask(client_id=client_id, url=url, kind=kind, status=status, decided_by=user_id))
        db.commit()
    monkeypatch.setattr(page_watch, "decide", decide)
    st.db.add(PageTask(client_id=st.cid, url=SOURCE, kind="title", status="in_work", decided_by=st.uid))
    st.db.commit()
    approve(st, propose(st))
    assert {(t.url, t.kind, t.status) for t in st.db.scalars(select(PageTask))} == {
        (TARGET, "links", "done"), (SOURCE, "title", "in_work")}


def test_preview_covers_the_link(st):
    edit = propose(st)
    was = edit.preview_sha
    edit.links = [{**edit.links[0], "url": SITE + "/blog/drugoe/"}]
    assert pe.preview_sha(edit) != was


def test_cabinet_link_flow(cabinet, db):  # noqa: F811
    web, gh, cid = cabinet
    gh.foreign_file(PATH, FILE)
    from echo_api.main import app

    deps = LinkDeps(gh)
    deps.heads[TARGET] = live_page.Head("ok", TOPIC)
    app.dependency_overrides[pe.get_deps] = lambda: deps
    base = "/api/site/page-edit"
    ask = {"url": TARGET, "source": SOURCE}
    assert web.post(base + "/links", json=ask, headers=H).json() == {"error": "permission_off"}
    web.put(base + "/permission", json={"enabled": True, "version": pe.PERMISSION_VERSION, **SEEN}, headers=H)
    source = web.post(base + "/links", json=ask, headers=H).json()["sources"][0]
    p = source["places"][0]
    body = {**ask, "file_sha": source["file_sha"], "mode": p["mode"], "at": p["at"], "text": p["text"]}
    slot(db)
    for bad in ({"mode": "raw"}, {"at": True}, {"at": -1}, {"text": ""}, {"href": "/x/"}):
        assert web.post(base + "/links/proposals", json={**body, **bad}, headers=H).status_code == 422
    edit = web.post(base + "/links/proposals", json=body, headers=H).json()["edits"][0]
    v = web.post(base + "/%s/approve" % edit["id"], json={"preview_sha": edit["preview_sha"]}, headers=H).json()
    assert v["edits"][0]["status"] == "verified" and WRAPPED.encode() in gh.branches["main"]["files"][PATH]
    db.execute(update(Membership).where(Membership.client_id == cid).values(role="member"))
    db.commit()
    for path, sent in (("/links", ask), ("/links/proposals", body)):
        assert web.post(base + path, json=sent, headers=H).status_code == 403
        assert web.post(base + path, json=sent).status_code == 403  # без Origin
    assert uuid.UUID(edit["id"])
