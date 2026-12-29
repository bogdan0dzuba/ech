"""После восстановления базы до решения человека доходят строки клиента без площадки (Issue #1328) и ручные строки
(Issue #426, п. 3), и ни одна не публикуется дважды. Площадка поддельная (test_publisher), данные синтетические."""
from datetime import timedelta

import pytest
from sqlalchemy import select
from test_manual_publication import ART_URL
from test_publisher import (
    SECRET,
    T0,
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    approve,
    consent,
    imp,
    make_client,
    make_user,
    new_article,
    pub,
    publisher,
    variant,
)

from echo_api.models import Article, ArticleVariant, AuditLog, Publication
from echo_api.publishing import attention
from echo_api.publishing import content as c
from echo_api.publishing import restore_guard as rg
from echo_api.publishing.channels import BlogChannel
from echo_api.publishing.publisher import MAX_RECONCILE_ERRORS

DZEN = "https://dzen.ru/a/xyz"


class Case:
    """Клиент, часы и проходы публикатора; площадки у клиента сначала нет."""

    def __init__(self, db, slug="kuhni"):
        self.db, self.clock, self.alerts, self.plat = db, FakeClock(), Alerts(), Platform()
        self.cid, self.user, self.source = make_client(db, slug), make_user(db), Source()

    def run(self, times=1, **step):
        for _ in range(times):
            self.clock.advance(**(step or {"minutes": 31}))
            report = publisher(self.source, self.clock, self.alerts, page_ok=lambda url: True).run_once()
        return report.counts

    def connect(self):
        self.source = Source(site=FakeChannel(self.plat))

    def hold(self):
        rg.hold(self.db, self.clock(), window_from=self.clock() - timedelta(hours=2))
        self.db.commit()

    def release(self):
        for source in rg.IMPORT_SOURCES:
            rg.record_import(self.db, source, sha="a" * 40, commit_time=None, missing=0, rc=0,
                             started_at=self.clock(), finished_at=self.clock())
        assert rg.release(self.db, self.clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
        self.db.commit()

    def decide(self, row, outcome, url=""):
        done = attention.decide(self.db, self.cid, row.id, outcome, user_id=self.user, role="admin", now=self.clock(),
                                url=url, confirmed=True)
        self.db.commit()
        return done

    def retry(self, row):
        attention.retry(self.db, self.cid, row.id, user_id=self.user, role="admin", now=self.clock(), confirmed=True)
        self.db.commit()

    def take(self, aid):
        done = c.take_manual(self.db, self.cid, pub(self.db, aid).id, user_id=self.user, role="client",
                             now=self.clock())
        self.db.commit()
        return done

    def text(self, row):
        """Код отказа или None: кабинет выдал текст."""
        try:
            c.manual_material(self.db, self.cid, row.id, secret=SECRET)
        except c.ManualError as e:
            return e.code
        finally:
            self.db.rollback()

    def publish_by_hand(self, aid, url=ART_URL, channel="site"):
        assert c.mark_manual_published(self.db, self.cid, pub(self.db, aid, channel).id, url=url, user_id=self.user,
                                       role="client", now=self.clock(), secret=SECRET)
        self.db.commit()

    def listed(self):
        return [(p["channel"], p["reason"]) for p in attention.publications(self.db, self.cid)]


def with_channel(case, slug="kak-vybrat", channel="dzen"):
    aid = new_article(case.db, case.cid, slug=slug, variants=[variant(channel, "Анонс %s {{article_url}}" % slug)])
    approve_channel(case, aid, channel)
    return aid


def approve_channel(case, aid, channel="dzen"):
    var = case.db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid,
                                                      ArticleVariant.channel == channel))
    c.approve_variant(case.db, case.cid, aid, channel, var.content_sha256, user_id=case.user, role="client", now=T0)
    case.db.commit()


# ---------- клиент без площадки (Issue #1328) ----------

def test_row_of_client_without_platform_reaches_human_then_client_publishes_it_himself(db):
    w = Case(db)
    aid = new_article(db, w.cid)
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS - 1)
    w.release()
    row = pub(db, aid)
    assert row.status == "pending" and row.restore_check and w.listed() == []  # доступ еще могут вернуть
    with pytest.raises(c.ManualError):
        w.take(aid)
    db.rollback()

    w.run()
    row = pub(db, aid)
    assert (row.status, row.needs_human, row.restore_check) == ("unknown", True, False)
    assert w.listed() == [("site", "restore_window: no_adapter")]
    assert any("Причина: restore_window: no_adapter" in a for a in w.alerts)

    assert w.decide(row, "not_published") == "pending"
    assert w.take(aid) and w.text(pub(db, aid)) is None
    w.publish_by_hand(aid)
    w.connect()
    w.run(times=3)
    assert pub(db, aid).status == "published" and w.plat.calls == 0


