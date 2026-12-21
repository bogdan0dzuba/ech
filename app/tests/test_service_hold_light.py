"""Остановка «легкой» ступени (Issue #627, PR 1): правки сайта, IndexNow, генерация, импорт статей, выгрузка блога.

Для каждого процесса: остановленный клиент (заявка new / просрочена / approved, статус suspended / closed) не
обрабатывается, соседний обрабатывается, снятие причины возвращает работу. Подмены, реальных сайтов и данных нет.
Остальное: test_service_hold.py (причины, публикатор), test_service_hold_collectors.py (полная ступень).
"""
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from test_publishing_blog import blog_client
from test_publishing_import import (
    BODY,
    MERGE,
    NOW,
    card,
    export_brief,
    run_import,
)
from test_service_hold import STATES, hold, release
from test_site_edit import (
    EditSite,
    Hold,
    approve,
    editor_for,
    enable,
    propose,
    ready,
    refused,
    reload,
    setup_client,
    site_of,
)
from test_strategy_generation_input import export as gen_export
from test_strategy_generation_input import ready as gen_ready
from test_strategy_generation_input import url as gen_url

from echo_api import blog as blog_mod
from echo_api import generation_input as gen
from echo_api import site_edit as se
from echo_api.database import session_factory
from echo_api.models import Article, BriefExport, Client, ClientBlog, PlatformAuditLog
from echo_api.publishing.importer import HOLD_REASON


@pytest.fixture
def fake():
    return EditSite()


@pytest.fixture(autouse=True)
def indexnow_on(monkeypatch):
    monkeypatch.setenv("ECHO_INDEXNOW", "1")


# ---------- правки сайта ----------


@pytest.mark.parametrize("state", STATES)
def test_site_edit_proposal_of_held_client_is_refused_before_the_site_is_read(db, fake, state):
    cid, pid, _ = setup_client(db, fake)
    enable(db, cid)
    hold(db, cid, state)
    assert refused(propose, db, fake, cid, pid) == "service_hold"
    assert fake.requests == []  # к сайту клиента не обращались


@pytest.mark.parametrize("state", STATES)
def test_site_edit_approval_after_hold_writes_nothing_and_keeps_the_proposal(db, fake, state):
    cid, pid, p, edit = ready(db, fake)
    reads = len(fake.requests)
    hold(db, cid, state)
    assert refused(approve, db, fake, cid, edit) == "service_hold"
    assert fake.writes == [] and len(fake.requests) == reads
    assert reload(db, edit).status == "proposed"  # предложение цело: после снятия остановки его можно согласовать
    release(db, cid)
    approve(db, fake, cid, edit)
    assert reload(db, edit).status == "verified" and len(fake.writes) == 1


@pytest.mark.parametrize("state", STATES)
def test_site_edit_held_between_approval_and_write_stops_before_the_write(db, fake, state):
    cid, pid, p, edit = ready(db, fake)
    approve(db, fake, cid, edit, runner=Hold())  # согласовано, поток еще не пошел
    reads = len(fake.requests)
    hold(db, cid, state)
    se._job_slots.acquire()
    se.run_apply(edit.id, editor_for(fake))
    e = reload(db, edit)
    assert e.status == "failed" and e.error == "service_hold" and fake.writes == [] and len(fake.requests) == reads


@pytest.mark.parametrize("state", STATES)
def test_site_edit_rollback_and_check_of_held_client_are_refused(db, fake, state):
    cid, pid, p, edit = ready(db, fake)
    approve(db, fake, cid, edit)  # правка выполнена и проверена
    assert reload(db, edit).status == "verified"
    hold(db, cid, state)
    n = len(fake.requests)
    for start in (se.start_rollback, se.start_check):
        assert refused(start, db, client_id=cid, site=site_of(db, cid), user_id=None, edit_id=edit.id,
                       editor=editor_for(fake), runner=se.InlineRunner()) == "service_hold"
    assert len(fake.requests) == n and reload(db, edit).status == "verified"


def test_site_edit_neighbor_is_not_affected(db, fake):
    cid, pid, p, edit = ready(db, fake)
    other, opid, _ = setup_client(db, fake, slug="sosed")
    enable(db, other)
    hold(db, cid, "approved")
    mine = propose(db, fake, other, opid)
    approve(db, fake, other, mine)
    assert reload(db, mine).status == "verified"
    assert refused(approve, db, fake, cid, edit) == "service_hold"


# ---------- IndexNow ----------

