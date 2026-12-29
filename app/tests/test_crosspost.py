"""Автоматические анонсы (publishing/crosspost.py): одно разрешение на канал, анонс вышедшей статьи, дублей нет.

Главное: без действующего разрешения владельца в канал не уходит ничего; вышедшая статья дает ровно один анонс.
"""
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from test_announce import BODY, DESC
from test_publisher import (
    MERGE,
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
    sha,
    variant,
)

from echo_api import publish_pace, service_hold
from echo_api.models import (
    Article,
    ArticleVariant,
    AuditLog,
    ChannelAutopost,
    Client,
    ClientBlog,
    Publication,
    PublisherGuard,
    Site,
)
from echo_api.publishing import attention, crosspost, live_page, restore_guard
from echo_api.publishing import content as c
from echo_api.publishing.channels import BlogChannel

CHAT = "-1001234567890"
DAY = timedelta(days=1)


def article(db, cid, slug="kak-vybrat", body=BODY, desc=DESC, title="Как выбрать кухню: таблица размеров", variants=(),
            publish_after=None, now=T0):
    item = c.ImportedArticle(slug=slug, title=title, html="<p>%s</p>" % slug, content_sha256=sha(slug + body + title),
                             merge_sha=MERGE, meta_description=desc, body_md=body, variants=tuple(variants),
                             publish_after=publish_after)
    r = c.import_article(db, cid, item, now=now)
    db.commit()
    approve(db, cid, r.article_id)
    return r.article_id


class World:
    """Клиент с сайтом и каналом; run: один запуск публикатора со страницей статьи, которая открывается."""

    def __init__(self, db, script=(), slug="kuhni", page=True, **kw):
        self.db, self.clock, self.alerts = db, FakeClock(), Alerts()
        self.cid = make_client(db, slug, site="https://kuhni.ru", **kw)
        self.site, self.tg_platform, self.page = Platform(), Platform(script), page
        self.tg = FakeChannel(self.tg_platform, channel="tg", target=CHAT, auto=False)

    def allow(self, target=CHAT):
        user = consent(self.db, self.cid, target, now=self.clock())
        self.db.commit()
        return user

    def run(self, times=1, **step):
        report = None
        for _ in range(times):
            report = publisher(Source(site=FakeChannel(self.site), tg=self.tg), self.clock, self.alerts,
                               page_ok=lambda url: self.page).run_once()
            self.clock.advance(**(step or {"minutes": 5}))
        return report.counts

    def tg_row(self, aid):
        return pub(self.db, aid, "tg")


def release(db, now, user_id):
    """Снятие запрета по порядку: сначала полный импорт обоих источников (решение 1259)."""
    for source in ("release", "ext"):
        restore_guard.record_import(db, source, sha="a" * 40, commit_time=None, missing=0, rc=0, started_at=now,
                                    finished_at=now)
    assert restore_guard.release(db, now, user_id=user_id, note="сверено по порядку", confirmed=True)


def log(db, action):
    return db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == action))


