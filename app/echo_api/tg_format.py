"""Оформление сообщений бота (Bot API: rich messages 10.1, кнопки-ссылки, HTML parse_mode).

`Alert` это обычная строка (простой текст: журнал, запасной путь, тесты) с оформленным вариантом рядом. alerts.send_to
шлет оформленный через sendRichMessage, а при явном отказе Telegram (4xx) тот же смысл простым текстом. Значения в
разметке всегда экранируются `esc`: из них приходят названия шагов и слова сервера. Правило о том, что можно класть в
оповещения (без имен, почт и полных адресов), не меняется: см. echo_api.alerts.
"""
import html
from typing import Optional

from echo_api.config import get_settings


class Alert(str):
    rich: str = ""
    button: Optional[tuple] = None

    def __new__(cls, plain: str, rich: str, button: Optional[tuple] = None):
        self = super().__new__(cls, plain)
        self.rich, self.button = rich, button
        return self


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def row(cells: list, tag: str = "td") -> str:
    return "<tr>%s</tr>" % "".join("<%s>%s</%s>" % (tag, esc(c), tag) for c in cells)


def table(head: list, rows: list) -> str:
    return "<table bordered striped>%s%s</table>" % (row(head, "th"), "".join(row(r) for r in rows))


def card(plain: str, head: str, rows: list, button: Optional[tuple] = None) -> Alert:
    """Заголовок и таблица «что: значение»; plain это тот же смысл текстом, без разметки."""
    return Alert(plain, "<h3>%s</h3>%s" % (esc(head), table(["Что", "Значение"], rows)), button)


def keyboard(button: Optional[tuple]) -> Optional[dict]:
    """(подпись, путь в кабинете) -> inline-клавиатура. Без https-адреса кабинета кнопки нет: Telegram ее не примет."""
    if button is None:
        return None
    origin = get_settings().app_origin.rstrip("/")
    if not origin.startswith("https://"):
        return None
    return {"inline_keyboard": [[{"text": button[0], "url": origin + button[1]}]]}
