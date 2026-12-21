"""Проверка страницы отличает текст статьи от показанной читателю разметки."""
from html import escape
from types import SimpleNamespace

import pytest

from echo_api.publishing import live_page

URL = "https://example.org/blog/test/"
TITLE = "Кухонный уголок"
PARAGRAPH = "Размеры кухонного уголка выбирают с учетом свободного места."
BODY = f"<p>{PARAGRAPH}</p><h2>Размеры</h2>"
FRAGMENT = live_page.fragment_of(BODY)


def check(body):
    response = SimpleNamespace(status=200, url=URL, text=f"<h1>{TITLE}</h1><div>{body}</div>")
    fetcher = SimpleNamespace(get=lambda url, limit: response)
    return live_page.check(URL, TITLE, FRAGMENT, fetcher_factory=lambda hosts: fetcher)


def test_real_markup_is_accepted():
    assert check(BODY) == live_page.OK


@pytest.mark.parametrize("body", [
    escape(BODY),
    escape(f"<p>{PARAGRAPH}</p>"),
    escape(f"<h2>Размеры</h2><p>{PARAGRAPH}</p>"),
    escape(f"<p>\n{PARAGRAPH}\n</p>"),
])
def test_escaped_article_markup_is_rejected(body):
    assert check(body) == live_page.MISMATCH


@pytest.mark.parametrize("example", [
    f"<pre><code>{escape(BODY)}</code></pre>",
    f"<p>Пример записи: <code>{escape(BODY)}</code></p>",
    f"<p>В документации встречается запись {escape(BODY)}.</p>",
    f"<p>Пример открывающего тега: {escape('<p>')}</p>",
])
def test_legitimate_code_and_prose_do_not_block_article(example):
    assert check(BODY + example) == live_page.OK


def test_page_without_title_is_only_an_address_probe():
    response = SimpleNamespace(status=200, url=URL, text=escape(BODY))
    fetcher = SimpleNamespace(get=lambda url, limit: response)
    assert live_page.check(URL, fetcher_factory=lambda hosts: fetcher) == live_page.OK


def test_long_escaped_paragraph_is_rejected():
    body = "<p>" + "Дополнительный текст. " * 2000 + PARAGRAPH + "</p>"
    assert check(escape(body)) == live_page.MISMATCH


def test_many_unclosed_tags_do_not_hide_a_closed_block():
    body = "<p>" * 20000 + f"<p>{PARAGRAPH}</p>"
    assert check(escape(body)) == live_page.MISMATCH


def test_long_prose_prefix_is_not_a_block_start():
    example = "<p>" + "Описание примера " * 100 + escape(BODY) + "</p>"
    assert check(BODY + example) == live_page.OK