@pytest.mark.parametrize("state", STATES)
def test_indexnow_skips_held_client(db, state):
    from test_indexnow_service import published, run

    cid, _ = published(db)
    hold(db, cid, state)
    counts, site, sender = run()
    assert counts["service_hold"] == 1 and sender.sent == [] and site.calls == []
    release(db, cid)
    counts, site, sender = run()
    assert len(sender.sent) == 1 and counts["service_hold"] == 0


def test_indexnow_other_blog_is_still_notified(db):
    from test_indexnow_service import KEY, Resp, Sender, Site_, published, run

    cid, _ = published(db)
    other = blog_client(db, slug="sosed", site="https://sosed.ru", host="blog.sosed.ru")
    other_blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == other))
    other_blog.indexnow_key = KEY
    db.commit()
    from test_publisher import FakeClock, new_article, publisher
    from test_publishing_blog import confirm, live

    new_article(db, other, slug="kak-vybrat")
    publisher(live(), FakeClock(datetime.now(UTC))).run_once()
    confirm(db)
    hold(db, cid, "closed")
    site = Site_(pages={"https://blog.sosed.ru/kak-vybrat/": Resp()})
    site.pages["https://blog.sosed.ru/%s.txt" % KEY] = Resp(200, KEY)
    counts, site, sender = run(site=site, sender=Sender())
    assert counts["service_hold"] == 1 and len(sender.sent) == 1 and sender.sent[0]["host"] == "blog.sosed.ru"


# ---------- генерация: сводка заданий ----------

EXPECTED_GENERATION_CODE = {"request": "deletion_pending", "overdue": "deletion_pending",
                            "approved": "deletion_pending", "suspended": "service_hold", "closed": "service_hold",
                            "site_off": "service_hold"}


@pytest.mark.parametrize("state", STATES)
def test_generation_input_of_held_client_is_refused_and_leaves_no_journal(web, db, gw, monkeypatch, state):
    boss, cid = gen_ready(web, db, gw, monkeypatch)
    view = boss.get(gen_url(cid)).json()
    assert view["blocked"] is None
    hold(db, uuid.UUID(str(cid)), state)
    code = EXPECTED_GENERATION_CODE[state]  # заявка на удаление закрывает бриф своим кодом (решение 79), статус этим
    assert boss.get(gen_url(cid)).json()["blocked"]["code"] == code
    r = gen_export(boss, cid, view)
    assert r.status_code == 409 and r.json()["error"] == code, r.json()
    assert not db.scalar(select(BriefExport.id)) and not db.scalar(select(PlatformAuditLog.id).where(
        PlatformAuditLog.action.in_(("brief.export", "strategy.generation_export"))))


@pytest.mark.parametrize("state", ["suspended", "closed"])
def test_generation_prepare_raises_service_hold_for_status_holds_and_release_restores(web, db, gw, monkeypatch, state):
    boss, cid = gen_ready(web, db, gw, monkeypatch)
    client = db.get(Client, uuid.UUID(str(cid)))
    hold(db, client.id, state)
    with pytest.raises(gen.GenerationError) as e:
        gen.prepare(db, client)
    assert e.value.code == "service_hold" and e.value.extra["hold"] == state and "остановлено" in e.value.message
    release(db, client.id)
    assert gen.prepare(db, db.get(Client, client.id, populate_existing=True))["rows"]
    assert gen_export(boss, cid).status_code == 200


# ---------- импорт статей ----------

def write_for(root, slug="kuhni", name="01-kak-vybrat.md", **over):
    d = root / "content" / slug / "2026-12"
    d.mkdir(parents=True, exist_ok=True)
    path = d / name
    path.write_text(card(**over) + BODY, encoding="utf-8")
    return path


@pytest.mark.parametrize("state", STATES)
def test_import_of_held_client_is_skipped_with_code_and_neighbor_is_imported(db, tmp_path, state):
    from test_publisher import make_client

    held = make_client(db, slug="kuhni")
    other = make_client(db, slug="sosed", site="https://sosed.ru")
    export_brief(db, held)
    export_brief(db, other, slug="sosed")
    write_for(tmp_path, "kuhni")
    write_for(tmp_path, "sosed")
    hold(db, held, state, NOW)
    reports = run_import(tmp_path)
    assert [(r.status, r.reason) for r in reports] == [("skipped", HOLD_REASON)]
    assert db.scalar(select(Article.id).where(Article.client_id == held)) is None
    other_reports = run_import_for(tmp_path, "sosed")
    assert [r.status for r in other_reports] == ["created"]
    assert db.scalar(select(Article.id).where(Article.client_id == other))
    release(db, held)
    assert [r.status for r in run_import(tmp_path)] == ["created"]


