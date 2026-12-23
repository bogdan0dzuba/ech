"""Проверка обработки очереди настоящим публикатором на локальной базе."""
import argparse
import json
import os
import sys
import time

from cabinet import ROOT, clear_libpq_environment, empty_database, guard_network, validate_url


def run():
    clear_libpq_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, nargs="+", default=[10, 50])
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
