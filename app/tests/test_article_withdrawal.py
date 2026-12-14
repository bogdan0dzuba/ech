"""Снятие статьи: признак withdrawn_at, согласование только после нового импорта (Issue #374, A-PUB-01, решение 87).

Сценарий из карточки отчета: снятие -> попытка согласования (отказ) -> новый импорт -> согласование -> публикация.
Тесты на настоящем PostgreSQL; поддельная площадка и помощники из test_publisher.
"""
from datetime import timedelta

from sqlalchemy import func, select, update
from test_publisher import (
    T0,
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    approve,
    imp,
    make_client,
    new_article,
    pub,
    publisher,
    sha,
    variant,
)

from echo_api.models import Article, ArticleVariant, AuditLog, Publication
from echo_api.publishing import content as c

LATER = T0 + timedelta(days=1)


def art(db, aid):
    return db.get(Article, aid, populate_existing=True)


def withdraw(db, cid, slug="kak-vybrat", now=T0):
    r = c.withdraw_article(db, cid, slug, now=now)
    db.commit()
    return r


def run_publisher(db):
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock(LATER), Alerts()).run_once()
    return plat


def count(db, action):
    return db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == action))


def test_card_scenario_withdraw_refuse_reimport_approve_publish(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    old = art(db, aid).content_sha256
    r = withdraw(db, cid)
    a = art(db, aid)
    assert (r.status, r.reason) == ("withdrawn", "draft")
    assert a.status == "in_review" and a.approved_sha256 is None and a.withdrawn_at == T0
    assert run_publisher(db).calls == 0 and pub(db, aid).status == "pending"
    # хеш прежний, статья в in_review: раньше согласование проходило и публикатор брал статью
    assert not c.approve_article(db, cid, aid, old, user_id=None, role="client", now=LATER)
    db.rollback()
    a = art(db, aid)
    assert a.status == "in_review" and a.approved_sha256 is None
    assert run_publisher(db).calls == 0
    # новый подтвержденный импорт тех же байтов возвращает право, но не согласование
    assert imp(db, cid).status == "readmitted"
    a = art(db, aid)
    assert a.withdrawn_at is None and a.status == "in_review" and a.approved_sha256 is None
    assert run_publisher(db).calls == 0
    approve(db, cid, aid, now=LATER)
    plat = run_publisher(db)
    assert plat.calls == 1 and pub(db, aid).status == "published"
    assert count(db, "article_withdrawn") == 1 and count(db, "article_readmitted") == 1


def test_reimport_with_other_bytes_also_readmits(db):
    cid = make_client(db)
    aid = new_article(db, cid, body="v1")
    withdraw(db, cid)
    assert imp(db, cid, body="v2").status == "updated"
    a = art(db, aid)
    assert a.withdrawn_at is None and a.status == "in_review" and a.approved_sha256 is None
    assert c.approve_article(db, cid, aid, a.content_sha256, user_id=None, role="client", now=LATER)
    assert count(db, "article_readmitted") == 1


def test_never_approved_article_is_withdrawn_too(db):
    cid = make_client(db)
    r = imp(db, cid)
    h = art(db, r.article_id).content_sha256
    assert withdraw(db, cid).status == "withdrawn"
    assert not c.approve_article(db, cid, r.article_id, h, user_id=None, role="client", now=LATER)
    db.rollback()
    assert art(db, r.article_id).status == "in_review"


def test_repeated_withdraw_changes_nothing(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    withdraw(db, cid, now=T0)
    assert withdraw(db, cid, now=LATER).status == "skipped"
    assert art(db, aid).withdrawn_at == T0 and count(db, "article_withdrawn") == 1


def test_readmission_without_withdrawal_is_plain_unchanged(db):
    cid = make_client(db)
    new_article(db, cid)
    assert imp(db, cid).status == "unchanged"
    assert count(db, "article_readmitted") == 0


def test_publisher_claim_ignores_withdrawn_even_if_approval_is_forced_in_db(db):
    """Страховка захвата: согласие мимо кода (восстановление копии, ручная правка) снятую статью не выпускает."""
    cid = make_client(db)
    aid = new_article(db, cid)
    withdraw(db, cid)
    db.execute(update(Article).where(Article.id == aid)
               .values(status="approved", approved_sha256=Article.content_sha256))
    db.commit()
    assert run_publisher(db).calls == 0 and pub(db, aid).status == "pending"


def test_variant_cannot_be_approved_while_article_withdrawn(db):
    cid = make_client(db)
    aid = new_article(db, cid, variants=(variant("tg"),))
    v = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    withdraw(db, cid)
    v = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid)
                  .execution_options(populate_existing=True))
    assert v.approved_sha256 is None
    assert not c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=None, role="client", now=LATER)
    db.rollback()
    imp(db, cid, variants=(variant("tg"),))
    assert c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=None, role="client", now=LATER)


def test_started_publication_is_refused_and_not_flagged(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(update(Publication).where(Publication.article_id == aid).values(status="published"))
    db.commit()
    r = withdraw(db, cid)
    assert (r.status, r.reason) == ("refused", "draft_article_published")
    a = art(db, aid)
    assert a.withdrawn_at is None and a.status == "approved"


def test_withdrawal_of_other_client_article_does_not_touch_this_one(db):
    a_id, b_id = make_client(db, "kuhni", "https://kuhni.ru"), make_client(db, "shkafy", "https://shkafy.ru")
    aid = new_article(db, a_id)
    bid = new_article(db, b_id)
    withdraw(db, a_id)
    assert art(db, aid).withdrawn_at is not None and art(db, bid).withdrawn_at is None
    assert sha("kak-vybratv1") == art(db, bid).content_sha256 == art(db, aid).content_sha256
    assert art(db, bid).status == "approved"


def test_withdrawn_article_is_not_listed_as_awaiting_in_digest(db):
    from echo_api.notify import digest

    cid = make_client(db)
    imp(db, cid)
    assert digest.collect(db, cid, ("awaiting",), T0, LATER)[0].startswith("Ждут согласования: 1")
    withdraw(db, cid)
    assert digest.collect(db, cid, ("awaiting",), T0, LATER) == []


def test_readmission_with_variant_in_started_channel_is_refused_not_readmitted(db):
    """Те же байты статьи, но новый текст варианта в начатом канале: итог refused (код выхода 3), признак очищен."""
    cid = make_client(db)
    aid = new_article(db, cid, variants=(variant("tg"),))
    db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "tg")
               .values(status="published"))
    db.commit()
    withdraw(db, cid)
    r = imp(db, cid, variants=(variant("tg", body="Другой анонс {{article_url}}"),))
    assert (r.status, r.reason, r.refused_channels) == ("refused", "variant_started", ("tg",))
    assert art(db, aid).withdrawn_at is None