def run_import_for(root, slug):
    from echo_api.publishing.importer import import_tree

    return import_tree(session_factory(), slug, root / "content" / slug, merge_sha=MERGE, now=NOW)


def test_import_report_of_held_client_has_no_article_text(db, tmp_path):
    from test_publisher import make_client

    cid = make_client(db, slug="kuhni")
    export_brief(db, cid)
    path = write_for(tmp_path, "kuhni", body="x")
    path.write_text(card(title="Секретный заголовок статьи про цены") + "Закрытый текст про цены\n", encoding="utf-8")
    hold(db, cid, "request", NOW)
    (report,) = run_import(tmp_path)
    shown = " ".join([report.status, report.path, report.reason, report.slug])
    assert "Секретный" not in shown and "Закрытый" not in shown and report.status == "skipped"


def test_import_hold_from_the_cli_does_not_fail_the_release(db, tmp_path, capsys):
    from test_publisher import make_client

    from echo_api.publishing import __main__ as cli

    cid = make_client(db, slug="kuhni")
    export_brief(db, cid)
    write_for(tmp_path, "kuhni")
    hold(db, cid, "approved", NOW)
    code = cli.main(["import-release", str(tmp_path / "content"), "--merge-sha", MERGE])
    out = capsys.readouterr().out
    assert code == 0 and "skipped" in out and HOLD_REASON in out


# ---------- выгрузка блога: уже вышедший блог не снимается ----------

@pytest.mark.parametrize("state", STATES)
def test_blog_export_keeps_published_blog_for_held_client(db, state):
    from test_indexnow_service import published

    cid, _ = published(db)
    before = blog_mod.export_all(db)
    hold(db, cid, state)
    after = blog_mod.export_all(db)
    assert after == before and after["items"][0]["state"] == "ready" and after["items"][0]["approved"]


# ---- ручная публикация (решение 94) читает service_hold, как и ручную паузу (приемка PR 673) ----

from test_manual_publication import ART_URL as MANUAL_URL  # noqa: E402
from test_manual_publication import T0 as MANUAL_T0  # noqa: E402
from test_manual_publication import take as manual_take  # noqa: E402
from test_publisher import make_client as pub_make_client  # noqa: E402
from test_publisher import new_article as pub_new_article  # noqa: E402
from test_publisher import pub as pub_row  # noqa: E402

from echo_api.models import Client as _Client  # noqa: E402
from echo_api.models import DeletionRequest as _DeletionRequest  # noqa: E402
from echo_api.publishing import content as manual_content  # noqa: E402


@pytest.mark.parametrize("status", ["suspended", "closed"])
def test_manual_publication_closed_by_status(db, status):
    cid = pub_make_client(db)
    aid = pub_new_article(db, cid)
    manual_take(db, cid, aid)
    rid = pub_row(db, aid).id
    aid2 = pub_new_article(db, cid, slug="vtoraya")
    db.get(_Client, cid).status = status
    db.commit()
    for call in (
        lambda: manual_content.show_manual_text(db, cid, rid, user_id=None, role="client", now=MANUAL_T0, secret=None),
        lambda: manual_content.mark_manual_published(db, cid, rid, url=MANUAL_URL, user_id=None, role="client",
                                                     now=MANUAL_T0),
        lambda: manual_content.take_manual(db, cid, pub_row(db, aid2).id, user_id=None, role="client", now=MANUAL_T0),
    ):
        with pytest.raises(manual_content.ManualError) as e:
            call()
        assert e.value.code == "service_hold"
        db.rollback()
    assert pub_row(db, aid).status == "pending" and pub_row(db, aid2).mode == "auto"
    db.get(_Client, cid).status = "active"
    db.commit()
    assert manual_content.mark_manual_published(db, cid, rid, url=MANUAL_URL, user_id=None, role="client",
                                                now=MANUAL_T0)


def test_manual_publication_closed_by_deletion_request(db):
    cid = pub_make_client(db)
    aid = pub_new_article(db, cid)
    manual_take(db, cid, aid)
    rid = pub_row(db, aid).id
    db.add(_DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
    db.commit()
    with pytest.raises(manual_content.ManualError) as e:
        manual_content.mark_manual_published(db, cid, rid, url=MANUAL_URL, user_id=None, role="client", now=MANUAL_T0)
    assert e.value.code == "service_hold"
