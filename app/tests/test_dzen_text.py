"""Разметка файла ленты Дзена (publishing/dzen_text.py, Issue #1938): отбор как у ленты блога, предел файла."""
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree

import pytest

from echo_api import dzen_feed
from echo_api.publishing import dzen_text
from echo_api.publishing.dzen_text import Item, Voice, body, feed
from echo_api.publishing.mdrender import render_markdown

REPO_DIR = Path(__file__).resolve().parents[2]
SHARED = json.loads((REPO_DIR / "site/test/dzen-cases.json").read_text())
BLOG = Voice(SHARED["site"]["name"], SHARED["site"]["siteUrl"], "https://%s/" % SHARED["site"]["host"])
AT = datetime(2026, 12, 29, 22, 30, tzinfo=UTC)
ROOT = Voice("Кухни Ромашка", "https://kuhni-test.ru", "https://kuhni-test.ru/")


def item(n=0, html="<p>Текст.</p>", **kw):
    return Item(**{"url": "https://kuhni-test.ru/blog/s-%d/" % n, "title": "Статья %d" % n,
                   "description": "Кратко < 160", "html": html,
                   "at": AT - timedelta(days=n), "image": "https://echo-ai.tech/dzen/1.png", **kw})


def flat(html):
    return re.sub(r"\s*(</?(?:p|h\d|ul|ol|li|blockquote|figure)\b[^>]*>)\s*", r"\1", html)


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda c: c["md"][:30])
def test_same_text_as_the_blog_feed(case):
    assert flat(body(render_markdown(case["md"]), BLOG)) == flat(case["dzen"])


def test_link_from_the_root_of_the_site_becomes_full():
    assert body('<p><a href="/kontakty/">сайт</a> <img src="/a.png" alt="к"></p>', ROOT) == (
        '<p><a href="https://kuhni-test.ru/kontakty/">сайт</a></p>\n'
        '<figure><img src="https://kuhni-test.ru/a.png"><figcaption>к</figcaption></figure>\n')


@pytest.mark.parametrize(("articles", "link", "stays"), [
    ("https://kuhni-test.ru/", "https://kuhni-test.ru/zamer/", False),  # статьи в корне: статью от услуги не отличить
    ("https://www.kuhni-test.ru/sovety/", "https://kuhni-test.ru/sovety/razmery/", True),
    ("https://kuhni-test.ru/sovety/", "https://kuhni-test.ru/sovety-dizaynera/", False),
    ("https://kuhni-test.ru/sovety/", "https://kuhni-test.ru/", False),
    ("https://kuhni-test.ru/sovety/", "https://example.com/kuhni-test.ru/", True)])
def test_call_next_to_a_link_to_the_site(articles, link, stays):
    me = Voice("Ромашка", "https://www.kuhni-test.ru", articles)
    assert bool(body('<p>Начните с <a href="%s">этого</a>.</p>' % link, me)) == stays


def test_feed_reads_as_a_feed_and_says_the_day_by_moscow():
    xml = feed([item(html="<p>a ]]&gt; b \x07c</p>", title="Аудит & \"проверка\"", call="<p>Больше советов</p>")], ROOT)
    found = dzen_feed.read(xml.decode(), "kuhni-test.ru", AT + timedelta(days=1))
    assert found == {"state": "ok", "items": 1, "recent": 1, "bad": 0}
    entry = ElementTree.fromstring(xml).find("./channel/item")
    assert entry.findtext("title") == 'Аудит & "проверка"'
    assert entry.findtext("pubDate") == "Wed, 30 Dec 2026 00:00:00 +0300"
    text = entry.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
    assert "a ]]&gt; b c" in text and text.endswith(
        '<p>Больше советов</p><p>Источник: <a href="https://kuhni-test.ru/blog/s-0/?utm_source=dzen&amp;utm_medium=social'
        '&amp;utm_campaign=echo">блог Кухни Ромашка</a></p>')


def test_newest_first_up_to_the_limits(monkeypatch):
    items = [item(n) for n in range(dzen_text.ITEMS + 5)]
    links = [i.findtext("link") for i in ElementTree.fromstring(feed(reversed(items), ROOT)).findall("./channel/item")]
    assert links == [i.url for i in items[:dzen_text.ITEMS]]
    monkeypatch.setattr(dzen_text, "MAX_BYTES", 5000)
    small = feed(items, ROOT)
    assert 3000 < len(small) <= 5000 and small.count(b"<item>") == small.count(b"</item>")
    assert b"/s-0/" in small and small == feed(items, ROOT)


@pytest.mark.parametrize("items", [[], [item(html="<p>Позвоните нам.</p>")]])
def test_nothing_to_show(items):
    assert feed(items, ROOT) == b""


def test_a_short_name_is_not_searched_in_the_text():
    assert body("<p>Начните с ИП.</p>", Voice("ИП АБ", "https://kuhni-test.ru", "https://kuhni-test.ru/blog/"))


@pytest.mark.parametrize(("ours", "name"), [("_CALL", "CALL"), ("_TO_US", "TO_US"), ("_SELL", "SELL")])
def test_the_words_of_a_pitch_are_the_same_as_in_the_blog_feed(ours, name):
    """Слово добавили в dzen.mjs, а здесь забыли: общие примеры этого не увидят."""
    blog = (REPO_DIR / "site/lib/dzen.mjs").read_text(encoding="utf-8")
    theirs = re.search(r"^const %s = /(.+)/i;$" % name, blog, re.M)
    mine = getattr(dzen_text, ours).pattern
    assert theirs and theirs.group(1).replace(r"\d", "[0-9]") == mine.replace(r"\d", "[0-9]")
