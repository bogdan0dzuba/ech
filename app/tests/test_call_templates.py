"""Подписи под именем и правило сети: каждый, каждый третий, каждый пятый пост (post_calls.py, signature_routes.py)."""
import uuid
from datetime import timedelta

import pytest
from notify_support import HEADERS
from sqlalchemy import func, select, text, update
from test_announce import BODY
from test_article_announcements_api import URL, actions, packet, sample, shown  # noqa: F401
from test_crosspost import CHAT, World, article
from test_publisher import T0, consent, pub, variant

from echo_api import telegram_publisher
from echo_api.models import Article, CallTemplate, ChannelAutopost, Client, Membership, PostCall, Publication, now
from echo_api.publishing import announce, content, crosspost, post_calls

SIGN = "/api/signatures"
BOT = "Вопросы можно задать в боте @kuhni_bot"
SITE = "Еще больше советов на kuhni.ru"


def save(web, name="Бот", text=BOT, every=1, channel="tg", row=None):
    return web.put(f"{SIGN}/{channel}", json={"id": row, "name": name, "text": text, "every": every}, headers=HEADERS)


def tg(answer):
    return next(c for c in answer.json()["channels"] if c["channel"] == "tg")


def rule(db, cid, text=BOT, every=1, channel="tg"):
    post_calls.put(db, cid, None, channel, text, user_id=None, now=T0, every=every)
    db.commit()


# ---------- правило: какой пост с подписью ----------


@pytest.mark.parametrize("every, signed", [(1, [1, 2, 3, 4, 5, 6]), (3, [3, 6]), (5, [5])])
def test_every_nth_published_post_is_signed(db, every, signed):
    w = World(db)
    w.allow()
    rule(db, w.cid, every=every)
    for n in range(6):
        article(db, w.cid, slug="s%d" % n, title="Как выбрать кухню, часть %d" % n, now=T0 + timedelta(minutes=n))
        w.run(3, hours=9)
    texts = [item.body for item in w.tg.items]
    assert len(texts) == 6 and [n for n, t in enumerate(texts, 1) if BOT in t] == signed


def test_retry_of_the_same_post_is_not_counted_twice(db):
    """Площадка временно отказала: пост ушел со второй попытки, а номер у него прежний."""
    w = World(db, script=["notsent"])
    w.allow()
    rule(db, w.cid, every=3)
    for n in range(3):
        article(db, w.cid, slug="s%d" % n, title="Как выбрать кухню, часть %d" % n, now=T0 + timedelta(minutes=n))
        w.run(4, hours=9)
    done = db.scalars(select(Publication).where(Publication.channel == "tg").order_by(Publication.published_at)).all()
    assert [p.status for p in done] == ["published"] * 3 and w.tg_platform.calls == 4
    assert [p.call_text or "" for p in done] == ["", "", BOT]


def posts(db, cid, n):
    ids = [content.import_article(db, cid, content.ImportedArticle(
        slug="s%d" % i, title="Часть %d" % i, html="<p>%d</p>" % i, content_sha256=("%d" % i) * 64, merge_sha="a" * 40,
        meta_description="", body_md=BODY, variants=(variant("tg"),)), now=now()).article_id for i in range(n)]
    db.commit()
    return ids


def sent(db, aid, status="published", number=None, **kw):
    done = {"url": "https://t.me/c/1", "published_at": now()} if status == "published" else {}
    db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "tg").values(
        status=status, post_number=number, **done, **kw))
    db.commit()


@pytest.mark.parametrize("zone", ["UTC", "Europe/Moscow", "Pacific/Kiritimati"])
def test_number_without_publication_date(sample, db, zone):  # noqa: F811
    """Без срока посты стоят после назначенного, даже когда в базе уже наступил следующий день (#2022)."""
    _, client, aid = sample
    cid = client.id
    first, second, scheduled = posts(db, cid, 3)
    db.execute(update(Article).where(Article.id == aid).values(status="rejected"))
    db.execute(update(Article).where(Article.id == first).values(created_at=T0))
    db.execute(update(Article).where(Article.id == second).values(created_at=T0 + timedelta(minutes=1)))
    db.execute(update(Article).where(Article.id == scheduled).values(publish_after=now() + timedelta(days=1)))
    db.execute(text("SELECT set_config('TimeZone', :zone, true)"), {"zone": zone})
    assert [post_calls.number(db, cid, i, "tg") for i in (scheduled, first, second)] == [1, 2, 3]