def test_published_answer_closes_the_row(db):
    w = Case(db)
    aid = new_article(db, w.cid)
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS)
    assert w.decide(pub(db, aid), "published", ART_URL) == "published"
    w.release()
    w.connect()
    w.run(times=3)
    assert w.plat.calls == 0 and pub(db, aid).url == ART_URL


@pytest.mark.parametrize("path", ["straight", "take_and_release", "failed_and_retry"])
@pytest.mark.parametrize("was_out", [True, False])
def test_platform_connected_after_answer_is_checked_before_sending(db, path, was_out):
    """Человек ответил «не вышло» и мог ошибиться: площадку подключили позже, публикатор сначала ищет пост."""
    w = Case(db)
    aid = new_article(db, w.cid)
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS)
    w.release()
    if path == "failed_and_retry":
        w.decide(pub(db, aid), "failed")
        w.retry(pub(db, aid))
    else:
        w.decide(pub(db, aid), "not_published")
    if path != "straight":
        assert w.take(aid)
        assert c.release_manual(db, w.cid, pub(db, aid).id, user_id=w.user, role="client", now=w.clock())
        db.commit()
    if was_out:
        w.plat.add(pub(db, aid).idempotency_key)
    w.connect()
    w.run(times=3)
    assert w.source.channels["site"].reconciles == 1 and w.plat.calls == (0 if was_out else 1)
    assert w.plat.count() == 1 and pub(db, aid).status == "published"


@pytest.mark.parametrize("trouble", ["error", "too_early", "six_errors"])
def test_answer_is_still_checked_after_failed_reconcile(db, trouble):
    """Ответ «не вышло» был ошибкой, а первая сверка перед отправкой не состоялась: следующая попытка снова сверяет."""
    w = Case(db)
    aid = new_article(db, w.cid)
    if trouble == "too_early":
        assert w.take(aid)
        rg.hold(db, w.clock(), window_from=w.clock())
    else:
        w.hold()
        w.run(times=MAX_RECONCILE_ERRORS)
    w.release()
    w.decide(pub(db, aid), "not_published")
    if trouble == "too_early":
        assert c.release_manual(db, w.cid, pub(db, aid).id, user_id=w.user, role="client", now=w.clock())
        db.commit()
    w.plat.add(pub(db, aid).idempotency_key)
    w.connect()
    if trouble == "too_early":
        assert w.run(minutes=5)["reconcile_first_wait"] == 1
    else:
        w.plat.reconcile_error = True
        w.run(times=1 if trouble == "error" else MAX_RECONCILE_ERRORS)
        w.plat.reconcile_error = False
        if trouble == "six_errors":
            assert pub(db, aid).status == "failed"
            w.retry(pub(db, aid))
    w.run(times=2)
    assert w.plat.calls == 0 and w.plat.count() == 1 and pub(db, aid).last_reason == "reconciled_found"


def test_connected_platform_that_did_not_answer_is_checked_after_human_answer(db):
    w = Case(db)
    aid = new_article(db, w.cid)
    w.plat.add(pub(db, aid).idempotency_key)
    w.connect()
    w.plat.reconcile_error = True
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS)
    w.release()
    w.decide(pub(db, aid), "not_published")
    w.run()
    w.plat.reconcile_error = False
    w.run(times=2)
    assert w.plat.calls == 0 and pub(db, aid).status == "published"


def test_ordinary_unknown_row_keeps_its_protection(db):
    """Обрыв при отправке отсюда, не восстановление: после «не вышло» вручную не взять, публикатор сначала сверяет."""
    w = Case(db)
    aid = new_article(db, w.cid)
    w.connect()
    w.plat.script = ["timeout_after_accept"]
    w.run()
    assert pub(db, aid).status == "unknown"
    w.decide(pub(db, aid), "not_published")
    assert pub(db, aid).maybe_posted and pub(db, aid).reconcile_first
    with pytest.raises(c.ManualError):
        w.take(aid)
    db.rollback()
    w.run(times=2)
    assert w.plat.calls == 1 and pub(db, aid).status == "published"


