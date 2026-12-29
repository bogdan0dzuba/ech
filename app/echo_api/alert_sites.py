"""Общий вид оповещения команде о клиенте (решения 1770 и __PR__, слова владельца 28.12.2026): сайт назван адресом,
а не кодом проекта, под его таблицей своя ссылка в карточку клиента.

В Telegram по-прежнему нет названий клиентов, имен, почт и полных адресов (см. echo_api.alerts). Адрес сайта берется
из `Site.url`: только домен, без пути. Сайта нет: остается метка проекта. Скрытые проекты (Issue #1671) заменяет
`alerts._masked` при отправке, ссылка с номером проекта открывается только суперадмину."""
import urllib.parse
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import alerts, tg_format
from echo_api.config import get_settings
from echo_api.domain_names import shown_host
from echo_api.models import Client, Site

OPEN = "Открыть %s в кабинете"
MAX_CARDS = 20  # клиентов в перечне сбоев; остальные числом


def site_name(url: str | None, slug: str) -> str:
    """Адрес сайта, как его пишут люди. Адреса нет: метка проекта."""
    try:
        host = (urllib.parse.urlsplit(url or "").hostname or "").removeprefix("www.")
    except ValueError:
        return slug
    return shown_host(host) if "." in host else slug


def site_names(db: Session, client_ids) -> dict[uuid.UUID, str]:
    """{клиент: адрес его сайта} для оповещения."""
    rows = db.execute(select(Client.id, Client.slug, Site.url).outerjoin(Site, Site.client_id == Client.id)
                      .where(Client.id.in_(list(client_ids))))
    return {cid: site_name(url, slug) for cid, slug, url in rows}


def client_link(client_id, page: str = "") -> str | None:
    """Карточка клиента в админке (page: раздел, например "/search"). Без https-адреса кабинета ссылки нет."""
    origin = get_settings().app_origin.rstrip("/")
    return "%s/admin/clients/%s%s" % (origin, client_id, page) if origin.startswith("https://") else None


def anchor(link: str, label: str) -> str:
    return '<a href="%s">%s</a>' % (tg_format.esc(link), tg_format.esc(label))


@dataclass(frozen=True)
class Card:
    """Один клиент в сообщении: его сайт и строки таблицы. `page`: раздел карточки, куда ведет ссылка."""
    page: ClassVar[str] = ""
    client_id: uuid.UUID
    site: str
    rows: list[tuple]

    @property
    def link(self) -> str | None:
        return client_link(self.client_id, self.page)


class SearchCard(Card):
    """Ссылка в раздел «Поиск» этого клиента."""
    page: ClassVar[str] = "/search"


def plain_row(row: tuple) -> str:
    return "- %s." % ". ".join(str(cell).rstrip(".") for cell in row)


def compose(head: str, columns: tuple, cards: Sequence[Card], *, intro: tuple = (), foot: str = "", opens: str = OPEN,
            line: Callable[[tuple], str] = plain_row, button: tuple | None = None) -> tg_format.Alert:
    """Заголовок, вступление, таблица на каждого клиента и под ней ссылка в его кабинет."""
    esc = tg_format.esc
    plain = [head, *intro]
    rich = ["<h3>%s</h3>" % esc(head), *("<p>%s</p>" % esc(text) for text in intro)]
    for card in cards:
        plain += ["", card.site, *map(line, card.rows)]
        rich += ["<h4>%s</h4>" % esc(card.site), tg_format.table(list(columns), card.rows)]
        if card.link is not None:
            plain.append("Открыть: " + card.link)
            rich.append("<p>%s</p>" % anchor(card.link, opens % card.site))
    if foot:
        plain += ["", foot]
        rich.append("<footer>%s</footer>" % esc(foot))
    return tg_format.Alert("\n".join(plain), "".join(rich), button)


def batches(items: list, build: Callable[[list], str], limit: int) -> list[list]:
    """Сколько клиентов войдет в одно сообщение по пределу длины: обрезанная строка считалась бы доставленной."""
    out: list[list] = []
    for item in items:
        if not out or len(build([*out[-1], item])) > limit:
            out.append([])
        out[-1].append(item)
    return out


def listing(head: str, columns: tuple, cards: list[Card], *, intro: tuple = (), line: Callable = plain_row
            ) -> list[tg_format.Alert]:
    """Перечень клиентов с одним и тем же сбоем: не больше `MAX_CARDS` клиентов (остальные числом), длинный перечень
    делится на несколько сообщений."""
    rest = len(cards) - MAX_CARDS
    foot = "И еще клиентов: %d." % rest if rest > 0 else ""

    def build(part: list[Card]) -> tg_format.Alert:
        return compose(head, columns, part, intro=intro, foot=foot, line=line)

    return [build(part) for part in batches(cards[:MAX_CARDS], build, alerts.MAX_TEXT)]
