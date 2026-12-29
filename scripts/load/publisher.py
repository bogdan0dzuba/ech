"""Проверка обработки очереди настоящим публикатором на локальной базе.

`--hang N`: вместо обычной очереди N клиентов, чьи сайты молчат по HANG секунд (виртуальные часы, стенд идет секунды):
сколько длится самый долгий запуск службы и за сколько запусков обойдены все. `--no-budget`: то же без срока запуска.
"""
import argparse
import json
import os
import sys
import time

from cabinet import ROOT, clear_libpq_environment, empty_database, guard_network, validate_url

HANG = 110  # секунд: столько вызов площадки ждет сайт, который не отвечает


def hanging(sessions, count, budget):
    from test_publisher import FakeChannel, FakeClock, Platform, make_client, new_article, publisher

    from echo_api.publishing import publisher as code

    clock, platform, now, asked = FakeClock(), Platform(), [0.0], []

    class Slow(FakeChannel):
        def publish(self, item):
            asked.append(item.key)
            now[0] += HANG
            return super().publish(item)

    class Slows:
        def get(self, db, client_id, channel):
            return Slow(platform)

    with sessions() as db:
        for i in range(count):
            new_article(db, make_client(db, f"hang-{i:03d}", f"https://hang-{i:03d}.example"))
    runs = []
    while len(asked) < count:
        before = now[0]
        publisher(Slows(), clock, monotonic=lambda: now[0], run_budget=code.RUN_BUDGET if budget else None).run_once()
        runs.append(now[0] - before)
        if runs[-1] == 0:
            raise SystemExit("запуск никого не обошел")
    print(json.dumps({"hanging_clients": count, "budget": budget, "runs": len(runs), "longest_run_s": max(runs),
                      "service_limit_s": 600, "asked_once_each": len(set(asked)) == len(asked) == count}), flush=True)


def run():
    clear_libpq_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, nargs="+", default=[10, 50])
    parser.add_argument("--hang", type=int, default=0)
    parser.add_argument("--no-budget", action="store_true")
    args = parser.parse_args()
    if any(n not in (10, 50) for n in args.clients):
        parser.error("Число клиентов 10 или 50")
    raw = os.environ.get("DATABASE_URL", "")
    validate_url(raw)
    guard_network()
    sys.path.insert(0, str(ROOT / "app"))
    sys.path.insert(0, str(ROOT / "app" / "tests"))
    from sqlalchemy import func, select, text
    from test_publisher import (
        FakeChannel,
        FakeClock,
        Platform,
        Source,
        make_client,
        new_article,
        publisher,
    )

    from echo_api.database import session_factory
    from echo_api.models import Publication
    from echo_api.publishing.restore_guard import IDENTITY_SQL

    with empty_database(raw) as db:
        # в базе из шаблона отметка чужая: публикатор счел бы ее восстановленной из копии и ждал сверки
        db.execute(text("INSERT INTO publisher_guard (id, db_identity, hold_reason, alert_pending, release_note, "
                        f"updated_at) SELECT 1, {IDENTITY_SQL}, '', false, '', now() "
                        "ON CONFLICT (id) DO UPDATE SET db_identity = excluded.db_identity"))
    sessions = session_factory()
    if args.hang:
        hanging(sessions, args.hang, not args.no_budget)
        return sessions.kw["bind"].dispose()
    for batch, count in enumerate(args.clients):
        clock, platform = FakeClock(), Platform()
        with sessions() as db:
            for i in range(count):
                slug = f"load-{batch}-{i:03d}"
                cid = make_client(db, slug, f"https://{slug}.example")
                new_article(db, cid)
        source = Source(site=FakeChannel(platform))
        started = time.perf_counter()
        report = publisher(source, clock).run_once()
        elapsed = time.perf_counter() - started
        with sessions() as db:
            completed = db.scalar(select(func.count()).select_from(Publication)
                                  .where(Publication.status == "published"))
        result = {"clients": count, "seconds": round(elapsed, 3), "transport_calls": platform.calls,
                  "published_total": completed, "report": dict(report.counts)}
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if platform.calls != count or completed != sum(args.clients[:batch + 1]):
            raise SystemExit(1)
    sessions.kw["bind"].dispose()


if __name__ == "__main__":
    run()