def test_number_stays_with_the_post_when_the_next_one_is_out(sample, db):  # noqa: F811
    """Третий пост ушел без ответа площадки, четвертый вышел: повтор третьего остается третьим, с подписью."""
    _, client, _ = sample
    a, b, c, d, e = posts(db, client.id, 5)
    for n, aid in enumerate((a, b, c, d), 1):
        sent(db, aid, number=n)
    sent(db, c, "pending", 3, maybe_posted=True, external_id=None, url=None, published_at=None)
    assert post_calls.number(db, client.id, c, "tg", sending=True) == post_calls.number(db, client.id, c, "tg") == 3
    sent(db, c, "pending", 3, maybe_posted=False)  # «Опубликовать заново»: пост удален и ждет отправки
    assert post_calls.number(db, client.id, c, "tg", sending=True) == 3
    assert post_calls.number(db, client.id, e, "tg", sending=True) == 5  # четвертый номер занят


def test_refused_post_gives_its_number_to_the_next(sample, db):  # noqa: F811
    _, client, _ = sample
    a, b, c, d = posts(db, client.id, 4)
    sent(db, a, number=1)
    sent(db, b, number=2)
    sent(db, c, "failed", 3)
    assert post_calls.number(db, client.id, d, "tg", sending=True) == 3
    sent(db, d, number=3)
    assert post_calls.number(db, client.id, c, "tg", sending=True) == 4  # третий уже есть


def test_post_waiting_for_a_retry_keeps_its_number(sample, db):  # noqa: F811
    """Площадка отказала разово: пост уйдет снова, его номер другой готовый пост не занимает."""
    _, client, _ = sample
    a, b, c = posts(db, client.id, 3)
    sent(db, a, number=1)
    sent(db, b, "pending", 2, attempts=1)
    assert post_calls.number(db, client.id, c, "tg", sending=True) == 3
    sent(db, c, number=3)
    assert post_calls.number(db, client.id, b, "tg", sending=True) == 2


def test_text_given_to_a_person_takes_a_number(sample, db):  # noqa: F811
    _, client, _ = sample
    a, b = posts(db, client.id, 2)
    sent(db, a, "pending", 1, mode="manual")
    assert post_calls.number(db, client.id, b, "tg", sending=True) == 2


def test_publisher_writes_the_number(db):
    w = World(db)
    w.allow()
    ids = []
    for n in range(2):
        ids.append(article(db, w.cid, slug="s%d" % n, title="Кухня, часть %d" % n, now=T0 + timedelta(minutes=n)))
        w.run(3, hours=9)
    assert [pub(db, i, "tg").post_number for i in ids] == [1, 2] and pub(db, ids[0], "site").post_number == 1


def test_articles_out_before_the_permission_are_not_counted(sample, db):  # noqa: F811
    web, client, aid = sample
    old = posts(db, client.id, 2)
    db.execute(update(Publication).where(Publication.article_id.in_(old), Publication.channel == "site").values(
        status="published", url="https://kuhni.ru/a/", published_at=now() - timedelta(hours=2)))
    db.commit()
    assert shown(web, aid)[0]["call"]["number"] == 3
    db.execute(update(ChannelAutopost).values(since=now() - timedelta(hours=1)))
    db.commit()
    assert shown(web, aid)[0]["call"]["number"] == 1


def test_failed_post_and_other_network_do_not_count(sample, db):  # noqa: F811
    web, client, aid = sample
    for n, (channel, status) in enumerate(
            [("tg", "published"), ("tg", "failed"), ("vk", "published"), ("tg", "unknown")]):
        row = content.import_article(db, client.id, content.ImportedArticle(
            slug="s%d" % n, title="Часть %d" % n, html="<p>%d</p>" % n, content_sha256=("%d" % n) * 64,
            merge_sha="a" * 40, meta_description="", body_md=BODY, variants=(variant(channel),)), now=now()).article_id
        done = {"url": "https://t.me/c/%d" % n, "published_at": now()} if status == "published" else {}
        assert db.execute(update(Publication).where(Publication.article_id == row, Publication.channel == channel)
                          .values(status=status, **done)).rowcount == 1
    db.commit()
    # вышел один и один мог выйти: это посты 1 и 2. Не принятый площадкой и пост другой сети не в счет
    assert post_calls.number(db, client.id, aid, "tg", sending=True) == 3


def test_number_in_the_card_follows_the_plan(sample, db):  # noqa: F811
    web, client, aid = sample
    rule(db, client.id, every=3)
    ids = []
    for n in range(3):
        ids.append(content.import_article(db, client.id, content.ImportedArticle(
            slug="s%d" % n, title="Часть %d" % n, html="<p>%d</p>" % n, content_sha256=("%d" % n) * 64,
            merge_sha="a" * 40, meta_description="", body_md=BODY, publish_after=now() + timedelta(days=3 - n)),
            now=T0).article_id)
    db.commit()
    calls = {i: shown(web, i)[0]["call"] for i in [aid, *ids]}
    assert [calls[i]["number"] for i in [*reversed(ids), aid]] == [1, 2, 3, 4]
    assert [calls[i]["text"] for i in [*reversed(ids), aid]] == ["", "", BOT, ""]
    assert calls[aid]["every"] == 3 and calls[aid]["common"] == BOT
    web.post(f"{URL}/{ids[2]}/announcements/tg/decline", headers=HEADERS)  # снятый пост места в счете не занимает
    assert shown(web, aid)[0]["call"]["number"] == 3 and shown(web, aid)[0]["call"]["text"] == BOT


