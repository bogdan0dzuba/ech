"""Запас на 1000 клиентов (Issue #634): работа не растет вместе с числом всех клиентов и длиной журналов.

Замеры на большой базе снимает scripts/load/scale.py, здесь то, что можно удержать тестом: индексы под внешними ключами
и число запросов."""
import random
import re
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from helpers import sign_in
from notify_support import (
    NOW,
    client_of,
    make_article,
    make_chat,
    make_client,
    make_published,
    messages,
)
from sqlalchemy import event, text
from test_notify_sender import runner
from test_service_default import add_article

from echo_api import client_progress, client_stall
from echo_api.database import session_factory
from echo_api.models import PlatformAuditLog
from echo_api.publishing import attention, service_publication

# Внешние ключи без индекса, намеренно. Ссылки на app_user проверка не смотрит вовсе: людей удаляют единицами в год,
# это один проход по таблицам (76 мс на 1000 клиентов), а индексов потребовалось бы больше восьмидесяти.
SMALL = {  # не больше нескольких строк на клиента или всего
    "access_grant.plan_id", "ai_brand_alias.client_id", "ai_panel_question.client_id", "deletion_request.client_id",
    "google_site.client_id", "notify_link_code.used_chat", "page_edit_setting.client_id",
    "service_activation.package_id", "service_activation.site_id", "service_package.plan_id",
    "service_package_event.package_id", "site_edit_setting.client_id", "site_setup.client_id",
    "staff_audit_send.report_id", "strategy_topic_set.client_id", "support_session.client_id",
}
ONCE = {  # растут, но родителя (клиента) удаляют редко, и ищут их один раз на удаление, а не на каждую строку
    "page_edit.client_id", "page_improve.client_id", "page_merge_batch.client_id", "page_merge_batch.site_id",
    "page_merge_item.client_id", "site_baseline_item.client_id", "site_edit.client_id", "site_setup_op.client_id",
}


def test_every_foreign_key_has_an_index_or_a_reason(db):
    """Без индекса база ищет ссылки полным проходом таблицы на каждую удаляемую строку родителя: так удаление одного
    клиента шло 1,9 секунды вместо 0,1. Новая таблица попала сюда: добавьте индекс (миграция и models.py) или строку
    в список выше с причиной."""
    missing = set(db.scalars(text("""
        SELECT c.conrelid::regclass || '.' || a.attname FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
        WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace AND c.confrelid <> 'app_user'::regclass
          AND NOT EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = c.conrelid AND i.indisvalid
                          AND i.indkey[0] = ANY (c.conkey)
                          AND (i.indpred IS NULL
                               OR pg_get_expr(i.indpred, i.indrelid) = '(' || a.attname || ' IS NOT NULL)'))""")))
    assert missing == SMALL | ONCE


def _by_hand(events):
    """Прежний расчет: весь журнал по порядку, `cleared` закрывает шаг."""
    out = {}
    for action, obj, detail, at in events:
        key = (obj, detail.get("step"))
        if not key[1]:
            continue
        if action == client_stall.SEEN:
            out[key] = {"code": detail["code"], "who": "team", "text": detail["text"], "since": at, "alerted": False}
        elif action == client_stall.CLEARED:
            out.pop(key, None)
        elif key in out and action == client_stall.NOTE:
            out[key].update(code=detail["code"], text=detail["text"])
        elif key in out:
            out[key].update(alerted=True, code=detail["code"])
    return out


@pytest.mark.parametrize("seed", range(5))
def test_open_stalls_same_as_reading_the_whole_journal(db, seed):
    rnd, at, events = random.Random(seed), datetime(2026, 12, 1, tzinfo=UTC), []
    for n in range(300):
        step = rnd.choice(["site", "yandex", "google", None])
        detail = {"code": "c%d" % n, "who": "team", "text": "t%d" % n} | ({"step": step} if step else {})
        events.append((rnd.choice(client_stall.STATE_ACTIONS), "k%d" % rnd.randrange(6), detail,
                       at + timedelta(minutes=n)))
    db.add_all([PlatformAuditLog(actor_role="system", action=a, object_id=o, detail=d, created_at=t)
                for a, o, d, t in events])
    db.commit()
    got = client_stall.open_stalls(db)
    assert got == _by_hand(events) and got
    assert client_stall.open_stalls(db, ["k1", "k2"]) == {k: v for k, v in got.items() if k[0] in ("k1", "k2")}


@contextmanager
def statements(engine):
    seen = []

    def note(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


def test_article_counts_do_not_ask_per_client(db):
    """Список «Клиенты»: сами статьи считаются одним запросом на всех. Отдельные запросы стоит только проверка режима
    (`releases`) там, где есть статья, которую режим вправе принять."""
    plain, ready = [], []
    for n in range(6):
        client, _ = make_client(db, "Клиент %d" % n, owner="u%d" % n)
        make_article(db, client) if n < 3 else add_article(db, client)
        (plain if n < 3 else ready).append(client.id)
    cost = {}
    for name, some in (("one", plain[:1]), ("plain", plain), ("mixed", plain + ready)):
        with statements(db.get_bind()) as seen:
            got = client_progress.article_counts(db, some)
        cost[name] = len(seen)
        assert all(dict(got[cid]["articles"]) == {"in_review": 1} for cid in some)
    assert cost["one"] == cost["plain"] == 3
    assert cost["mixed"] <= 3 + 3 * len(ready)


def test_acceptable_articles_stay_with_their_client(db):
    clients = [make_client(db, "Клиент %d" % n, owner="u%d" % n)[0] for n in range(3)]
    mine = {c.id: {add_article(db, c) for _ in range(n)} for n, c in enumerate(clients)}
    asked = [c.id for c in clients[:2]]
    assert service_publication.acceptable_by_client(db, asked) == {clients[1].id: mine[clients[1].id]}
    assert service_publication.acceptable_ids(db, clients[2].id) == mine[clients[2].id]
    assert service_publication.acceptable_ids(db, clients[0].id) == set()


def test_existing_slots_are_not_rebuilt(db, bot, tg):
    """Сводки: служба ходит раз в 5 минут, созданный слот не стоит ни одного запроса на чат, новый чат свой получает."""
    def add(n):
        client, _ = make_client(db, "Клиент %d" % n, owner="u%d" % n)
        make_published(db, client, "Статья", NOW - timedelta(hours=2))
        return make_chat(db, client, 1000 + n)

    for n in range(4):
        add(n)
    r, _ = runner(tg)
    r.create_slots()
    assert len(messages(db)) == 4
    with statements(session_factory().kw["bind"]) as seen:
        r.create_slots()
    assert len(seen) == 2 and len(messages(db)) == 4
    late = add(4)
    r.create_slots()
    assert len(messages(db, late)) == 1 and len(messages(db)) == 5


def _reads_bodies(seen):
    return [s for s in seen if re.search(r"article\.(html|body_md)\b", s)]


def test_article_lists_do_not_read_bodies(web, gw, db):
    """Списки статей показывают заголовки и состояния: тексты из базы не читаются ни сразу, ни по строке."""
    sign_in(web)
    client = client_of(db, "ivan")
    for title in ("Первая", "Вторая"):
        make_article(db, client, title, status="revision_requested")
    with statements(session_factory().kw["bind"]) as seen:
        rows = web.get("/api/articles")
    assert rows.status_code == 200 and len(rows.json()) == 2 and seen and not _reads_bodies(seen)
    db.expire_all()
    with statements(db.get_bind()) as seen:
        assert len(attention.articles(db)) == 2
    assert seen and not _reads_bodies(seen)