def test_row_with_attempt_before_copy_can_be_taken_after_answer(db):
    """До копии площадка отказала, потом ее отключили: версия прошлой попытки не мешает взять статью вручную."""
    w = Case(db)
    aid = new_article(db, w.cid)
    w.connect()
    w.plat.script = ["notsent"]
    w.run()
    assert pub(db, aid).attempt_sha256
    w.source = Source()
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS)
    w.release()
    w.decide(pub(db, aid), "not_published")
    assert w.take(aid)


def test_lost_access_counts_only_once_in_half_an_hour_and_new_restore_starts_again(db):
    w = Case(db)
    aid = new_article(db, w.cid)
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS, minutes=5)
    assert pub(db, aid).reconcile_errors == 1
    w.run(times=MAX_RECONCILE_ERRORS - 2)
    w.hold()
    w.run()
    assert pub(db, aid).status == "pending" and pub(db, aid).reconcile_errors == 1


@pytest.mark.parametrize("on_site", [True, False])
def test_announcement_of_disconnected_channel_reaches_human(db, on_site):
    """Анонс Telegram ждал бы вечно, если канал отключили. Статьи на сайте нет: и анонса быть не могло."""
    w = Case(db)
    consent(db, w.cid, "kuhni.ru", "tg", now=T0 - timedelta(days=1))
    aid = with_channel(w, channel="tg")
    published = aid if on_site else new_article(db, w.cid, slug="another")
    assert w.take(aid) and (on_site or w.take(published))
    w.publish_by_hand(published)
    w.hold()
    assert pub(db, aid, "tg").restore_check
    w.run(times=MAX_RECONCILE_ERRORS)
    if on_site:
        assert ("tg", "restore_window: no_adapter") in w.listed()
    else:
        assert pub(db, aid, "tg").status == "pending" and pub(db, aid, "tg").restore_check


def test_access_returned_in_time_is_reconciled_without_human(db):
    w = Case(db)
    aid = new_article(db, w.cid)
    w.plat.add(pub(db, aid).idempotency_key)
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS - 1)
    w.connect()
    w.run()
    row = pub(db, aid)
    assert (row.status, row.last_reason) == ("published", "restore_found") and w.plat.calls == 0


def test_article_that_could_not_be_out_does_not_ask_until_its_turn(db):
    """Несогласованная, снятая и будущая статья не спрашивают; наступила дата, спрашивает."""
    w = Case(db)
    draft = imp(db, w.cid, slug="draft").article_id
    gone, later = new_article(db, w.cid, slug="gone"), new_article(db, w.cid, slug="later")
    db.get(Article, later).publish_after = T0 + timedelta(days=2)
    db.get(Article, gone).withdrawn_at = T0
    db.commit()
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS + 1)
    for aid in (draft, gone, later):
        row = pub(db, aid)
        assert row.status == "pending" and row.restore_check and not row.reconcile_errors
    approve(db, w.cid, draft)
    w.clock.advance(days=3)
    w.run(times=MAX_RECONCILE_ERRORS)
    assert pub(db, draft).status == pub(db, later).status == "unknown" and pub(db, gone).status == "pending"


def test_client_with_platform_and_client_without_one_do_not_mix(db):
    w = Case(db)
    other = make_client(db, "other")
    aid, theirs = new_article(db, w.cid), new_article(db, other)
    w.hold()
    w.source = Source(site=lambda cid: FakeChannel(w.plat) if cid == other else None)
    w.run()
    assert pub(db, aid).reconcile_errors == 1 and pub(db, aid).restore_check
    assert not pub(db, theirs).restore_check and pub(db, theirs).last_reason == "restore_not_found"


# ---------- ручная строка сайта (Issue #426, п. 3) ----------

@pytest.mark.parametrize("was_out", [True, False])
def test_taken_site_row_asks_human_once(db, was_out):
    w = Case(db)
    aid = new_article(db, w.cid)
    assert w.take(aid)
    w.hold()
    row = pub(db, aid)
    assert (row.status, row.mode, row.needs_human, row.last_reason) == ("unknown", "manual", True, rg.ASK_MANUAL)
    assert w.listed() == [("site", rg.ASK_MANUAL)] and row.attempt_started_at == w.clock() - timedelta(hours=2)
    w.run()
    assert any(rg.ASK_MANUAL in a for a in w.alerts)
    w.release()
    assert w.text(pub(db, aid)) == "not_pending"  # запрет снят, а второй раз текст не предлагаем

    if was_out:
        w.decide(pub(db, aid), "published", ART_URL)
        assert w.text(pub(db, aid)) == "not_pending"
    else:
        w.decide(pub(db, aid), "not_published")
        assert w.text(pub(db, aid)) is None
        w.run(times=2)
        assert pub(db, aid).status == "pending"  # ответ уже есть, второй раз не спрашиваем
        w.publish_by_hand(aid)
    assert pub(db, aid).status == "published"
    asked = db.scalars(select(AuditLog).where(AuditLog.action == "publication_unknown")).all()
    assert [(a.client_id, a.object_id) for a in asked] == [(w.cid, str(pub(db, aid).id))]