def test_own_signature_and_skip_win_over_the_rule_until_returned(sample, db):  # noqa: F811
    web, client, aid = sample
    rule(db, client.id)

    def put(text="", **kw):
        return web.put(f"{URL}/{aid}/announcements/tg/call", json={"text": text, **kw}, headers=HEADERS).json()[
            "announcements"][0]["call"]

    assert (lambda c: (c["text"], c["own"]))(shown(web, aid)[0]["call"]) == (BOT, False)
    assert (lambda c: (c["text"], c["own"]))(put(SITE)) == (SITE, True)
    assert (lambda c: (c["text"], c["own"]))(put()) == ("", True)
    back = put(by_rule=True)
    assert (back["text"], back["own"], back["common"]) == (BOT, False, BOT)
    assert db.scalar(select(func.count()).select_from(PostCall)) == 1


def test_signature_is_put_after_the_text_and_only_once(db):
    w = World(db)
    w.allow()
    rule(db, w.cid)
    aid = article(db, w.cid)
    w.run(5)
    [item] = w.tg.items
    assert item.body.count(BOT) == 1 and item.body.index(BOT) > len(item.body) / 3
    assert pub(db, aid, "tg").call_text == BOT


# ---------- длина ----------


def test_place_for_the_signature_is_kept_even_if_the_number_moves(sample, db):  # noqa: F811
    """Сегодня по счету подписи у поста нет, а в день выхода номер может сдвинуться: место под нее уже оставлено."""
    web, client, aid = sample
    rule(db, client.id, every=5)
    assert post_calls.text_for(db, client.id, aid, "tg") == ""
    assert post_calls.longest_for(db, client.id, aid, "tg") == BOT
    art = db.get(content.Article, aid)
    seen, real = [], announce.build
    with pytest.MonkeyPatch.context() as m:
        m.setattr(announce, "build", lambda *a, **kw: seen.append((a, kw)) or real(*a, **kw))
        assert crosspost._draft(db, art, "tg")
    assert [kw["reserve"] for _, kw in seen] == [announce.text_size(BOT) + 2]


def test_size_counts_the_signature_and_a_long_post_has_its_own_limit(sample, db):  # noqa: F811
    web, client, aid = sample
    text = "а" * 500 + "\n\n[Читать статью]({{article_url}})"
    content.import_article(db, client.id, packet(variants=[variant("tg", text)]), now=T0)
    db.commit()
    assert shown(web, aid)[0]["size"] == {"now": 500 + 2 + 13, "max": announce.LIMITS["tg"]}
    rule(db, client.id)
    assert shown(web, aid)[0]["size"]["now"] == 500 + 2 + 13 + len(BOT) + 2
    db.execute(update(Client).where(Client.id == client.id).values(dzen_url="https://dzen.ru/kuhni"))
    db.commit()
    assert shown(web, aid)[0]["size"]["max"] == announce.LIMITS["tg"]  # канал в Дзене предела не меняет
    long = text.replace("\n\n", "\n\n" + "я" * 1000 + "\n\n", 1)
    content.import_article(db, client.id, packet(variants=[variant("tg", long)]), now=T0)
    db.commit()
    assert shown(web, aid)[0]["size"]["max"] == telegram_publisher.MAX_TEXT


# ---------- шаблоны ----------


def test_templates_are_kept_and_one_rule_is_active(sample, db):  # noqa: F811
    web, client, aid = sample
    assert tg(web.get(SIGN)) == {"channel": "tg", "on": True, "to_dzen": False, "templates": [], "rule": None}
    got = tg(save(web))
    [bot] = got["templates"]
    assert got["rule"] == {"text": BOT, "every": 1, "template": bot["id"]}
    assert (bot["name"], bot["text"]) == ("Бот", BOT)
    got = tg(save(web, "Сайт", SITE, 3))
    site = got["templates"][1]
    assert got["rule"] == {"text": SITE, "every": 3, "template": site["id"]}  # прежнее правило заменено
    assert tg(save(web, "Бот", BOT, 0, row=bot["id"]))["rule"]["template"] == site["id"]  # выключали не ту, что стоит
    got = tg(save(web, "Наш сайт", SITE, 0, row=site["id"]))
    assert got["rule"] is None and [t["name"] for t in got["templates"]] == ["Бот", "Наш сайт"]
    assert db.scalar(select(func.count()).select_from(CallTemplate)) == 2
    assert actions(db, client).count("call_template_saved") == 4
    assert BOT not in str(actions(db, client))