def test_published_article_gets_one_announcement(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.run(times=6)
    assert w.site.calls == 1 and w.tg_platform.calls == 1 and w.tg_platform.count() == 1
    row, body = w.tg_row(aid), w.tg.items[0].body
    assert row.status == "published" and row.mode == "auto" and row.target == CHAT
    assert body.startswith("**Как выбрать кухню") and DESC in body
    assert body.count("https://kuhni.ru/kak-vybrat/?utm_source=tg") == 1 and not w.alerts
    var = db.scalar(select(ArticleVariant))
    assert var.origin == "auto" and var.approved_by is None and var.approved_sha256 == var.content_sha256
    assert log(db, "variant_auto_approved") == 1


def test_no_permission_means_nothing_goes_out(db):
    w = World(db)
    article(db, w.cid, variants=[variant("tg")])
    aid = db.scalar(select(Article.id))
    v = db.scalar(select(ArticleVariant))
    # даже согласованный человеком анонс без разрешения на канал не уходит
    c.approve_variant(db, w.cid, aid, "tg", v.content_sha256, user_id=make_user(db), role="client", now=T0)
    db.commit()
    w.run(times=4)
    assert w.site.calls == 1 and w.tg_platform.calls == 0 and w.tg_row(aid).status == "pending"
    assert w.run()["clients_selected"] == 0  # без разрешения это не работа: адаптер канала даже не открывается


def test_permission_of_another_client_does_not_help(db):
    w, other = World(db), World(db, slug="other")
    other.allow()
    aid = article(db, w.cid)
    w.run(times=4)
    assert w.tg_platform.calls == 0 and w.tg_row(aid) is None


def test_ready_row_is_judged_by_permission_of_its_own_client(db):
    """Готовый согласованный анонс ждет, разрешение на такой же канал включено у другого клиента: наш не уходит."""
    w, other = World(db), World(db, slug="other")
    other.allow()
    user = w.allow()
    aid = article(db, w.cid, variants=[variant("tg")])
    c.approve_variant(db, w.cid, aid, "tg", variant("tg").content_sha256, user_id=user, role="client", now=w.clock())
    crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
    db.commit()
    w.run(times=4)
    p = w.tg_row(aid)
    assert w.site.calls == 1 and w.tg_platform.calls == 0 and p.status == "pending"
    assert crosspost.sendable(db, p.id, w.clock()) is False


def test_article_published_before_permission_is_not_announced(db):
    w = World(db)
    aid = article(db, w.cid)
    w.run()
    assert pub(db, aid).status == "published"
    w.allow()
    w.run(times=4)
    assert w.tg_row(aid) is None and w.tg_platform.calls == 0


def test_old_article_is_not_announced(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.tg = None
    w.run(times=1)
    w.clock.advance(days=8)
    w.run()
    assert pub(db, aid).status == "published" and w.tg_row(aid) is None


def test_switch_off_removes_waiting_and_on_again_does_not_revive(db):
    w = World(db, internal=True, page=False)
    user = w.allow()
    aid = article(db, w.cid)
    w.run(times=2)
    assert w.tg_row(aid).status == "pending" and w.tg_platform.calls == 0
    assert crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
    db.commit()
    assert w.tg_row(aid) is None and db.scalar(select(ArticleVariant)) is None
    w.page = True
    w.run(times=2, hours=1)
    assert w.tg_platform.calls == 0
    w.allow()
    w.run(times=2, hours=1)
    assert w.tg_platform.calls == 0 and w.tg_row(aid) is None
    second = article(db, w.cid, slug="vtoraya")
    w.run(times=3, hours=13)
    assert w.tg_platform.calls == 1 and w.tg_row(second).status == "published"


def test_switch_off_keeps_published_and_unknown_rows(db):
    w = World(db, ["timeout_after_accept"])
    user = w.allow()
    aid = article(db, w.cid)
    w.run(times=2)
    assert w.tg_row(aid).status == "unknown"
    crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
    db.commit()
    assert w.tg_row(aid).status == "unknown"  # пост мог выйти: строку решает человек
    w.allow()
    w.run(times=5, hours=1)
    assert w.tg_platform.calls == 1


@pytest.mark.parametrize("change", ["off", "pause", "withdrawn", "target", "site", "hold", "unapproved", "restore"])
def test_change_during_page_check_stops_the_post(db, change, monkeypatch):
    """Страницу статьи проверяли, а клиент в это время выключил анонсы, поставил паузу или сменил канал."""
    w = World(db)
    user = w.allow()
    aid = article(db, w.cid)
    w.run()
    calls = []

    def page_ok(_url):
        calls.append(1)
        if change == "off":
            crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
        elif change == "pause":
            c.set_pause(db, w.cid, user_id=user, role="client", reason="стоп", now=w.clock())
        elif change == "withdrawn":
            db.execute(update(Article).values(withdrawn_at=w.clock()))
        elif change == "site":
            db.execute(update(Site).values(url="https://novyi.ru"))
        elif change == "hold":
            monkeypatch.setattr(service_hold, "service_hold", lambda *a, **k: "closed")
        elif change == "unapproved":
            db.execute(update(ArticleVariant).values(approved_sha256=None))
        elif change == "restore":
            restore_guard.check(db, w.clock())
            restore_guard.hold(db, w.clock(), window_from=T0)
        else:
            crosspost.grant(db, w.cid, "tg", "-1009999999999", user_id=user, now=w.clock())
        db.commit()
        return True

    publisher(Source(site=FakeChannel(w.site), tg=w.tg), w.clock, page_ok=page_ok).run_once()
    assert calls == [1] and w.tg_platform.calls == 0
    row = w.tg_row(aid)
    assert row.status == "pending" and row.last_reason == "work_unavailable" and row.attempts == 0


def test_permission_is_for_one_target_only(db):
    w = World(db)
    w.allow(target="-1009999999999")
    aid = article(db, w.cid)
    counts = w.run(times=2)
    assert counts["autopost_off"] == 1 and w.tg_platform.calls == 0 and w.tg_row(aid).status == "pending"


def test_site_change_switches_announcements_off_until_owner_allows_again(db):
    w = World(db, page=False)
    w.allow()
    aid = article(db, w.cid)
    w.run(times=2)
    assert crosspost.enabled(db, w.cid, "tg") and w.tg_row(aid).status == "pending"
    db.execute(update(Site).values(url="https://novyi.ru"))
    db.commit()
    w.page = True
    second = article(db, w.cid, slug="vtoraya")
    w.run(times=2, hours=13)
    assert not crosspost.enabled(db, w.cid, "tg") and w.tg_platform.calls == 0 and w.tg_row(second) is None
    w.allow()
    row = crosspost.get(db, w.cid, "tg")
    assert row.site_url == "https://novyi.ru" and row.since == w.clock() and crosspost.enabled(db, w.cid, "tg")


def test_waiting_announcement_expires_with_article_age(db):
    """Канал чинили неделю: собранный анонс снят, согласованный системой готовый анонс тоже не уходит."""
    w = World(db, internal=True, page=False, site_daily_limit=2)
    w.allow()
    auto, ready = article(db, w.cid), article(db, w.cid, slug="gotovaya", variants=[variant("tg")])
    w.run(times=3)
    assert w.tg_row(auto).status == w.tg_row(ready).status == "pending"
    w.page = True
    w.clock.advance(days=8)
    w.run(times=3, hours=25)
    assert w.tg_platform.calls == 0 and w.tg_row(auto) is None and log(db, "announce_removed") == 1
    assert w.tg_row(ready).status == "pending"


@pytest.mark.parametrize("how", ["retry", "not_published"])
def test_human_decision_sends_old_announcement_once(db, how):
    """Человек вернул анонс в очередь через месяц и после перевключения анонсов: уходит, и ровно один раз."""
    w = World(db, ["reject"] if how == "retry" else ["timeout_before_accept"])
    user = w.allow()
    aid = article(db, w.cid)
    w.run(times=2)
    row = w.tg_row(aid)
    assert row.status == ("failed" if how == "retry" else "unknown")
    crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
    db.commit()
    w.clock.advance(days=30)

    def act():
        if how == "retry":
            return attention.retry(db, w.cid, row.id, user_id=user, role="admin", now=w.clock(), confirmed=True)
        return attention.decide(db, w.cid, row.id, "not_published", user_id=user, role="admin", now=w.clock(),
                                confirmed=True)

    with pytest.raises(attention.DecisionError) as e:  # анонсы выключены: строка не должна молча висеть в очереди
        act()
    assert e.value.code == "autopost_off"
    db.rollback()
    w.allow()
    assert act() == "pending"
    db.commit()
    before = w.tg_platform.calls
    w.run(times=4, hours=1)
    assert w.tg_platform.calls == before + 1 and w.tg_row(aid).status == "published"


def test_cli_decision_without_user_cannot_revive_old_announcement(db):
    w = World(db, ["reject"])
    w.allow()
    aid = article(db, w.cid)
    w.run(times=2)
    w.clock.advance(days=30)
    with pytest.raises(attention.DecisionError):
        attention.retry(db, w.cid, w.tg_row(aid).id, user_id=None, role="admin", now=w.clock(), confirmed=True)


@pytest.mark.parametrize("flag", ["maybe_posted", "restore_check"])
def test_waiting_row_that_may_be_posted_is_never_dropped(db, flag):
    w = World(db, page=False)
    user = w.allow()
    aid = article(db, w.cid)
    w.run(times=2)
    db.execute(update(Publication).where(Publication.channel == "tg").values(**{flag: True}))
    db.commit()
    crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
    crosspost.expire(db, w.clock() + 30 * DAY)
    db.commit()
    assert w.tg_row(aid) is not None and db.scalar(select(ArticleVariant)) is not None


def test_late_human_decision_about_site_still_counts_as_restore_window(db):
    """Статья отправлена до запрета, дату выхода человек проставил через 5 дней: анонс все равно решает человек."""
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.run()
    restore_guard.check(db, w.clock())
    restore_guard.hold(db, w.clock(), window_from=T0)
    db.commit()
    release(db, w.clock(), make_user(db))
    w.clock.advance(days=5)
    db.execute(update(Publication).values(published_at=w.clock()))
    db.commit()
    w.run(times=2)
    assert w.tg_platform.calls == 0 and w.tg_row(aid).status == "unknown"


def test_page_address_outside_client_site_gives_no_announcement(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.run()
    db.execute(update(Publication).values(url="https://chuzhoy.ru/kak-vybrat/"))
    db.commit()
    w.run(times=2)
    assert w.tg_row(aid) is None and w.tg_platform.calls == 0


def test_same_channel_again_keeps_date_new_channel_starts_over(db):
    w = World(db)
    w.allow()
    w.clock.advance(hours=1)
    w.allow()
    assert crosspost.get(db, w.cid, "tg").since == T0
    w.allow(target="-1009999999999")
    row = crosspost.get(db, w.cid, "tg")
    assert row.since == T0 + timedelta(hours=1) and row.target == "-1009999999999"


def test_declined_channel_and_removed_file_give_no_announcement(db):
    w = World(db, internal=True, site_daily_limit=2)
    w.allow()
    declined = article(db, w.cid, variants=[variant("tg")])
    c.decline_channel(db, w.cid, declined, "tg", user_id=None, role="client", now=T0)
    removed = article(db, w.cid, slug="snyataya")
    db.commit()
    w.tg = None
    publisher(Source(site=FakeChannel(w.site)), w.clock).run_once()
    assert pub(db, removed).status == "published"
    c.withdraw_article(db, w.cid, "snyataya", now=w.clock(), reason="file_removed")
    db.commit()
    w.run(times=3)
    assert w.tg_row(declined) is None and w.tg_row(removed) is None
    c.files_returned(db, w.cid, {"snyataya"}, w.clock())  # файл вернули: анонс уходит (Issue #707)
    db.commit()
    w.run()
    assert w.tg_row(declined) is None and w.tg_row(removed) is not None


def test_declined_channel_stays_declined_after_import_drops_the_text(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid, variants=[variant("tg")])
    c.decline_channel(db, w.cid, aid, "tg", user_id=None, role="client", now=T0)
    db.commit()
    _reimport(db, w)
    assert db.scalar(select(ArticleVariant)) is None
    w.run(times=3)
    assert pub(db, aid).status == "published" and w.tg_row(aid) is None


def test_ready_announcement_approved_by_system_does_not_survive_off_and_on(db):
    """Анонс из репозитория, согласованный разрешением, ждал страницу; анонсы выключили и включили: он не уходит."""
    w = World(db, page=False)
    user = w.allow()
    aid = article(db, w.cid, variants=[variant("tg")])
    w.run(times=2)
    crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
    db.commit()
    w.page = True
    w.allow()
    counts = w.run(times=3, hours=2)
    assert w.tg_platform.calls == 0 and w.tg_row(aid).status == "pending" and counts["clients_selected"] == 0
    # а согласованный человеком уходит: это его прямое решение
    v = db.scalar(select(ArticleVariant))
    c.approve_variant(db, w.cid, aid, "tg", v.content_sha256, user_id=user, role="client", now=w.clock())
    db.commit()
    w.run()
    assert w.tg_platform.calls == 1


@pytest.mark.parametrize("spoil", ["pause", "closed", "unapproved", "hold"])
def test_announcement_is_not_prepared_for_stopped_client_or_article(db, spoil):
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.run()
    if spoil == "pause":
        c.set_pause(db, w.cid, user_id=make_user(db), role="client", reason="стоп", now=w.clock())
    elif spoil == "closed":
        db.execute(update(Client).values(status="closed"))
    elif spoil == "unapproved":
        db.execute(update(Article).values(approved_sha256=None))
    else:
        restore_guard.check(db, w.clock())
        restore_guard.hold(db, w.clock(), window_from=T0)
    db.commit()
    assert crosspost.prepare(db, w.cid, aid, "tg", w.clock()) == ""
    assert w.tg_row(aid) is None


def test_ready_announcement_from_repository_is_used_instead(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid, variants=[variant("tg", "Готовый анонс {{article_url}}")])
    w.run(times=3)
    assert w.tg_platform.calls == 1 and w.tg.items[0].body.startswith("Готовый анонс https://")
    assert w.tg_row(aid).status == "published" and db.scalar(select(ArticleVariant.origin)) == "import"


def _reimport(db, w, variants=()):
    item = c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html="<p>kak-vybrat</p>",
                             content_sha256=sha("kak-vybrat" + BODY + "Как выбрать кухню: таблица размеров"),
                             merge_sha=MERGE, meta_description=DESC, body_md=BODY, variants=tuple(variants))
    r = c.import_article(db, w.cid, item, now=w.clock())
    db.commit()
    return r


def test_repeated_import_keeps_auto_announcement_before_and_after_sending(db):
    w = World(db, page=False)
    w.allow()
    aid = article(db, w.cid)
    w.run(times=2)
    assert _reimport(db, w).status == "unchanged" and w.tg_row(aid).status == "pending"
    w.page = True
    w.run(times=2, hours=1)
    assert w.tg_row(aid).status == "published"
    r = _reimport(db, w, [variant("tg", "Опоздавший анонс {{article_url}}")])
    assert r.status == "unchanged" and not r.refused_channels
    assert "Опоздавший" not in db.scalar(select(ArticleVariant.body))
    w.run(times=2, hours=25)
    assert w.tg_platform.calls == 1


def test_imported_announcement_replaces_waiting_auto(db):
    w = World(db, page=False)
    w.allow()
    aid = article(db, w.cid)
    w.run(times=2)
    ready = replace(variant("tg", "Готовый анонс {{article_url}}"), format="chek")
    assert _reimport(db, w, [ready]).status == "unchanged"
    assert db.execute(select(ArticleVariant.origin, ArticleVariant.format)).one() == ("import", "chek")
    w.page = True
    w.run(times=3, hours=1)
    assert w.tg_platform.calls == 1 and w.tg.items[0].body.startswith("Готовый анонс")
    assert w.tg_row(aid).status == "published"


def test_article_without_usable_text_is_skipped_once(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid, body="- список", desc="")
    w.run(times=5)
    assert w.tg_row(aid) is None and log(db, "announce_skipped") == 1 and w.tg_platform.calls == 0


def test_failure_of_one_article_does_not_stop_others(db, monkeypatch):
    w = World(db, internal=True, site_daily_limit=2, channel_daily_limit=2)
    w.allow()
    first, second = article(db, w.cid), article(db, w.cid, slug="vtoraya")
    real = crosspost.compose

    def broken(art, *a):
        if art.id == first:
            raise RuntimeError("сбой")
        return real(art, *a)

    monkeypatch.setattr(crosspost, "compose", broken)
    counts = w.run(times=3)
    assert w.tg_row(first) is None and w.tg_row(second).status == "published"
    assert counts["announce_error:RuntimeError"] == 1


def test_channel_keeps_pace_with_site(db):
    """Анонс есть у каждой статьи: канал не реже сайта и не чаще. Предел канала 0 его останавливает."""
    w = World(db, internal=True, site_daily_limit=2)
    w.allow()
    for slug in ("pervaya", "vtoraya", "tretya"):
        article(db, w.cid, slug=slug)
    w.run(times=6)
    assert w.site.calls == 2 and w.tg_platform.calls == 2
    w.run(times=12, hours=5)
    assert w.site.calls == 3 and w.tg_platform.calls == 3


@pytest.mark.send_hours
def test_announcements_go_out_in_daytime_once_a_day(db):
    """Статьи согласованы ночью, отправка ждет 10:00 по Москве. Две вышедшие подряд статьи: анонсы в разные дни."""
    w = World(db, site_daily_limit=1)
    w.allow()
    w.clock.advance(hours=11)  # 23:00 по Москве
    for i in range(3):
        article(db, w.cid, slug=f"noch-{i}")
    sent = []
    for _ in range(3 * 24 * 2):
        before = w.tg_platform.calls
        w.run(minutes=30)
        if w.tg_platform.calls > before:
            sent.append((w.clock() - timedelta(minutes=30)).astimezone(publish_pace.MSK))
    assert w.site.calls == 3 and len(sent) == 3 and len({t.date() for t in sent}) == 3
    assert all(10 <= t.hour < 21 for t in sent) and sent[0].hour == 10


@pytest.mark.send_hours
def test_next_announcement_does_not_wait_full_24_hours(db):
    """Анонс вышел в полдень, следующий утром другого дня: сдвиг не копится (решение 1581)."""
    w = World(db, site_daily_limit=1)
    w.allow()
    for i in range(2):
        article(db, w.cid, slug=f"den-{i}")
    w.run(times=2, minutes=30)
    assert w.tg_platform.calls == 1
    while w.clock().astimezone(publish_pace.MSK).hour != 12:
        w.run(minutes=30)
    assert w.site.calls == 2 and w.tg_platform.calls == 2


@pytest.mark.send_hours
def test_night_announcement_is_not_work(db):
    w = World(db)
    w.allow()
    article(db, w.cid)
    w.run()
    w.clock.advance(hours=9)  # 21:05 по Москве
    assert w.run()["clients_selected"] == 0 and w.tg_platform.calls == 0


def test_zero_channel_limit_stops_announcements(db):
    w = World(db, site_daily_limit=2, channel_daily_limit=0)
    w.allow()
    article(db, w.cid)
    w.run(times=5)
    assert w.site.calls == 1 and w.tg_platform.calls == 0


def test_nothing_is_prepared_under_restore_hold_and_lost_row_goes_to_human(db):
    """База из копии: анонс уже ушел, а строки о нем нет. Второй пост сам не уходит, решает человек."""
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.run()
    restore_guard.check(db, w.clock())
    restore_guard.hold(db, w.clock(), window_from=T0)
    db.commit()
    w.run(times=2)
    assert w.tg_row(aid) is None
    user = make_user(db)
    release(db, w.clock(), user)
    db.commit()
    w.run(times=4)
    row = w.tg_row(aid)
    assert w.tg_platform.calls == 0 and row.status == "unknown" and row.needs_human
    w.clock.advance(days=3)
    fresh = article(db, w.cid, slug="novaya", publish_after=w.clock(), now=w.clock())
    w.run(times=3)
    assert w.tg_row(fresh).status in ("pending", "published") and not w.tg_row(fresh).restore_check


@pytest.mark.parametrize("absent", [False, True])
def test_announcement_of_article_returned_after_release_goes_to_human(db, absent):
    """Статья и анонс вышли до аварии, строк в копии нет. Импорт во время запрета статью не принял, ее вернули после
    снятия с новой датой, человек отметил «вышла»: анонс мог уйти раньше, второй сам не уходит (решение 1259).
    absent: файла при запрете не было, вернули с прежней датой, а дату сдвинули уже после сверки сайта."""
    w = World(db)
    w.allow()
    restore_guard.check(db, w.clock())
    restore_guard.hold(db, w.clock(), window_from=T0)
    restore_guard.record_unaccepted(db, set() if absent else {("kuhni", "kak-vybrat")}, w.clock())
    db.commit()
    w.clock.advance(minutes=5)
    user = make_user(db)
    release(db, w.clock(), user)
    db.commit()
    w.clock.advance(days=1)
    aid = article(db, w.cid, publish_after=T0 if absent else w.clock(), now=w.clock())
    w.site.similar = True
    w.run(times=2)
    db.execute(update(Article).values(publish_after=w.clock()))
    db.commit()
    site = pub(db, aid)
    assert w.site.calls == 0 and site.status == "unknown" and site.needs_human
    assert c.resolve_unknown(db, w.cid, site.id, "published", user_id=user, role="admin", now=w.clock(),
                             url="https://kuhni.ru/kak-vybrat/")
    db.commit()
    w.run(times=4)
    row = w.tg_row(aid)
    assert w.tg_platform.calls == 0 and row.status == "unknown" and row.needs_human


@pytest.mark.parametrize("case", ["in_copy", "returned"])
def test_announcement_of_blog_article_sent_again_after_release_goes_to_human(db, case):
    """Блог на сверку всегда отвечает «не найдено», и статья уходит на сайт заново уже после снятия. Страница та же, а
    анонс мог уйти до аварии: ждет человека. in_copy: статья ждала в копии, после снятия дату сдвинули вперед; returned:
    импорт при запрете ее не принял, вернули после снятия."""
    w = World(db)
    db.add(ClientBlog(client_id=w.cid, host="blog.kuhni.ru", verify_token="b" * 32, verified_at=w.clock(),
                      enabled=True))
    db.commit()
    w.allow()
    aid = article(db, w.cid, publish_after=T0 + DAY) if case == "in_copy" else None

    def run(times):
        for _ in range(times):
            publisher(Source(site=BlogChannel("blog.kuhni.ru"), tg=w.tg), w.clock, w.alerts, page_ok=lambda url: True,
                      live_check=lambda *a: live_page.OK).run_once()
            w.clock.advance(minutes=20)

    restore_guard.check(db, w.clock())
    restore_guard.hold(db, w.clock(), window_from=T0)
    restore_guard.record_unaccepted(db, {("kuhni", "kak-vybrat")} if case == "returned" else set(), w.clock())
    db.commit()
    run(2)
    release(db, w.clock(), make_user(db))
    db.commit()
    w.clock.advance(days=3)
    if case == "returned":
        aid = article(db, w.cid, publish_after=w.clock(), now=w.clock())
    else:
        db.execute(update(Article).values(publish_after=w.clock()))
        db.commit()
    run(6)
    row = w.tg_row(aid)
    assert pub(db, aid).status == "published" and pub(db, aid).attempt_started_at > w.clock() - DAY
    assert w.tg_platform.calls == 0 and row.status == "unknown" and row.needs_human


@pytest.mark.parametrize("restored", [False, True])
def test_announcement_of_manual_article_after_restore_goes_to_human(db, restored):
    """Ручная статья: копия снята, пока она ждала; потом ее вставили на сайт, ушел анонс, случилась авария. Человек
    снова отмечает «Вышло» уже после снятия запрета: второй анонс сам не уходит. Без восстановления
    уходит, как обычно."""
    w = World(db)
    w.allow()
    aid, user = article(db, w.cid), make_user(db)
    assert c.take_manual(db, w.cid, pub(db, aid).id, user_id=user, role="admin", now=w.clock())
    db.commit()
    w.clock.advance(hours=1)
    if restored:
        restore_guard.check(db, w.clock())
        restore_guard.hold(db, w.clock(), window_from=T0)
        db.commit()
        w.run()
        # взятая на ручную публикацию строка ждет ответа человека (Issue #426)
        attention.decide(db, w.cid, pub(db, aid).id, "not_published", user_id=user, role="admin", now=w.clock(),
                         confirmed=True)
        release(db, w.clock(), user)
        db.commit()
    w.clock.advance(hours=1)
    assert c.mark_manual_published(db, w.cid, pub(db, aid).id, url="https://kuhni.ru/kak-vybrat/", user_id=user,
                                   role="admin", now=w.clock())
    db.commit()
    w.run(times=4)
    row = w.tg_row(aid)
    assert (w.tg_platform.calls, row.status, row.needs_human) == ((0, "unknown", True) if restored
                                                                  else (1, "published", False))


def test_article_of_paid_package_is_announced_too(db):
    """Статья, согласованная автопубликацией пакета, анонсируется по разрешению клиента на канал."""
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.run()
    db.add(AuditLog(client_id=w.cid, actor_role="system", action="article_service_approved", object_id=str(aid),
                    detail={"sha": db.get(Article, aid).content_sha256}, created_at=T0))
    db.commit()
    w.run(times=2)
    assert w.tg_row(aid).status == "published"


def test_revoke_without_permission_and_tables_state(db):
    w = World(db)
    assert crosspost.revoke(db, w.cid, "tg", user_id=None, now=T0) is False
    assert not crosspost.enabled(db, w.cid, "tg") and db.scalar(select(func.count()).select_from(ChannelAutopost)) == 0
    assert db.scalar(select(func.count()).select_from(Publication)) == 0 and db.get(PublisherGuard, 1) is not None
    assert new_article(db, w.cid) and imp(db, w.cid).status == "unchanged"


def test_shared_bot_refusal_keeps_the_announcement_waiting(db):
    """Раунд 14, п. 25: getMe прошел, а на отправку 401. Анонс ждет, не тратя попыток, потом выходит."""
    from echo_api import telegram_publisher as tp
    from echo_api.publishing.channels import TelegramChannel

    w, sent, broken = World(db), [], [True]
    w.allow()
    aid = article(db, w.cid)

    def transport(path, body, content_type=None):
        sent.append(path.rsplit("/", 1)[-1])
        if broken[0]:
            return 401, b'{"ok": false, "error_code": 401, "description": "Unauthorized"}'
        return 200, b'{"ok": true, "result": {"message_id": 7}}'

    def run():
        api = tp.TelegramApi(tp.TelegramConfig("12345:" + "A" * 35), transport)
        publisher(Source(site=FakeChannel(w.site), tg=TelegramChannel(api, CHAT, SECRET)), w.clock, w.alerts,
                  page_ok=lambda url: True).run_once()
        w.clock.advance(minutes=5)

    for _ in range(6):
        run()
    row = w.tg_row(aid)
    assert len(sent) >= 4 and row.status == "pending" and row.attempts == 0 and not w.alerts
    broken[0], count = False, len(sent)
    run()
    run()
    assert w.tg_row(aid).status == "published" and len(sent) == count + 1


def test_composed_telegram_post_is_checked_by_the_channel_rules(monkeypatch):
    art = crosspost.Article(title="Как выбрать", meta_description="", body_md="")
    monkeypatch.setattr(crosspost.announce, "build", lambda *_, **__: "**Обрыв " + "слово " * 40 + "{{article_url}}")
    with pytest.raises(crosspost.telegram_publisher.PostError):
        crosspost.compose(art, "https://kuhni.ru/a/", "https://kuhni.ru", "tg")


@pytest.mark.parametrize("channel", crosspost.CHANNELS)
def test_composed_post_does_not_name_the_company(channel):
    lead = "Замеряйте стену у пола и у потолка, числа расходятся. Меньшее берите за основу плана. "
    lead += "Высоту меряйте в трех местах, потому что пол редко бывает ровным. Розетки отметьте на том же плане."
    art = crosspost.Article(title="Как выбрать", meta_description="",
                            body_md=lead + " Kuhni привезет мебель. Хвост без начала.")
    text = crosspost.compose(art, "https://kuhni.ru/a/", "https://kuhni.ru", channel)
    assert "Меньшее берите" in text and "Kuhni" not in text and "Хвост" not in text
