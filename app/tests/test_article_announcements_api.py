"""Анонс статьи в карточке: клиент видит текст до выхода и может его не публиковать (Issue #1131). Без сети."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest
from helpers import sign_in
from notify_support import HEADERS, client_of, web_user
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session
from test_announce import BODY, DESC
from test_articles_api import MERGE, URL, actions, sha
from test_crosspost import CHAT, World, article
from test_person_locks import until_waits
from test_publisher import T0, FakeChannel, FakeClock, Platform, Source, consent, pub, publisher, variant

from echo_api import articles_routes
from echo_api import telegram_publisher as tp
from echo_api.models import (
    Article,
    ArticleVariant,
    ChannelAutopost,
    Client,
    Publication,
    Site,
    TgChannel,
    VkChannelAccess,
    now,
)
from echo_api.publishing import content, crosspost, restore_guard


def packet(html="<p>Кухня</p>", body=BODY, variants=()):
    return content.ImportedArticle(slug="kitchen", title="Как выбрать кухню", html=html, content_sha256=sha(html),
                                   merge_sha=MERGE, meta_description=DESC, body_md=body, variants=tuple(variants))


@pytest.fixture
def sample(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    db.add(Site(client_id=client.id, url="https://kuhni.ru"))
    aid = content.import_article(db, client.id, packet(), now=T0).article_id
    consent(db, client.id, CHAT, now=now() - timedelta(days=1))
    db.commit()
    return web, client, aid


def shown(web, aid):
    return web.get(f"{URL}/{aid}").json()["announcements"]


def decline(web, aid, channel="tg"):
    return web.post(f"{URL}/{aid}/announcements/{channel}/decline", headers=HEADERS)


def row(db, client, aid, channel="tg", **over):
    """Строка анонса, как после импорта готового варианта."""
    content.import_article(db, client.id, packet(variants=[variant(channel)]), now=T0)
    if over:
        db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == channel)
                   .values(**over))
    db.commit()


def test_preview_is_the_text_the_server_will_send(sample, db):
    web, _, aid = sample
    [a] = shown(web, aid)
    assert (a["channel"], a["state"], a["url"]) == ("tg", "planned", None)
    assert a["body"].startswith("**Как выбрать кухню**") and DESC in a["body"]
    assert a["body"].count("{{article_url}}") == 1
    assert db.scalar(select(Publication.id).where(Publication.channel == "tg")) is None  # просмотр ничего не создает


def test_words_of_the_post_cover_are_shown_with_its_text(sample, db):
    web, client, aid = sample
    assert [a["cover"] for a in shown(web, aid)] == [None]  # анонс соберет сервер: своей картинки нет
    post = replace(variant("tg"), cover="truck: Сайт переехал. | А страницы?")
    content.import_article(db, client.id, packet(variants=[post]), now=T0)
    db.execute(update(ArticleVariant).values(approved_sha256=ArticleVariant.content_sha256, approved_at=T0))
    db.commit()
    [a] = shown(web, aid)
    assert (a["state"], a["cover"]) == ("planned", "Сайт переехал. А страницы?")


def test_decline_before_anything_is_queued(sample, db):
    web, client, aid = sample
    card = decline(web, aid).json()
    assert card["announcements"] == [{"channel": "tg", "state": "declined", "body": None, "cover": None, "url": None,
                                      "waits_channel": False, "can_repost": False, "call": None, "size": None,
                                      "to_dzen": False, "draft": None, "picture": None}]
    assert decline(web, aid).status_code == 200  # повтор нажатия
    assert actions(db, client).count("channel_declined") == 1
    assert db.get(Article, aid, populate_existing=True).status == "in_review"  # статья остается
    # готовый анонс из репозитория пришел позже: отказ в силе
    row(db, client, aid)
    assert shown(web, aid)[0]["state"] == "declined"


def test_decline_of_a_ready_announcement_removes_the_row(sample, db):
    web, client, aid = sample
    row(db, client, aid)
    assert "{{article_url}}" in shown(web, aid)[0]["body"]
    assert decline(web, aid).json()["announcements"][0]["state"] == "declined"
    assert db.scalar(select(Publication.id).where(Publication.channel == "tg")) is None


def test_without_permission_there_is_nothing_to_show_or_decline(sample, db):
    web, client, aid = sample
    crosspost.revoke(db, client.id, "tg", user_id=None, now=now())
    db.commit()
    assert shown(web, aid) == [] and decline(web, aid).status_code == 409
    row(db, client, aid)  # анонс из репозитория без разрешения тоже никуда не уйдет
    assert shown(web, aid) == [] and "channel_declined" not in actions(db, client)


@pytest.mark.parametrize("over,state", [
    (dict(status="publishing", attempt_id=uuid.uuid4(), attempt_started_at=T0, heartbeat_at=T0), "publishing"),
    (dict(status="unknown"), "unknown"), (dict(status="failed"), "failed"),
    (dict(maybe_posted=True), "unknown"), (dict(restore_check=True), "unknown")])
def test_started_announcement_cannot_be_declined(sample, db, over, state):
    web, client, aid = sample
    row(db, client, aid, **over)
    assert shown(web, aid)[0]["state"] == state
    r = decline(web, aid)
    assert (r.status_code, r.json()) == (409, {"error": "not_decidable"})
    assert "channel_declined" not in actions(db, client)


@pytest.mark.parametrize("url,out", [("https://t.me/kuhni/5", "https://t.me/kuhni/5"), (None, None),
                                     ("javascript:alert(1)", None)])
def test_published_announcement_links_to_the_post(sample, db, url, out):
    web, client, aid = sample
    row(db, client, aid, status="published", url=url, published_at=now())
    [a] = shown(web, aid)
    assert (a["state"], a["url"]) == ("published", out)


def test_article_without_suitable_text_says_so(sample, db):
    web, client, aid = sample
    content.import_article(db, client.id, content.ImportedArticle(
        slug="kitchen", title="Цены", html="<p>2</p>", content_sha256=sha("2"), merge_sha=MERGE,
        meta_description="", body_md="- 1000 руб."), now=T0)
    db.commit()
    assert shown(web, aid) == [{"channel": "tg", "state": "no_text", "body": None, "cover": None, "url": None,
                                      "waits_channel": False, "can_repost": False, "call": None, "size": None,
                                      "to_dzen": False, "draft": None, "picture": None}]
    assert decline(web, aid).status_code == 409


def test_project_without_a_site_promises_nothing(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    aid = content.import_article(db, client.id, packet(), now=T0).article_id
    consent(db, client.id, CHAT, now=T0)
    db.commit()
    assert shown(web, aid) == []


@pytest.mark.parametrize("case", ["withdrawn", "rejected", "site_moved", "manual_shown", "old",
                                  "before", "channel_stopped", "foreign_page", "file_removed"])
def test_announcement_that_will_not_go_is_not_promised(sample, db, case):
    web, client, aid = sample
    if case == "withdrawn":
        db.get(Article, aid).withdrawn_at = T0
    elif case == "rejected":
        db.get(Article, aid).status = "rejected"
    elif case == "site_moved":
        db.execute(update(Site).where(Site.client_id == client.id).values(url="https://drugoy.ru"))
    elif case == "manual_shown":
        row(db, client, aid, mode="manual")
        assert shown(web, aid)[0]["state"] == "planned"
        content.audit(db, client.id, "manual_text_shown", role="client", now=now(),
                      object_id=db.scalar(select(Publication.id).where(Publication.channel == "tg")))
    elif case == "channel_stopped":
        db.execute(update(Client).where(Client.id == client.id).values(channel_daily_limit=0))
    elif case == "foreign_page":
        db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "site").values(
            status="published", url="https://chuzhoy.ru/kitchen/", published_at=now()))
    elif case == "file_removed":
        content.audit(db, client.id, content.PUBLISHED_FILE_REMOVED, role="system", object_id=aid, now=now())
    else:
        moment = now() - timedelta(days=8 if case == "old" else 2)
        if case == "old":
            crosspost.revoke(db, client.id, "tg", user_id=None, now=T0)
            consent(db, client.id, CHAT, now=now() - timedelta(days=30))
        db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "site").values(
            status="published", url="https://kuhni.ru/kitchen/", published_at=moment))
    db.commit()
    assert shown(web, aid) == []
    assert decline(web, aid).status_code == 409


def test_only_the_owner_of_this_project_declines(sample, db, gw):
    web, _, aid = sample
    other = web_user(gw, "2002", "petr")
    assert decline(other, aid).status_code == 404
    assert decline(web, aid, "site").status_code == decline(web, aid, "tg%00").status_code == 404
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert shown(web, aid)[0]["state"] == "planned"  # участник читает
    assert decline(web, aid).status_code == 403


def test_decline_works_while_publishing_is_paused(sample, db):
    web, client, aid = sample
    content.set_pause(db, client.id, user_id=None, role="admin", reason="Пауза", now=T0)
    db.commit()
    assert decline(web, aid).json()["announcements"][0]["state"] == "declined"


def test_declined_article_is_published_without_announcement(db):
    """Отказ до выхода: статья вышла, анонса нет; следующая статья анонсируется."""
    w = World(db)
    user = w.allow()
    first = article(db, w.cid)
    assert crosspost.decline(db, db.get(Article, first), "tg", user_id=user, now=w.clock())
    db.commit()
    w.run(times=4)
    assert pub(db, first).status == "published" and w.tg_row(first) is None and w.tg_platform.calls == 0
    w.clock.advance(days=1)
    second = article(db, w.cid, slug="stoleshnitsa", title="Столешница: что учесть")
    w.run(times=4)
    assert w.tg_row(second).status == "published" and w.tg_platform.calls == 1


def test_preview_matches_the_sent_text(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    [before] = crosspost.for_article(db, db.get(Article, aid), w.clock())
    w.run(times=4)
    assert before["body"] == db.scalar(select(ArticleVariant.body))
    [after] = crosspost.for_article(db, db.get(Article, aid, populate_existing=True), w.clock())
    assert after["state"] == "published" and after["body"] == before["body"]


def test_restore_guard_blocks_nothing_in_the_card(sample, db):
    """Запрет после восстановления базы держит отправку, но снять анонс можно."""
    web, _, aid = sample
    restore_guard.hold(db, now(), window_from=T0)
    db.commit()
    assert decline(web, aid).status_code == 200


def test_broken_channel_is_named_and_decline_still_works(sample, db):
    web, client, aid = sample
    db.add(TgChannel(client_id=client.id, chat_id=CHAT, status="active"))
    db.commit()
    assert shown(web, aid)[0]["waits_channel"] is False
    db.execute(update(TgChannel).values(status="needs_action", reason="bot_removed"))
    db.commit()
    [a] = shown(web, aid)
    assert (a["state"], a["waits_channel"]) == ("planned", True)
    assert decline(web, aid).json()["announcements"][0]["waits_channel"] is False


def test_vk_is_shown_and_declined_separately(sample, db):
    """ВКонтакте по тому же правилу: готовый анонс ждет в ручном режиме и уйдет сам, снятие не трогает Telegram."""
    web, client, aid = sample
    consent(db, client.id, "vk:1", channel="vk", now=now() - timedelta(days=1))
    row(db, client, aid, channel="vk")
    db.add(VkChannelAccess(client_id=client.id, status="needs_action", group_id=1, token_enc=b"x"))
    db.commit()
    before = {a["channel"]: a for a in shown(web, aid)}
    assert {c: (a["state"], a["waits_channel"]) for c, a in before.items()} == {
        "tg": ("planned", False), "vk": ("planned", True)}
    after = {a["channel"]: a["state"] for a in decline(web, aid, "vk").json()["announcements"]}
    assert after == {"tg": "planned", "vk": "declined"}
    row(db, client, aid, channel="vk")  # тот же файл импортирован еще раз
    assert {a["channel"]: a["state"] for a in shown(web, aid)}["vk"] == "declined"
    assert db.scalar(select(Publication.id).where(Publication.channel == "vk")) is None


def test_vk_ready_text_of_an_old_article_is_left_to_a_person(sample, db):
    web, client, aid = sample
    user = consent(db, client.id, "vk:1", channel="vk", now=now() - timedelta(days=30))
    row(db, client, aid, channel="vk")
    db.execute(update(ArticleVariant).values(approved_sha256=ArticleVariant.content_sha256, approved_at=T0,
                                             approved_by=user))
    db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "site").values(
        status="published", url="https://kuhni.ru/kitchen/", published_at=now() - timedelta(days=8)))
    db.commit()
    assert "vk" not in {a["channel"] for a in shown(web, aid)}


def test_skipped_announcement_is_not_promised_again(sample, db):
    """Сервер уже не смог собрать анонс: в карточке не обещаем, даже если текст с тех пор стал годным."""
    web, client, aid = sample
    content.audit(db, client.id, "announce_skipped", role="system", object_id=aid, now=now(), channel="tg")
    db.commit()
    assert shown(web, aid)[0]["state"] == "no_text"


# ---------- вышедший анонс заново ----------


class Eraser:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def call(self, method, payload):
        self.calls.append((method, payload))
        return self.replies.pop(0) if self.replies else tp.Reply(tp.OK, result=True)


@pytest.fixture
def out(sample, db, monkeypatch):
    """Анонс вышел час назад в старом виде: текст собрал прежний код."""
    web, client, aid = sample
    db.execute(update(Article).where(Article.id == aid).values(
        status="approved", approved_sha256=Article.content_sha256, approved_at=T0))
    db.execute(update(Publication).where(Publication.article_id == aid).values(
        status="published", url="https://kuhni.ru/kitchen/", published_at=now() - timedelta(hours=1)))
    db.commit()
    assert crosspost.prepare(db, client.id, aid, "tg", now()) == "created"
    db.execute(update(ArticleVariant).values(body="Старый вид {{article_url}}"))
    db.execute(update(Publication).where(Publication.channel == "tg").values(
        status="published", external_id="7", url="https://t.me/kuhni/7", target=CHAT, attempts=1,
        attempt_started_at=now() - timedelta(hours=1), published_at=now() - timedelta(hours=1)))
    db.commit()
    eraser = Eraser()
    monkeypatch.setattr(articles_routes, "post_eraser", lambda: eraser)
    return web, client, aid, eraser


def repost(web, aid, channel="tg"):
    return web.post(f"{URL}/{aid}/announcements/{channel}/repost", headers=HEADERS)


def test_repost_deletes_the_old_post_and_queues_the_new_look(out, db):
    web, client, aid, eraser = out
    assert shown(web, aid)[0]["can_repost"] is True
    [a] = repost(web, aid).json()["announcements"]
    assert eraser.calls == [("deleteMessage", {"chat_id": CHAT, "message_id": 7})]
    assert (a["state"], a["url"], a["can_repost"]) == ("planned", None, False)
    assert "[Читать статью]({{article_url}})" in a["body"] and "Старый вид" not in a["body"]
    r = repost(web, aid)  # второе нажатие: уже в очереди, второй раз не удаляем
    assert (r.status_code, r.json(), len(eraser.calls)) == (409, {"error": "not_repostable"}, 1)
    assert "announce_reposted" in actions(db, client)


def test_post_with_old_price_is_not_erased(out, db):
    """Пост автора с прежней ценой публикатор не отправит: старый не удаляем, иначе канал остался бы без поста."""
    web, client, aid, eraser = out
    db.execute(update(ArticleVariant).values(origin="import", price_sha="0" * 64))
    db.commit()
    assert shown(web, aid)[0]["can_repost"] is False
    assert (repost(web, aid).status_code, eraser.calls) == (409, [])


def test_reposted_goes_out_once_despite_the_daily_limit(out, db):
    web, client, aid, _ = out
    other = content.import_article(db, client.id, content.ImportedArticle(
        slug="drugaya", title="Другая", html="<p>2</p>", content_sha256=sha("2"), merge_sha=MERGE,
        meta_description=DESC, body_md=BODY, variants=(variant("tg"),)), now=T0).article_id
    db.execute(update(Publication).where(Publication.article_id == other).values(  # сегодняшний анонс уже вышел
        status="published", attempt_started_at=now(), published_at=now()))
    db.commit()
    repost(web, aid)
    platform, clock = Platform(), FakeClock(now() + timedelta(seconds=1))
    worker = publisher(Source(tg=FakeChannel(platform, channel="tg", target=CHAT, auto=False)), clock,
                       page_ok=lambda url: True)
    db.execute(update(Client).values(channel_daily_limit=0, site_daily_limit=1))
    db.commit()
    worker.run_once()
    assert platform.calls == 0  # предел 0 останавливает канал и для замены
    db.execute(update(Client).values(channel_daily_limit=1))
    db.commit()
    for _ in range(3):
        worker.run_once()
        clock.advance(minutes=5)
    db.expire_all()
    assert platform.calls == 1 and pub(db, aid, "tg").status == "published"


@pytest.mark.parametrize("reply,status,error", [
    (tp.Reply(tp.REJECTED, code=400, description="Bad Request: message can't be deleted"), 409, "not_deletable"),
    (tp.Reply(tp.UNKNOWN_REPLY, reason="сбой"), 503, "repost_unsure"),
    (tp.Reply(tp.RETRY, reason="нет соединения"), 503, "network")])
def test_repost_keeps_everything_when_the_old_post_is_not_deleted(out, db, reply, status, error):
    web, _, aid, eraser = out
    eraser.replies = [reply]
    r = repost(web, aid)
    db.expire_all()
    p = pub(db, aid, "tg")
    assert (r.status_code, r.json()) == (status, {"error": error})
    assert (p.status, p.external_id) == ("published", "7")


def test_repost_after_the_post_is_already_gone_still_queues(out, db):
    web, _, aid, eraser = out
    eraser.replies = [tp.Reply(tp.REJECTED, code=400, description="Bad Request: message to delete not found")]
    assert repost(web, aid).json()["announcements"][0]["state"] == "planned"


@pytest.mark.parametrize("change", [
    lambda db: db.execute(update(Publication).where(Publication.channel == "tg").values(
        published_at=now() - timedelta(hours=47, minutes=1))),
    lambda db: db.execute(update(Publication).where(Publication.channel == "tg").values(target="-1009999999999")),
    lambda db: db.execute(update(ChannelAutopost).values(enabled=False)),
    lambda db: db.execute(update(Client).values(channel_daily_limit=0)),
    lambda db: db.execute(update(Client).values(publishing_paused_at=now())),
    lambda db: db.execute(update(Article).values(withdrawn_at=now())),
    lambda db: db.execute(update(Article).values(status="revision_requested")),
    lambda db: db.execute(update(Article).values(approved_sha256=sha("старая версия"))),
    lambda db: content.audit(db, db.scalar(select(Client.id)), content.PUBLISHED_FILE_REMOVED, role="system",
                             object_id=db.scalar(select(Article.id)), now=now()),
    lambda db: db.execute(update(Publication).where(Publication.channel == "site").values(status="failed")),
    lambda db: db.execute(update(Publication).where(Publication.channel == "tg").values(mode="manual")),
    lambda db: db.execute(text("UPDATE client SET status = 'suspended'")),
    lambda db: db.execute(update(Publication).where(Publication.channel == "site").values(url="https://chuzhoi.ru/a/")),
    lambda db: db.add(TgChannel(client_id=db.scalar(select(Client.id)), chat_id=CHAT, status="needs_action",
                                reason="bot_removed")),
    lambda db: restore_guard.hold(db, now(), window_from=T0)])
def test_nothing_is_deleted_when_the_new_post_would_not_go(out, db, change):
    web, _, aid, eraser = out
    restore_guard.check(db, now())
    change(db)
    db.commit()
    assert [a["can_repost"] for a in shown(web, aid)] == [False]
    assert repost(web, aid).status_code == 409 and eraser.calls == []


@pytest.mark.parametrize("left", [-5, 5])  # ночь и последние минуты дня: публикатор уже не успеет
def test_nothing_is_deleted_at_night(out, db, monkeypatch, left):
    web, _, aid, eraser = out
    monkeypatch.setattr(crosspost.publish_pace, "send_time", lambda at: at < now() + timedelta(minutes=left))
    r = repost(web, aid)
    assert (r.status_code, r.json(), eraser.calls) == (409, {"error": "night"}, [])


def test_only_the_owner_reposts(out, db):
    web, _, aid, eraser = out
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert repost(web, aid).status_code == 403 and eraser.calls == []


@pytest.mark.parametrize("again", [tp.Reply(tp.RETRY, reason="нет соединения", sent=False),
                                   tp.Reply(tp.RETRY, code=429, reason="лимит")])
def test_retry_after_an_unclear_answer_works_even_after_the_deadline(out, db, again):
    """Ответ потерялся, хотя Telegram пост удалил: через двое суток повтор все равно доводит дело до конца."""
    web, _, aid, eraser = out
    not_found = tp.Reply(tp.REJECTED, code=400, description="Bad Request: message to delete not found")
    eraser.replies = [tp.Reply(tp.UNKNOWN_REPLY, reason="сбой"), again, not_found]
    repost(web, aid)
    assert repost(web, aid).json() == {"error": "repost_unsure"}  # «пост на месте» здесь было бы неправдой
    db.execute(update(Publication).where(Publication.channel == "tg").values(published_at=now() - timedelta(days=3)))
    db.commit()
    assert shown(web, aid)[0]["can_repost"] is True
    assert repost(web, aid).status_code == 200


def test_refused_deletion_does_not_extend_the_deadline(out, db):
    web, _, aid, eraser = out
    eraser.replies = [tp.Reply(tp.REJECTED, code=400, description="Bad Request: message can't be deleted")]
    repost(web, aid)
    db.execute(update(Publication).where(Publication.channel == "tg").values(published_at=now() - timedelta(days=3)))
    db.commit()
    assert shown(web, aid)[0]["can_repost"] is False


@pytest.mark.parametrize("during", ["night", "pause"])
def test_deleted_post_is_queued_even_if_conditions_change_during_the_call(out, db, monkeypatch, during):
    web, _, aid, eraser = out

    class Slow(Eraser):
        def call(self, method, payload):
            if during == "night":
                monkeypatch.setattr(crosspost.publish_pace, "send_time", lambda at: False)
            else:
                db.execute(update(Client).values(publishing_paused_at=now()))
                db.commit()
            return super().call(method, payload)

    monkeypatch.setattr(articles_routes, "post_eraser", Slow)
    db.execute(update(Publication).values(page_checks=23))
    db.commit()
    assert repost(web, aid).status_code == 200
    db.expire_all()
    p = pub(db, aid, "tg")
    assert (p.status, p.page_checks) == ("pending", 0)


def test_another_post_in_the_row_is_not_touched(out, db, monkeypatch):
    """Пока ждали Telegram, строка уже говорит о другом посте: его не теряем."""
    web, _, aid, eraser = out

    class Slow(Eraser):
        def call(self, method, payload):
            db.execute(update(Publication).where(Publication.channel == "tg").values(external_id="8"))
            db.commit()
            return super().call(method, payload)

    monkeypatch.setattr(articles_routes, "post_eraser", Slow)
    assert repost(web, aid).status_code == 409
    db.expire_all()
    assert (pub(db, aid, "tg").status, pub(db, aid, "tg").external_id) == ("published", "8")


def test_ready_announcement_keeps_its_text_and_import_does_not_see_a_change(out, db):
    web, client, aid, _ = out
    ready = variant("tg")
    db.execute(update(ArticleVariant).values(origin="import", body=ready.body, content_sha256=ready.content_sha256,
                                             approved_sha256=ready.content_sha256))
    db.commit()
    assert repost(web, aid).json()["announcements"][0]["body"] == ready.body
    content.import_article(db, client.id, packet(variants=[ready]), now=now())
    db.commit()
    db.expire_all()
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert var.approved_sha256 == var.content_sha256 == ready.content_sha256


def test_nothing_is_deleted_without_paid_access(out, db, monkeypatch):
    web, _, aid, eraser = out
    monkeypatch.setattr(crosspost.work_access, "allows", lambda *a, **k: False)
    assert repost(web, aid).status_code == 409 and eraser.calls == []


def test_foreign_project_and_missing_bot(out, db, gw, monkeypatch):
    web, _, aid, eraser = out
    assert repost(web_user(gw, "2002", "petr"), aid).status_code == 404 and eraser.calls == []
    monkeypatch.setattr(articles_routes, "post_eraser", lambda: None)
    assert repost(web, aid).status_code == 503 and pub(db, aid, "tg").status == "published"


def test_unclear_answer_about_the_old_post_does_not_free_the_new_one(out, db):
    """Срок 47 часов снимает только неясный ответ о том же посте, что сейчас в строке."""
    web, _, aid, eraser = out
    eraser.replies = [tp.Reply(tp.UNKNOWN_REPLY, reason="сбой")]
    repost(web, aid)
    db.execute(update(Publication).where(Publication.channel == "tg").values(
        external_id="8", published_at=now() - timedelta(days=3)))
    db.commit()
    assert shown(web, aid)[0]["can_repost"] is False


def test_repost_lifts_the_limit_only_for_its_own_row(out, db):
    web, _, aid, _ = out
    repost(web, aid)
    db.expire_all()
    assert crosspost.reposted(db, pub(db, aid, "tg")) and not crosspost.reposted(db, pub(db, aid, "site"))


def test_second_press_waits_and_does_not_queue_the_post_again(out, db):
    """Оба удаления прошли, первое еще возвращает строку в очередь: второе ждет его и видит, что пост уже заменяют."""
    _, client, aid, _ = out
    cid = client.id
    db.commit()

    def again(s):
        art = s.get_one(Article, aid)
        return crosspost.requeue(s, art, "tg", "7", "Новый {{article_url}}", user_id=None, now=now())

    def press():
        with Session(bind=db.get_bind()) as s:
            done = again(s)
            s.commit()
            return done

    with ThreadPoolExecutor(1) as pool:
        content.lock_client(db, cid)
        two = pool.submit(press)
        until_waits(db, two)
        assert again(db)
        db.commit()
        assert two.result(timeout=20) is False


def test_repost_of_an_old_article_after_failures_goes_out(out, db):
    """Анонс согласован человеком, попытки начинаются заново: ни срок после статьи, ни старые сбои его не снимают."""
    web, _, aid, _ = out
    db.execute(update(Publication).where(Publication.channel == "tg").values(attempts=5))
    db.execute(update(Publication).where(Publication.channel == "site").values(published_at=now() - timedelta(days=30)))
    db.commit()
    assert repost(web, aid).status_code == 200
    db.expire_all()
    assert pub(db, aid, "tg").attempts == 0
    platform = Platform()
    publisher(Source(tg=FakeChannel(platform, channel="tg", target=CHAT, auto=False)),
              FakeClock(now() + timedelta(seconds=1)), page_ok=lambda url: True).run_once()
    db.expire_all()
    assert platform.calls == 1 and pub(db, aid, "tg").status == "published"


def test_other_channels_are_never_deleted(out, db):
    """Строка ВКонтакте с такими же данными: удаление этим ботом к ней не относится."""
    web, client, aid, eraser = out
    db.add(ChannelAutopost(client_id=client.id, channel="vk", enabled=True, target=CHAT, site_url="https://kuhni.ru",
                           since=T0))
    content.import_article(db, client.id, packet(variants=[variant("vk")]), now=now())
    db.execute(update(Publication).where(Publication.channel == "vk").values(
        mode="auto", status="published", external_id="7", url="https://vk.com/wall-1_7", target=CHAT,
        published_at=now()))
    db.commit()
    assert repost(web, aid, "vk").status_code == 409 and eraser.calls == []