def test_new_restore_asks_again(db):
    w = Case(db)
    aid = new_article(db, w.cid)
    assert w.take(aid)
    w.hold()
    w.decide(pub(db, aid), "not_published")
    w.clock.advance(hours=1)
    w.hold()
    assert pub(db, aid).status == "unknown"


def test_plain_downtime_does_not_ask_about_manual_rows(db):
    """run_gap чаще всего простой: после восстановления запрет включают вручную (BACKUP.md)."""
    w = Case(db)
    aid, taken = with_channel(w), new_article(db, w.cid, slug="taken")
    assert w.take(aid) and w.take(taken)
    w.publish_by_hand(aid)
    rg.check(db, w.clock())
    db.commit()
    w.clock.advance(hours=3)
    assert rg.check(db, w.clock()).hold_reason == "run_gap"
    db.commit()
    w.run()
    w.release()
    w.run()
    assert pub(db, taken).status == pub(db, aid, "dzen").status == "pending" and w.listed() == []
    assert w.text(pub(db, taken)) is None and w.text(pub(db, aid, "dzen")) is None
    pub(db, aid, "dzen").created_at = w.clock()  # вариант вернули импортом сразу после снятия
    db.commit()
    w.run(minutes=5)
    assert w.listed() == []


# ---------- ручные каналы ----------

def test_channel_row_of_article_out_before_copy_asks_human(db):
    w = Case(db)
    aid = with_channel(w)
    assert w.take(aid)
    w.publish_by_hand(aid)
    w.clock.advance(hours=3)
    w.hold()
    assert w.listed() == [("dzen", rg.ASK_MANUAL)]
    w.release()
    assert w.text(pub(db, aid, "dzen")) == "not_pending"
    w.decide(pub(db, aid, "dzen"), "not_published")
    assert pub(db, aid, "dzen").maybe_posted  # ответ получен: сервер строку себе не берет и второй раз не спросит
    assert w.text(pub(db, aid, "dzen")) is None
    w.run(times=2)
    assert pub(db, aid, "dzen").status == "pending"
    w.publish_by_hand(aid, DZEN, "dzen")


@pytest.mark.parametrize("how", ["reconciled", "answered"])
def test_channel_row_waits_for_site_result_and_asks_at_once_when_article_was_out(db, how):
    w = Case(db)
    aid = with_channel(w)
    w.hold()
    assert pub(db, aid, "dzen").restore_check and w.listed() == []
    if how == "reconciled":
        w.release()
        w.plat.add(pub(db, aid).idempotency_key)
        w.connect()
        seen = []
        real = pub_module_settle(w, seen)
        assert real == "published" and seen == ["unknown"]
    else:
        w.run(times=MAX_RECONCILE_ERRORS)
        w.release()
        w.decide(pub(db, aid), "published", ART_URL)
        assert pub(db, aid, "dzen").status == "unknown"  # тем же решением, до следующего прохода
    assert w.listed() == [("dzen", rg.ASK_MANUAL)]


def pub_module_settle(w, seen):
    """Проход сверки без общего шага в конце: строка канала решена той же транзакцией, что и сайт."""
    p = publisher(w.source, w.clock, w.alerts)
    from echo_api.publishing.publisher import RunReport

    p.reconcile_restored(w.cid, w.source.channels, RunReport())
    aid = w.db.scalar(select(Publication.article_id).where(Publication.client_id == w.cid).limit(1))
    seen.append(pub(w.db, aid, "dzen").status)
    return pub(w.db, aid).status


def test_channel_row_of_article_that_was_not_out_is_offered_as_usual(db):
    w = Case(db)
    aid = with_channel(w)
    w.hold()
    w.connect()
    w.run()
    # на сайте нет, поста быть не могло
    assert not pub(db, aid).restore_check and not pub(db, aid, "dzen").restore_check
    w.release()
    w.run(times=2)
    assert pub(db, aid).status == "published" and w.plat.calls == 1
    assert pub(db, aid, "dzen").status == "pending" and w.text(pub(db, aid, "dzen")) is None


