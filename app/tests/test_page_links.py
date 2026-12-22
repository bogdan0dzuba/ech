"""Внутренние ссылки в тексте вышедших страниц (Issue #1359, этап 2): место в файле, согласие, PR, проверка, возврат.

Настоящий PostgreSQL, поддельный GitHub; живая страница это файл ветки main, переведенный в HTML."""
import re
import uuid
from types import SimpleNamespace

import pytest
from markdown_it import MarkdownIt
from sqlalchemy import select, update
from test_page_edit import H, Deps, again, approve, cabinet, fresh, main_file, make_env, refused, rollback, slot  # noqa: F401
from test_publisher import make_client
from test_site_repo_publisher import PATH, SITE

from echo_api import page_edit as pe
from echo_api import page_watch
from echo_api.models import AuditLog, Membership, PageEdit, PageTask, PageWatchPage, Site, SiteIndexPage, now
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
    out, ops = pl.add(FILE, wrap, HREF)
    assert out.decode() == FILE.decode().replace("** письмо поставщику", "** " + WRAPPED)
    assert pl.take(out, ops) == FILE and pl.put(FILE, ops) == out
    assert (line.mode, line.text) == ("line", TOPIC) and line.before.endswith("дождитесь ответа.")
    out, ops = pl.add(FILE, line, HREF)
    assert out.decode() == FILE.decode().replace(
        "дождитесь ответа.\n", "дождитесь ответа.\n\nЧитайте также: [%s](%s).\n" % (TOPIC, HREF))
    assert pl.take(out, ops) == FILE


@pytest.mark.parametrize("change", [lambda b: b.replace(b"\n", b"\r\n"), lambda b: b"\xef\xbb\xbf" + b,
                                    lambda b: b.rstrip(b"\n")])
def test_other_bytes_stay(change):
    data = change(doc("Отправьте письмо поставщику сегодня."))
    for place in pl.places(data, TOPIC):
        out, ops = pl.add(data, place, HREF)
        assert pl.take(out, ops) == data
        assert out.count(b"\r\n") == (0 if b"\r\n" not in data else out.count(b"\n"))


@pytest.mark.parametrize("body", [
    "- письмо поставщику", "1. письмо поставщику", "> письмо поставщику", "    письмо поставщику", "# Письмо поставщику",
    "Письмо поставщику\n===", "| письмо поставщику | да |", "Наше [письмо поставщику](/x/) тут", "Смотри `письмо поставщику`",
    "```\nписьмо поставщику\n\nписьмо поставщику\n```", "~~~\nписьмо поставщику\n\n```\n\nписьмо поставщику\n~~~",
    "Письмо поставщику {.cls}", "Письмо поставщику \\\\ и", "Письмо поставщику a@b.ru", "Письмо поставщику https://a.ru",
    "Письмо поставщику:", "Письмо поставщику <b>да</b>", "## Литература\n\nПисьмо поставщику", "[ref]: /письмо",
    "<div>\nПисьмо поставщику\n</div>", "Письмо поставщику\n- пункт", "Письмо $поставщику$"])
def test_places_that_are_not_plain_text_are_skipped(body):
    assert spots(body) == []


@pytest.mark.parametrize("body", [
    "<!-- письмо\n\nписьмо поставщику\n\n-->", "<pre>\n\nписьмо поставщику\n\n</pre>", "{% raw %}\n\nПисьмо поставщику",
    "{{< x >}}\n\nПисьмо поставщику", "$$\n\nписьмо поставщику\n\n$$"])
def test_unclear_body_is_refused(body):
    with pytest.raises(PageFileError) as e:
        pl.places(doc(body), TOPIC)
    assert e.value.code == "unclear_body"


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
])
def test_which_words_are_taken(body, topic, words):
    assert [t for m, t in spots(body, topic) if m == "wrap"] == ([words] if words else [])


def test_link_that_breaks_the_markup_is_refused():
    data = doc("Это **письмо поставщику**ом важно.")
    place = next(p for p in pl.places(doc("Это **письмо поставщику** ом важно."), TOPIC) if p.mode == "wrap")
    with pytest.raises(PageFileError) as e:
        pl.add(data, place, HREF)
    assert e.value.code == "bad_place"


def test_line_text_and_final_stop():
    assert pl.line_text('Как "писать" [письма] | Сайт.') == "Как писать письма Сайт"
    place = next(p for p in pl.places(doc("Абзац текста."), "Что такое SDR?") if p.mode == "line")
    assert pl.add(doc("Абзац текста."), place, HREF)[0].decode().endswith("Читайте также: [Что такое SDR?](%s)" % HREF)


@pytest.mark.parametrize("text, found", [
    ("[a](%s)" % HREF, True), ("[a](%s%s)" % (SITE, HREF.rstrip("/")), True), ("[a](%s#x)" % HREF, True),
    ("[a](/blog/pismo-postavshchiku-2/)", False), ("[a](%sdalshe/)" % HREF, False), ("текст", False)])
