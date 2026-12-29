"""Тяжелые запросы на базе с 1000 клиентов: сколько занимает каждый (Issue #634). Только новая тестовая база.

Строки кладет сам PostgreSQL (INSERT ... SELECT generate_series), поэтому 1000 клиентов с годом работы готовы за минуту.
Наполнение синтетическое: ни адресов, ни текстов настоящих клиентов здесь нет. Замер ничего не фиксирует в базе."""
import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from cabinet import ROOT, clear_libpq_environment, empty_database, guard_network, validate_url

ARTICLES = 60  # год работы по 5 статей в месяц
# Номера вместо случайных id: строки таблиц связываются без поиска. t: вид строки, c: клиент, n: номер у клиента
FILL = """
CREATE FUNCTION pg_temp.k(t int, c int, n int DEFAULT 0) RETURNS uuid LANGUAGE sql IMMUTABLE AS
  $$ SELECT md5(t || ':' || c || ':' || n)::uuid $$;
CREATE TEMP TABLE cl AS SELECT c, pg_temp.k(1, c) AS id FROM generate_series(1, :clients) c;
CREATE TEMP TABLE ar AS SELECT c, id, n, pg_temp.k(2, c, n) AS art, pg_temp.k(3, c, n) AS var,
  pg_temp.k(4, c, n) AS pub, md5(c || '-' || n) || md5(n || '-' || c) AS sha FROM cl, generate_series(1, :articles) n;
INSERT INTO app_user (id, display_name, email, created_at) SELECT pg_temp.k(5, c), 'load', 'u' || c || '@load.example',
  now() FROM cl;
INSERT INTO app_user (id, display_name, email, platform_role, created_at)
  SELECT pg_temp.k(6, 0), 'staff', 'staff@load.example', 'super_admin', now();
INSERT INTO client (id, name, slug, created_at) SELECT id, 'load ' || c, 'load-' || c,
  now() - interval '1 year' FROM cl;
INSERT INTO membership (user_id, client_id, role) SELECT pg_temp.k(5, c), id, 'owner' FROM cl;
INSERT INTO site (id, client_id, url, engine, metrika_counter_id, created_at, updated_at)
  SELECT pg_temp.k(7, c), id, 'https://load-' || c || '.example', 'wordpress', c, now(), now() FROM cl;
INSERT INTO article (id, client_id, slug, title, html, html_sha256, content_sha256, approved_sha256, status, brief_sha,
  merge_sha, source, created_at, updated_at)
  SELECT art, id, 'statya-' || n, 'Статья ' || n,
    (SELECT string_agg(md5(ar.c || '.' || ar.n || '.' || j), ' ') FROM generate_series(1, 200) j), sha, sha,
    CASE WHEN mod(n, 12) > 0 THEN sha END, CASE WHEN mod(n, 12) > 0 THEN 'approved' ELSE 'in_review' END, '',
    repeat('a', 40),
    'import', now() - n * interval '5 days', now() - n * interval '5 days' FROM ar;
INSERT INTO article_variant (id, client_id, article_id, channel, body, body_sha256, content_sha256, approved_sha256,
  created_at, updated_at) SELECT var, id, art, 'tg', 'Анонс', sha, sha, sha, now(), now() FROM ar;
INSERT INTO publication (id, client_id, article_id, variant_id, channel, mode, idempotency_key, status, attempts,
  auto_retries_from_unknown, page_checks, reconcile_first, maybe_posted, reconcile_errors, url, published_at,
  last_reason,
  needs_human, alert_pending, created_at, updated_at)
  SELECT CASE ch WHEN 'site' THEN pub ELSE pg_temp.k(8, c, n) END, id, art, CASE ch WHEN 'tg' THEN var END, ch, 'auto',
    ch || c || '-' || n, CASE WHEN mod(n, 12) > 0 THEN 'published' ELSE 'pending' END, 1, 0, 0, false, false, 0,
    'https://load-' || c || '.example/' || n, CASE WHEN mod(n, 12) > 0 THEN now() - n * interval '5 days' END, '',
    false,
    false, now(), now() FROM ar, unnest(ARRAY['site', 'tg']) ch;
INSERT INTO article_media (article_id, name, role, client_id, mime, width, height, size, sha256, alt, data, created_at)
  SELECT art, 'cover.webp', 'cover', id, 'image/webp', 10, 10, 10, sha, '', 'x', now() FROM ar;
INSERT INTO audit_log (client_id, actor_user_id, actor_role, action, object_id, detail, created_at)
  SELECT id, pg_temp.k(5, c), 'client', 'article.approve', n::text, '{}', now() - n * interval '1 day'
  FROM cl, generate_series(1, 365) n;
INSERT INTO audit_log (client_id, actor_role, action, object_id, detail, created_at)
  SELECT client_id, 'system', 'article_imported', id::text,
    jsonb_build_object('sha', content_sha256, 'merge_sha', merge_sha, 'ymyl', 'нет'), created_at FROM article;
INSERT INTO platform_audit_log (actor_user_id, actor_role, action, object_id, detail, created_at)
  SELECT NULL, 'system', a, id::text, d, now() - n * interval '1 day' FROM cl, generate_series(1, 50) n,
  LATERAL (VALUES ('client.stall_seen', '{"step": "site", "who": "client", "code": "x"}'::jsonb),
                  ('client.stall_cleared', '{"step": "site"}'),
                  ('client.stall_alert', '{"step": "site", "code": "x"}')) v(a, d);
INSERT INTO platform_audit_log (actor_user_id, actor_role, action, object_id, detail, created_at)
  SELECT NULL, 'system', 'client.slug', id::text, jsonb_build_object('old', 'c-0000' || c, 'new', 'load-' || c,
  'source', 'auto'), now() FROM cl;
INSERT INTO notify_chat (id, client_id, tg_chat_id, chat_type, kinds, linked_at, consent_at, consent_by, linked_by)
  SELECT pg_temp.k(9, c), id, c, 'private', '{published,awaiting}', now(),
    now() - interval '1 year', pg_temp.k(5, c), pg_temp.k(5, c)
  FROM cl;
INSERT INTO notify_message (id, client_id, chat_id, slot_at, window_from, window_to, text, text_sha256, status,
  created_at)
  SELECT gen_random_uuid(), id, pg_temp.k(9, c), now() - n * interval '1 day', now(), now(), 'Сводка', '', 'sent', now()
  FROM cl, generate_series(1, 200) n;
INSERT INTO site_edit (id, client_id, site_id, publication_id, post_id, post_url, field, before_value, after_value,
  before_modified, before_sha, status, created_at, expires_at, updated_at)
  SELECT pg_temp.k(10, c, n), id, pg_temp.k(7, c), pub, n, '', 'title', '', '', '', '', 'verified', now(), now(), now()
  FROM ar WHERE n <= 30;
INSERT INTO site_edit_event (client_id, site_id, edit_id, at, actor_role, action, outcome, detail)
  SELECT id, pg_temp.k(7, c), pg_temp.k(10, c, n), now(), 'system', a, 'ok', '{}' FROM ar,
  unnest(ARRAY['propose', 'approve', 'apply']) a WHERE n <= 30;
INSERT INTO ai_panel (id, client_id, site_id, version, created_at) SELECT pg_temp.k(11, c), id, pg_temp.k(7, c), 1,
  now()
  FROM cl;
INSERT INTO ai_panel_question (panel_id, question_key, client_id, kind, text, position)
  SELECT pg_temp.k(11, c), 'q-' || q, id, 'general', 'Вопрос', q FROM cl, generate_series(1, 10) q;
INSERT INTO ai_probe_run (id, client_id, panel_id, system, kind, route, planned_for, mode, created_at)
  SELECT pg_temp.k(12, c, w), id, pg_temp.k(11, c), 'load', 'search', 'load', current_date - w * 7, 'fake', now()
  FROM cl, generate_series(1, 26) w;
INSERT INTO ai_probe_answer (run_id, question_key, client_id, panel_id, asked_at, status, citations, links, competitors,
  first_order) SELECT pg_temp.k(12, c, w), 'q-' || q, id, pg_temp.k(11, c), now(), 'no_answer', '[]', '[]', '[]', '[]'
  FROM cl, generate_series(1, 26) w, generate_series(1, 10) q;
INSERT INTO strategy_topic_set (id, client_id, site_id, site_url, source, generator, sha256, brief_sha, topics,
  imported_at)
  SELECT gen_random_uuid(), id, pg_temp.k(7, c), '', 'model', '', '', '', '[]', now() FROM cl, generate_series(1, 4);
INSERT INTO brief_export (id, client_id, client_ref, sha, schema_version, fields, recipient, path, exported_at)
  SELECT gen_random_uuid(), id, id::text, '', 1, '[]', 'ech-content', '', now() FROM cl, generate_series(1, 4);
INSERT INTO page_edit (id, client_id, site_id, kind, url, slug, repo, path, before_title, after_title, before_tokens,
  after_tokens, before_blob, after_blob, preview_sha, mark, status, created_at, expires_at)
  SELECT pg_temp.k(13, c, n), id, pg_temp.k(7, c), 'edit', n::text, '', '', n::text, '', '', '[]', '[]', '', '', '', '',
  'verified', now(), now() FROM ar WHERE n <= 30;
INSERT INTO page_improve (id, client_id, site_id, url, status, file_sha, before_title, with_description, asked_at,
  edit_id, site_edit_id, title) SELECT gen_random_uuid(), id, pg_temp.k(7, c), n::text, 'done', '', '', false, now(),
  pg_temp.k(13, c, n), pg_temp.k(10, c, n), '' FROM ar WHERE n <= 30;
INSERT INTO page_merge_batch (id, client_id, site_id, kind, repo, mark, status, created_at)
  SELECT pg_temp.k(14, c, n), id, pg_temp.k(7, c), 'merge', '', '', 'verified', now() FROM ar WHERE n <= 6;
INSERT INTO page_merge_item (id, client_id, site_id, url, slug, repo, path, blob, title, info, preview_sha, status,
  created_at, expires_at, batch_id) SELECT gen_random_uuid(), id, pg_temp.k(7, c), n::text, '', '', n::text, '', '',
  '{}',
  '', 'verified', now(), now(), pg_temp.k(14, c, 1 + mod(n, 6)) FROM ar WHERE n <= 30;
INSERT INTO site_setup_op (id, client_id, site_id, host, action, status, before, after, actor_role, created_at,
  updated_at)
  SELECT gen_random_uuid(), id, pg_temp.k(7, c), '', 'webmaster_add', 'done', '{}', '{}', 'system', now(), now()
  FROM ar WHERE n <= 4;
INSERT INTO site_baseline (id, client_id, site_url, created_at) SELECT pg_temp.k(15, c), id, '', now() FROM cl;
INSERT INTO site_baseline_item (id, baseline_id, client_id, source, origin, status, reason, subject, method,
  captured_at,
  recorded_at) SELECT gen_random_uuid(), pg_temp.k(15, c), id, 'speed', '', 'unavailable', 'load', '', 'api', now(),
  now()
  FROM ar WHERE n <= 10;
INSERT INTO support_session (id, admin_user_id, client_id, token_hash, reason, created_at, expires_at, ended_at)
  SELECT gen_random_uuid(), pg_temp.k(6, 0), id, sha256((c || '.' || n)::bytea), '', now(), now(), now() FROM ar
  WHERE n <= 12;
INSERT INTO site_metric_history (client_id, source, subject, day, grain, data, fetched_at)
  SELECT id, 'goals', c::text, current_date - d, 'day', '{"visits": 20}', now() FROM cl, generate_series(1, 365) d;
"""


