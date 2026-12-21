"""После срока оплаченного пакета (B14.3) новые статьи занимают только свободную часть остатка."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from notify_support import make_article
from sqlalchemy import func, select
from test_content_input import give_ymyl, item_of, run
from test_publishing_import import MERGE, NOW, art, cid, run_import, write, write_n, write_variant  # noqa: F401
from test_service_package import make_pkg, publish
from test_strategy_generation_input import export, files_of, ready, url
from test_work_access import pay

from echo_api import service_package as sp
from echo_api import work_access
from echo_api.database import session_factory
from echo_api.models import Article, Client, Publication
from echo_api.publishing import importer

START = date(2026, 11, 1)
END = date(2026, 11, 30)
DAY = NOW.date()


def contract(db, client_id, monkeypatch, *, start=START, end=END):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setattr(sp, "today", lambda: DAY)
    client = db.get(Client, client_id)
    pkg = make_pkg(db, client, start, apm=4, term=1)
    pay(db, client, start=start, end=end, received=start)
    for _ in range(3):
        article = publish(db, client, start)
        article.source = "api"  # прежние публикации не относятся к тестовому каталогу импорта
    db.commit()
    assert sp.remaining_of(db, pkg, at=DAY) == 1
    return client, pkg


def test_preview_manual_and_automatic_exports_share_the_same_free_slot(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    boss, project = ready(web, db, gw, monkeypatch)
    give_ymyl(db, project)
    original = boss.get(url(project)).json()
    assert len(original["topics"]) == 2

    client, pkg = contract(db, project, monkeypatch)
    view = boss.get(url(project)).json()
    assert view["topics"] == original["topics"][:1]
    assert [row["key"] for row in view["skipped"] if row["kind"] == "delivery_limit"] == [
        original["topics"][1]["key"]]
    manual = files_of(export(boss, project, view))["content/shop-ru/plan.tsv"].decode()
    automatic = item_of(run(db))["files"]["plan.tsv"]
    for plan in (manual, automatic):
        slugs = [row.split("\t")[0] for row in plan.splitlines() if row and not row.startswith("#")]
        assert slugs == [view["topics"][0]["slug"]]

    make_article(db, client, status="revision_requested")
    assert sp.remaining_of(db, pkg, at=DAY) == 1  # согласование и публикация остатка не запрещены
    assert work_access.allows(db, project, "publish")
    assert boss.get(url(project)).json()["blocked"]["code"] == "delivery_full"
    assert export(boss, project, view).status_code == 409
    assert "plan.tsv" not in item_of(run(db))["files"]
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    assert boss.get(url(project)).json()["topics"] == original["topics"]


def test_three_files_for_one_place_and_edits_do_not_consume_a_second_place(db, cid, tmp_path, monkeypatch):  # noqa: F811
    client, pkg = contract(db, cid, monkeypatch)
    first, *_ = write_n(tmp_path, 3)
    write_n(tmp_path, 1, month="2027-01", day="2027-01-15")
    probe = run_import(tmp_path, dry_run=True)
    assert [(r.status, r.reason) for r in probe] == [("created", "")] + [("capped", "delivery_limit")] * 3
    assert art(db, "art-2026-12-1") is None
    assert run_import(tmp_path) == probe
    assert db.scalar(select(func.count()).select_from(Publication).where(Publication.client_id == cid)) == 4
    first.write_text(first.read_text() + "\nПравка текста.\n")
    reports = run_import(tmp_path)
    assert [r.status for r in reports] == ["updated", "capped", "capped", "capped"]
    assert sp.after_term_slots(db, client.id, DAY) == 0
    assert sp.remaining_of(db, pkg, at=DAY) == 1
    assert work_access.allows(db, client.id, "approve")
    first.unlink()  # снятие освободит одно место и при пробе, и при настоящем импорте
    probe = run_import(tmp_path, dry_run=True)
    assert [r.status for r in probe] == ["created", "capped", "capped", "withdrawn"]
    assert run_import(tmp_path) == probe
    write_n(tmp_path, 3)
    reports = run_import(tmp_path)  # возврат снятой статьи тоже занял бы место
    assert reports[0].reason == "delivery_limit" and reports[1].status == "unchanged"
    assert art(db, "art-2026-12-1").withdrawn_at is not None


def test_rejected_article_only_takes_place_on_new_text(db, cid, tmp_path, monkeypatch):  # noqa: F811
    contract(db, cid, monkeypatch)
    first = write_n(tmp_path, 1)[0]
    assert run_import(tmp_path)[0].status == "created"
    art(db, "art-2026-12-1").status = "rejected"
    db.commit()
    write_n(tmp_path, 2)
    assert [r.status for r in run_import(tmp_path)] == ["unchanged", "created"]
    first.write_text(first.read_text() + "\nДругая версия.\n")
    assert run_import(tmp_path)[0].reason == "delivery_limit"
    assert art(db, "art-2026-12-1").status == "rejected"


@pytest.mark.parametrize("mode", ["in_term", "observe", "internal"])
def test_no_extra_limit_during_contract_or_observation_or_internal(db, cid, tmp_path, monkeypatch, mode):  # noqa: F811
    if mode == "in_term":
        client, _ = contract(db, cid, monkeypatch, start=date(2026, 12, 1), end=date(2026, 12, 31))
    else:
        client, _ = contract(db, cid, monkeypatch)
        if mode == "observe":
            monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
        else:
            client.internal = True
            db.commit()
    write_n(tmp_path, 3)
    assert [r.status for r in run_import(tmp_path)] == ["created"] * 3


def test_parallel_imports_share_one_last_place(db, cid, tmp_path, monkeypatch):  # noqa: F811
    contract(db, cid, monkeypatch)
    files = [write(tmp_path, name=f"0{n}-article-{n}.md", slug=f"article-{n}") for n in (1, 2)]
    barrier = Barrier(2)
    original = importer.lock_client

    def synchronized(session, client_id):
        barrier.wait(timeout=10)
        original(session, client_id)

    monkeypatch.setattr(importer, "lock_client", synchronized)

    def send(path):
        return importer.import_tree(session_factory(), "kuhni", path, merge_sha=MERGE, now=NOW)[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(send, files))
    assert sorted((r.status, r.reason) for r in reports) == [("capped", "delivery_limit"), ("created", "")]
    assert db.scalar(select(func.count()).select_from(Article).where(
        Article.client_id == cid, Article.source == "import")) == 1


def test_one_article_never_takes_two_slots_across_channels_or_stages(db, cid, tmp_path, monkeypatch):  # noqa: F811
    _, pkg = contract(db, cid, monkeypatch)
    pkg.opening_balance = 1  # к оставшейся статье добавили одну из предыдущего пакета
    db.commit()
    assert sp.after_term_slots(db, cid, DAY) == 2
    write_variant(write(tmp_path, channels="site, tg"))
    assert run_import(tmp_path)[0].status == "created"
    article = art(db)
    assert sp.after_term_slots(db, cid, DAY) == 1
    article.status, article.approved_sha256, article.approved_at = "approved", article.content_sha256, NOW
    pubs = {p.channel: p for p in db.scalars(select(Publication).where(Publication.article_id == article.id))}
    for stage in ("failed", "awaiting", "published"):
        pubs["site"].status = stage
        if stage == "published":
            pubs["site"].published_at = NOW
        db.commit()
        assert sp.after_term_slots(db, cid, DAY) == 1
    pubs["tg"].status, pubs["tg"].published_at = "published", NOW
    db.commit()
    assert sp.remaining_of(db, pkg, at=DAY) == sp.after_term_slots(db, cid, DAY) == 1