def test_known_link(text, found):
    assert pl.has(doc(text), HREF) is found


def test_cyrillic_address():
    href = pl.href_of("https://xn--e1afmkfd.xn--p1ai/блог/письмо/")
    assert re.fullmatch(r"[/%A-F0-9]+", href) and pl.has(doc("[a](/блог/письмо/)"), href)
    assert pl.page_id("https://www.пример.рф/блог/") == pl.page_id("http://xn--e1afmkfd.xn--p1ai/%D0%B1%D0%BB%D0%BE%D0%B3")
    assert pl.page_id("mailto:a@b.ru") == pl.page_id("https://[x") == ""


def test_place_from_the_request_is_not_trusted():
    text = FILE.decode()
    at = text.index("письмо поставщику и")
    assert pl.locate(FILE, "wrap", at, "письмо поставщику")[0].text == "письмо поставщику"
    for mode, where, words in [
            ("wrap", at, "письмо"[:3]), ("wrap", at + 1, "исьмо"), ("wrap", at, "письмо покупателю"), ("wrap", 0, "---"),
            ("wrap", text.index("письмо поставщику в списке"), "письмо поставщику"), ("wrap", text.index("Кухни"), "Кухни"),
            ("wrap", text.index("Письмо поставщику из"), "Письмо"), ("line", 5, "Текст"), ("wrap", 10 ** 6, "x"),
            ("wrap", text.index("**короткое"), "**короткое**")]:
        with pytest.raises(PageFileError) as e:
            pl.locate(FILE, mode, where, words)
        assert e.value.code == "bad_place", (mode, where, words)
    end = text.index("ответа.") + len("ответа.")
    for words in ("[x](javascript:1)", "", "а\nб", " а"):
        with pytest.raises(PageFileError) as e:
            pl.locate(FILE, "line", end, words)
        assert e.value.code == "bad_value"


# ---------- живая страница ----------

def head_of(html, headers=()):
    fetcher = SimpleNamespace(get=lambda url, limit: SimpleNamespace(status=200, url=SOURCE, text=html,
                                                                     headers=list(headers)))
    return live_page.head(SOURCE, fetcher_factory=lambda hosts: fetcher)


def test_live_page_links_and_robots():
    head = head_of('<h1>Кухни  и  цены</h1><a href="../pismo-postavshchiku">а</a><a rel="nofollow" href="/b/">б</a>'
                   '<a href="//[x">в</a><a href="https://other.example/c/?q=1#z">г</a><meta name="robots" content="noindex, follow">',
                   [("X-Robots-Tag", "googlebot: nofollow")])
    assert head.links == {"acme.example/blog/pismo-postavshchiku", "other.example/c"}
    assert {"noindex", "nofollow"} <= head.robots and head.h1 == "Кухни и цены"
    assert head_of('<base href="/d/"><a href="e/">x</a>').links == {"acme.example/d/e"}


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
        html = "<title>Кухни</title>" + MarkdownIt().render(text[pl.body_start(text):])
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
    place = over.pop("place", None)
    if place is None:
        data = main_file(e)
        p = pl.places(data, TOPIC)[n]
        place = {"mode": p.mode, "at": p.at, "text": p.text, "file_sha": blob_sha(data)}
    slot(e.db)
    return pe.propose_link(e.db, client_id=e.cid, user_id=e.uid, url=url, source=source, deps=e.deps, **{**place, **over})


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
    (lambda f: f + "Еще абзац".encode(), "verified"), (lambda f: f.replace(HREF.encode(), b"/blog/other/"), "diverged")])
def test_owner_merges_and_edits(st, change, status):
    edit = propose(st)
    st.gh.protected = True
    approve(st, edit)
    st.gh.merge(1)
    st.gh.foreign_file(PATH, change(main_file(st)))
    assert again(st, edit).status == status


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
                                 SITE + "/blog/a/?x=1", SITE + "/a/#b", "javascript:alert(1)", "https://[x", ""])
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
    refused("rate_limited", pe.propose_link, st.db, client_id=st.cid, user_id=st.uid, url=TARGET, source=SOURCE,
            file_sha="0", mode="wrap", at=0, text="x", deps=st.deps)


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
    found = find(st, source=None)["sources"]
    assert [s["url"] for s in found] == [best, SOURCE] and found[0]["title"] == "Как написать письмо поставщику"


def test_source_with_an_open_edit_or_many_links_is_not_offered(st, monkeypatch):
    watch(st, "kak-vybrat", "Письмо поставщику")
    edit = propose(st)
    assert find(st, source=None)["sources"] == []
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
    def decide(db, client_id, url, kind, status, user_id):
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
    web.put(base + "/permission", json={"enabled": True, "version": pe.PERMISSION_VERSION}, headers=H)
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