@pytest.mark.parametrize("due", [True, False])
def test_blog_answer_not_found_proves_nothing(db, due):
    """Блог на поддомене записей не помнит: статья могла выйти до аварии, о посте ручного канала решает человек."""
    w = Case(db)
    aid = with_channel(w)
    if not due:
        db.get(Article, aid).publish_after = T0 + timedelta(days=2)
        db.commit()
    w.source = Source(site=lambda cid: BlogChannel("blog.kuhni.ru"))
    w.hold()
    w.run()
    assert not pub(db, aid).restore_check
    row = pub(db, aid, "dzen")
    assert (row.status, row.restore_check) == (("unknown", False) if due else ("pending", False))


def test_wrong_answer_about_site_does_not_offer_second_post(db):
    """Человек ошибся: «не вышло», а публикатор нашел статью. Пост ручного канала мог выйти вместе с ней."""
    w = Case(db)
    aid = with_channel(w)
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS)
    w.release()
    w.decide(pub(db, aid), "not_published")
    assert pub(db, aid, "dzen").restore_check
    w.plat.add(pub(db, aid).idempotency_key)
    w.connect()
    w.run()
    assert pub(db, aid).status == "published" and pub(db, aid, "dzen").status == "unknown"


def test_right_answer_about_site_frees_channel_post(db):
    w = Case(db)
    aid = with_channel(w)
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS)
    w.release()
    w.decide(pub(db, aid), "not_published")
    w.connect()
    w.run()
    assert w.plat.calls == 1 and pub(db, aid, "dzen").status == "pending" and not pub(db, aid, "dzen").restore_check


def test_articles_are_judged_one_by_one_and_automatic_rows_keep_their_mark(db):
    """Одна статья клиента вышла, другая нет: решение по каждой свое. Пометку анонса Telegram итог сайта не снимает."""
    w = Case(db)
    consent(db, w.cid, "kuhni.ru", "tg", now=T0 - timedelta(days=1))
    out, new = with_channel(w, slug="out"), with_channel(w, slug="new")
    auto = with_channel(w, slug="auto", channel="tg")
    w.plat.add(pub(db, out).idempotency_key)
    w.connect()
    w.hold()
    w.run()
    assert pub(db, out, "dzen").status == "unknown"
    assert pub(db, new, "dzen").status == "pending" and not pub(db, new, "dzen").restore_check
    assert not pub(db, auto).restore_check and pub(db, auto, "tg").restore_check


def test_channel_row_flagged_before_fresh_publication_is_cleared(db):
    """Итог по сайту: статья вышла уже после снятия запрета. Пометка не висит вечно и человека не зовет."""
    w = Case(db)
    aid = with_channel(w)
    w.hold()
    w.release()
    site = pub(db, aid)
    site.status, site.url, site.restore_check = "published", ART_URL, False
    site.attempt_started_at = site.published_at = w.clock() + timedelta(minutes=1)
    db.commit()
    w.run()
    row = pub(db, aid, "dzen")
    assert row.status == "pending" and not row.restore_check and w.listed() == []


def add_variant(w, aid, channel="dzen", now=None):
    """Импорт вернул вариант канала статье, которая уже в базе."""
    art = w.db.get(Article, aid)
    c.import_article(w.db, art.client_id, c.ImportedArticle(
        slug=art.slug, title=art.title, html=art.html, content_sha256=art.content_sha256, merge_sha="b" * 40,
        variants=(c.ImportedVariant(channel, "Анонс {{article_url}}", "d" * 64),), ymyl="нет"), now=now or w.clock())
    w.db.commit()


@pytest.mark.parametrize("when", ["held", "released", "import_began_before_release"])
def test_channel_row_created_by_import_after_restore_asks_at_once(db, when):
    """Статья вышла до аварии, вариант канала вернул импорт: строка новая, а пост мог уже выйти. Человека спрашивает
    сам импорт: до прохода публикатора кабинет текст не выдает."""
    w = Case(db)
    aid = new_article(db, w.cid)
    assert w.take(aid)
    w.publish_by_hand(aid)
    w.clock.advance(hours=3)
    w.hold()
    began = w.clock()
    w.clock.advance(minutes=3)
    if when != "held":
        w.release()
    add_variant(w, aid, now=began if when == "import_began_before_release" else None)
    assert w.listed() == [("dzen", rg.ASK_MANUAL)]
    if when == "held":
        w.release()
    approve_channel(w, aid)
    assert w.text(pub(db, aid, "dzen")) == "not_pending"
    w.decide(pub(db, aid, "dzen"), "not_published")
    w.run(minutes=5, times=2)
    assert w.text(pub(db, aid, "dzen")) is None and w.listed() == []