def test_changed_text_goes_to_the_next_posts(sample, db):  # noqa: F811
    web, client, aid = sample
    [bot] = tg(save(web))["templates"]
    save(web, "Бот", SITE, 1, row=bot["id"])
    assert shown(web, aid)[0]["call"]["text"] == SITE


def test_rule_written_in_a_post_can_be_named_and_switched_off(sample, db):  # noqa: F811
    """Призыв из решения 1924 имени не имеет: сохранили его под именем «только вручную», сам он больше не ставится."""
    web, client, aid = sample
    rule(db, client.id)
    assert tg(save(web, "Другая", SITE, 0))["rule"] is not None
    assert tg(save(web, "Бот", BOT, 0))["rule"] is None
    assert shown(web, aid)[0]["call"]["text"] == ""


def test_stop_and_delete(sample, db):  # noqa: F811
    web, client, aid = sample
    [bot] = tg(save(web))["templates"]
    assert tg(web.delete(f"{SIGN}/tg/rule", headers=HEADERS))["rule"] is None
    assert web.delete(f"{SIGN}/tg/rule", headers=HEADERS).status_code == 200  # повтор нажатия
    save(web, row=bot["id"])
    got = tg(web.delete(f"{SIGN}/tg/{bot['id']}", headers=HEADERS))
    assert got["rule"] is None and got["templates"] == []
    assert web.delete(f"{SIGN}/tg/{bot['id']}", headers=HEADERS).status_code == 404


@pytest.mark.parametrize("change, code", [
    ({"name": " "}, "template_name"), ({"name": "а" * 46}, "template_name"), ({"name": "а\x00б"}, "template_name"),
    ({"every": 2}, "call_every"), ({"every": -1}, "call_every"), ({"text": ""}, "call_empty"),
    ({"text": "Скидка 10% в боте @kuhni_bot"}, "call_sale"), ({"text": "Наш магазин ждет вас"}, "call_pitch"),
    ({"row": str(uuid.uuid4())}, "template_gone"), ({"row": "не номер"}, "template_gone"),
    ({"name": "бот"}, "template_twice")])
def test_bad_signature_changes_nothing(sample, db, change, code):  # noqa: F811
    web, client, aid = sample
    before = save(web).json()
    r = save(web, **{"name": "Другая", "text": SITE, **change})
    assert (r.status_code, r.json()) == (400, {"error": code})
    assert web.get(SIGN).json() == before


def test_number_of_signatures_is_limited(sample, db, monkeypatch):  # noqa: F811
    web, *_ = sample
    monkeypatch.setattr(post_calls, "MAX_TEMPLATES", 1)
    save(web)
    assert save(web, "Вторая").json() == {"error": "template_limit"}
    assert save(web, "вк", SITE, channel="vk").status_code == 200  # у каждой сети свои
    assert web.put(f"{SIGN}/max", json={"id": None, "name": "а", "text": SITE, "every": 1},
                   headers=HEADERS).status_code == 404


def test_only_the_owner_changes_signatures(sample, db):  # noqa: F811
    web, client, _ = sample
    [bot] = tg(save(web))["templates"]
    db.execute(update(Membership).where(Membership.client_id == client.id).values(role="member"))
    db.commit()
    assert web.get(SIGN).status_code == 200
    assert {save(web).status_code, web.delete(f"{SIGN}/tg/rule", headers=HEADERS).status_code,
            web.delete(f"{SIGN}/tg/{bot['id']}", headers=HEADERS).status_code} == {403}
    assert tg(web.get(SIGN))["rule"] is not None


def test_projects_do_not_share_signatures(sample, db):  # noqa: F811
    web, client, aid = sample
    alien = Client(name="Чужой", slug="alien")
    db.add(alien)
    db.flush()
    consent(db, alien.id, CHAT)
    row = post_calls.save_template(db, alien.id, "tg", None, "Чужая", SITE, 1, user_id=None, now=T0)
    db.commit()
    assert "Чужая" not in web.get(SIGN).text and tg(web.get(SIGN))["rule"] is None
    assert shown(web, aid)[0]["call"]["text"] == ""
    assert save(web, row=str(row.id)).json() == {"error": "template_gone"}
    assert web.delete(f"{SIGN}/tg/{row.id}", headers=HEADERS).status_code == 404
    save(web)
    web.delete(f"{SIGN}/tg/rule", headers=HEADERS)
    db.expire_all()
    assert post_calls.common(db, alien.id, "tg") == SITE and post_calls.templates(db, alien.id, "tg")[0].text == SITE
