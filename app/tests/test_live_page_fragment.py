"""Начало текста статьи для живой проверки страницы (Issue #1244): короткий первый абзац и блок после него."""
from types import SimpleNamespace

import pytest

from echo_api.publishing import live_page

URL = "https://example.org/blog/test/"
TITLE = "Кухонный уголок"
SHORT = "<p>Что нужно:</p>"
LONG = "Размеры кухонного уголка выбирают с учетом свободного места."
BLOCKS = {
    "список": "<ul><li>рулетка</li><li>план комнаты</li></ul>",
    "подзаголовок": "<h2>С чего начать</h2>",
    "таблица": "<table><tr><td>60 см</td></tr></table>",
    "картинка с подписью": '<figure><img src="a.png" alt=""><figcaption>План</figcaption></figure>',
    "ничего": "",
}


def check(body, page):
    response = SimpleNamespace(status=200, url=URL, text=f"<h1>{TITLE}</h1><div>{page}</div>")
    fetcher = SimpleNamespace(get=lambda url, limit: response)
    return live_page.check(URL, TITLE, live_page.fragment_of(body), fetcher_factory=lambda hosts: fetcher)


@pytest.mark.parametrize("block", BLOCKS.values(), ids=BLOCKS.keys())
def test_short_first_paragraph_before_block_is_confirmed(block):
    body = f"{SHORT}{block}<p>{LONG}</p>"
    assert live_page.fragment_of(body) == live_page.norm_text(LONG)
    assert check(body, body) == live_page.OK


def test_page_without_article_text_is_still_mismatch():
    body = f"{SHORT}{BLOCKS['список']}<p>{LONG}</p>"
    other = f"{SHORT}{BLOCKS['список']}<p>Другой текст, которого в согласованной статье нет.</p>"
    assert check(body, other) == live_page.MISMATCH
    assert check(body, SHORT) == live_page.MISMATCH


def test_only_short_paragraphs_are_joined():
    body = "<p>Короткий абзац первый.</p><p>Короткий абзац второй.</p>"
    assert live_page.fragment_of(body) == "короткий абзац первый. короткий абзац второй."
    assert check(body, body) == live_page.OK
    assert live_page.fragment_of("<p>Мало.</p>") == ""
