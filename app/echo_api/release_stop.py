"""Почему готовые статьи сейчас не выходят на сайт сами: одна причина для списка, карточки и «Обзора» (docs/CABINET.md).

Только чтение, по тем же проверкам, что у публикатора. Коды по важности:
held: обслуживание остановлено (service_hold: сайт отключен, клиент остановлен, заявка на удаление);
place: место публикации не готово, ход за человеком (что сделать, говорит «Подключение блога»);
setup: подключение доделываем мы; paused: выпуск на паузе; index: запрет новых статей (page_watch_gate);
publisher: публикатор стоит;
merge: запрос статьи (PR) в репозитории принимает владелец сайта. None: ничего из этого не мешает."""
from datetime import datetime

from sqlalchemy.orm import Session

from echo_api import page_watch_gate, publish_connection, service_hold
from echo_api.models import Client, Publication


def reason(db: Session, client: Client, now: datetime) -> str | None:
    if service_hold.is_held(db, client.id, service_hold.LIGHT, now):
        return "held"
    connection = publish_connection.status(db, client.id)
    if connection["reason"] == "manual_section":
        return None  # статью ставит на сайт сам клиент: своего выхода у нее нет
    if connection["state"] == "team_pending" and connection["format_wait"] not in ("article", "confirm"):
        return "setup"
    if connection["state"] != "connected":
        return "place"
    if client.publishing_paused_at is not None:
        return "paused"
    if page_watch_gate.blocked(db, client.id, now):
        return "index"
    if connection["publisher"] != "on":
        return "publisher"
    return "merge" if connection["merge"] == "manual" else None


def concerns(pub: Publication | None) -> bool:
    """Строка сайта, которую публикатор еще не брал: у начатой своя подпись, ручную ставит человек."""
    return pub is not None and pub.status == "pending" and pub.mode == "auto"