def test_import_after_restore_does_not_ask_about_posts_that_could_not_be_out(db):
    """Статья на сайте не выходила: пометки нет. Итога по сайту еще нет: пометка ждет, человека не зовет."""
    w = Case(db)
    clear, waits = new_article(db, w.cid, slug="clear"), new_article(db, w.cid, slug="waits")
    w.hold()
    pub(db, clear).restore_check = False  # сверка сайта: не найдено
    db.commit()
    w.release()
    w.clock.advance(minutes=3)
    add_variant(w, clear)
    add_variant(w, waits)
    assert w.listed() == [] and [pub(db, a, "dzen").status for a in (clear, waits)] == ["pending"] * 2
    assert not pub(db, clear, "dzen").restore_check and pub(db, waits, "dzen").restore_check


def test_import_after_downtime_does_not_ask(db):
    w = Case(db)
    aid = new_article(db, w.cid)
    assert w.take(aid)
    w.publish_by_hand(aid)
    rg.check(db, w.clock())
    w.clock.advance(hours=3)
    assert rg.check(db, w.clock()).hold_reason == "run_gap"
    db.commit()
    w.release()
    add_variant(w, aid)
    row = pub(db, aid, "dzen")
    assert row.status == "pending" and not row.restore_check and w.listed() == []


def test_import_asks_only_about_its_client(db):
    w = Case(db)
    mine, own = new_article(db, w.cid), w.cid
    w.cid = make_client(db, "other")
    theirs = with_channel(w)
    w.hold()
    w.release()
    for aid in (mine, theirs):  # итог по сайту есть, проход публикатора еще не дошел
        row = pub(db, aid)
        row.status, row.url, row.attempt_started_at, row.restore_check = "published", ART_URL, T0, False
    db.commit()
    add_variant(w, mine)
    assert w.listed() == [] and pub(db, theirs, "dzen").restore_check
    w.cid = own
    assert w.listed() == [("dzen", rg.ASK_MANUAL)]


def test_ordinary_new_channel_row_long_after_restore_is_not_asked(db):
    """Новая статья через сутки после снятия вышла на сайте: пост ручного канала предлагается как обычно."""
    w = Case(db)
    w.hold()
    w.release()
    w.clock.advance(days=1)
    aid = with_channel(w)
    site = pub(db, aid)
    site.status, site.url, site.restore_check, site.attempt_started_at = "published", ART_URL, False, w.clock()
    db.commit()
    w.run(times=2)
    assert pub(db, aid, "dzen").status == "pending" and w.listed() == []


def test_announcement_that_server_sends_itself_keeps_its_own_check(db):
    """ВКонтакте с разрешением: строку берет себе сервер (`prepare`) и сверяет как автоматическую. Без этого после
    ответа «не вышло» пост остался бы человеку."""
    w = Case(db)
    consent(db, w.cid, "vk:1", "vk", now=T0 - timedelta(days=1))
    aid = with_channel(w, channel="vk")
    assert w.take(aid)
    w.publish_by_hand(aid)
    w.clock.advance(hours=3)
    w.hold()
    assert pub(db, aid, "vk").status == "pending" and pub(db, aid, "vk").restore_check
    w.release()
    vk = Platform()
    w.source = Source(vk=FakeChannel(vk, channel="vk", target="vk:1", auto=False))
    w.run()
    row = pub(db, aid, "vk")
    assert (row.mode, row.status, row.needs_human) == ("auto", "unknown", True) and vk.calls == 0
    w.decide(row, "not_published")
    w.run()
    assert pub(db, aid, "vk").status == "published" and vk.calls == 1


def test_answer_about_one_client_does_not_touch_another(db):
    w = Case(db)
    aid = with_channel(w)
    other = make_client(db, "other")
    theirs = new_article(db, other, variants=[variant("dzen", "Анонс {{article_url}}")])
    w.hold()
    w.run(times=MAX_RECONCILE_ERRORS)
    row = pub(db, theirs)  # итог по сайту у чужой статьи уже есть, а проход до нее еще не дошел
    row.status, row.url = "published", ART_URL
    db.commit()
    w.decide(pub(db, aid), "published", ART_URL)
    assert pub(db, aid, "dzen").status == "unknown" and pub(db, theirs, "dzen").status == "pending"