def fill(raw, clients):
    from sqlalchemy import create_engine, text

    with empty_database(raw) as db:
        for statement in FILL.split(";\n"):
            if statement.strip():
                # двоеточие внутри текста SQL не параметр: подставляем сами только числа
                sql = statement.replace(":clients", str(int(clients))).replace(":articles", str(ARTICLES))
                db.connection().exec_driver_sql(sql)
    engine = create_engine(raw, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text("VACUUM ANALYZE"))
    engine.dispose()


def number(kind, client):
    """Тот же номер, что pg_temp.k в FILL."""
    return uuid.UUID(hashlib.md5(f"{kind}:{client}:0".encode()).hexdigest())  # noqa: S324 - номер, а не защита


def cases(clients):
    """(название, что выполнить, подготовка без замера): настоящие функции продукта."""
    from sqlalchemy import delete, select, text

    from echo_api import client_slug, client_stall, clients_routes
    from echo_api.admin_routes import Admin
    from echo_api.articles_routes import list_articles
    from echo_api.client_delete import _project_rows, _table
    from echo_api.deletion_rules import DELETE_ORDER
    from echo_api.models import AppUser, Client
    from echo_api.notify import digest
    from echo_api.notify.sender import Runner
    from echo_api.publishing.publisher import Publisher, RunReport

    middle = clients // 2
    cid = number(1, middle)

    def client_rows(db):  # порядок и условие исполнения заявки (client_delete.apply)
        db.execute(text("SELECT set_config('echo.client_delete', :c, true)"), {"c": str(cid)})
        for name in DELETE_ORDER:
            db.execute(delete(_table(name)).where(_project_rows(name, cid)))

    def admin_list(db):
        admin = Admin(user=db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin")), session=None)
        clients_routes.clients_list(100, 0, "", None, False, False, False, "all", "created", "desc", admin, db)

    def publisher(db):
        robot = Publisher(lambda: Joined(db), None, secret=b"load" * 8, run_gap=None)
        robot._clients_with_work(False, RunReport())  # noqa: SLF001 - выбор клиентов без отправки

    moment = datetime.now(digest.MSK).replace(hour=digest.SLOTS["daily1"][0], minute=30)
    slot = moment.replace(minute=0, second=0, microsecond=0)

    def slots_made(db):  # сводки этого часа уже созданы: так проходит большинство запусков, они идут раз в 5 минут
        db.execute(text("INSERT INTO notify_message (id, client_id, chat_id, slot_at, window_from, window_to, text, "
                        "text_sha256, status, created_at) SELECT gen_random_uuid(), client_id, id, :slot, :slot, "
                        ":slot, '', '', 'skipped', :slot FROM notify_chat"), {"slot": slot})

    return [
        ("удалить данные клиента", client_rows),
        ("удалить человека", lambda db: db.execute(delete(AppUser).where(AppUser.id == number(5, middle)))),
        ("публикатор: у кого есть работа", publisher),
        ("админка: список «Клиенты»", admin_list),
        ("застои всех клиентов", lambda db: client_stall.queue(db, datetime.now(UTC))),
        ("застои одного клиента", lambda db: client_stall.since_of(db, cid)),
        ("свободно ли имя папки", lambda db: client_slug._free(db, cid, "novoe-imya")),  # noqa: SLF001
        ("сводки: повторный проход",
         lambda db: Runner(lambda: Joined(db), clock=lambda: moment).create_slots(), slots_made),
        ("кабинет: список статей", lambda db: list_articles(SimpleNamespace(client=db.get(Client, cid)), db)),
    ]


class Joined:
    """Сессия замера вместо новой: begin публикатора становится точкой сохранения, и откат убирает все."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def begin(self):
        return self.db.begin_nested()

    def __getattr__(self, name):
        return getattr(self.db, name)


def measure(engine, action, repeat, prepare=None):
    """Лучшее время из repeat, миллисекунд, и число запросов к базе. Транзакция всегда откатывается."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    best, sent = None, 0
    for _ in range(repeat):
        count = [0]

        def seen(*_args, count=count):
            count[0] += 1

        with Session(engine, expire_on_commit=False) as db:
            if prepare:
                prepare(db)
            event.listen(engine, "before_cursor_execute", seen)
            try:
                started = time.perf_counter()
                action(db)
                elapsed = (time.perf_counter() - started) * 1000
            finally:
                event.remove(engine, "before_cursor_execute", seen)
            db.rollback()
        best, sent = elapsed if best is None else min(best, elapsed), count[0]
    return round(best, 1), sent


def run():
    clear_libpq_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=1000)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--filled", action="store_true", help="база уже наполнена этим скриптом")
    args = parser.parse_args()
    if not 2 <= args.clients <= 5000:
        parser.error("Клиентов от 2 до 5000")
    raw = os.environ.get("DATABASE_URL", "")
    validate_url(raw)
    guard_network()
    sys.path.insert(0, str(ROOT / "app"))
    from echo_api.database import get_engine

    if not args.filled:
        started = time.perf_counter()
        fill(raw, args.clients)
        print(json.dumps({"fill_seconds": round(time.perf_counter() - started, 1)}), flush=True)
    engine = get_engine()
    for title, action, *prepare in cases(args.clients):
        ms, sent = measure(engine, action, args.repeat, *prepare)
        print(json.dumps({"case": title, "ms": ms, "queries": sent}, ensure_ascii=False), flush=True)
    engine.dispose()


if __name__ == "__main__":
    run()
