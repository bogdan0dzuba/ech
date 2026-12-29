"""Новый вариант текста: применить или оставить прежний; реклама в просьбе (rewrite.py, rewrite_site.py)."""
import uuid
from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update
from test_article_announcements_api import URL, packet, shown
from test_crosspost import World, article
from test_draft_rewrite import (  # noqa: F401
    FACT,
    GOOD,
    HEADERS,
    MARK,
    PRICE,
    VK_GOOD,
    Chat,
    answer,
    approve,
    ask,
    rows,
    sample,
    var_of,
)
from test_publisher import T0, consent, variant
from test_rewrite_site import MD, SHORT, art_of, card, file, reply, site  # noqa: F401

from echo_api.models import AppUser, Article, ArticleVariant, AuditLog, DraftVersion, now
from echo_api.publishing import (
    content,
    crosspost,
    post_calls,
    restore_guard,
    rewrite,
    rewrite_site,
    service_publication,
)

BETTER = GOOD.replace("Где ошибаются", "Как не ошибиться")
BOT = "Вопросы можно задать в боте @kuhni_bot"


def keep(web, aid, sha, channel="tg"):
    return web.put(f"{URL}/{aid}/announcements/{channel}/keep", json={"sha": sha}, headers=HEADERS)


def new_file(**kw):
    return replace(packet(**kw), title="Как выбрать ручки", content_sha256="9" * 64)


def decide(web, aid, sha):
    return web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": sha}, headers=HEADERS)


def draft(web, aid):
    return shown(web, aid)[0]["draft"]


# ---------- пост ----------


def test_kept_post_goes_as_if_nothing_was_asked(sample, db):  # noqa: F811
    web, client, aid = sample
    before = shown(web, aid)[0]["body"]
    [a] = ask(web, aid, Chat()).json()["announcements"]
    assert a["body"] == GOOD and a["draft"]["offer"] == {"before": before}
    got = keep(web, aid, a["draft"]["sha"])
    assert got.status_code == 200, got.text
    [a] = got.json()["announcements"]
    assert a["body"] == before and a["draft"]["offer"] is None
    assert (a["draft"]["edited"], a["draft"]["approved"]) == (False, False)  # снова ничей: выйдет сам
    assert keep(web, aid, a["draft"]["sha"]).json() == {"error": "stale_version"}  # решать больше нечего
    assert db.scalar(select(AuditLog.action).order_by(AuditLog.id.desc()).limit(1)) == "draft_kept"


def test_new_version_does_not_go_out_until_decided_and_kept_one_does(db):
    """Пока клиент не решил, не выходит ни новый текст, ни прежний."""
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.run(1)
    art = db.get(Article, aid)
    before = rewrite._current(db, art, "tg")
    job = rewrite.Job(None, "tg", PRICE, [], 1, before, "", (), None, 900, 1, None, frozenset())
    row = DraftVersion(client_id=w.cid, article_id=aid, channel="tg", status="working", cost_kop=1,
                               day=w.clock().date(), ask="Короче", created_at=w.clock())
    db.add(row)
    db.flush()
    job = replace(job, version_id=row.id)
    assert rewrite.finish(db, art, job, rewrite.Outcome(GOOD, "", None, 1), user_id=None, now=w.clock()) is None
    db.commit()
    w.run(4)
    assert w.tg.items == []
    rewrite.keep(db, art, "tg", rewrite.variant(db, art, "tg").content_sha256, user_id=None, now=w.clock())
    db.commit()
    w.run(4)
    [item] = w.tg.items
    assert before.split("\n")[0] in item.body and "Где ошибаются" not in item.body


def test_several_asks_in_a_row_return_to_the_text_before_the_first(sample, db):  # noqa: F811
    web, client, aid = sample
    before = shown(web, aid)[0]["body"]
    ask(web, aid, Chat())
    [a] = ask(web, aid, Chat(answer(BETTER)), "Еще раз").json()["announcements"]
    assert a["body"] == BETTER and a["draft"]["offer"] == {"before": before}
    [a] = keep(web, aid, a["draft"]["sha"]).json()["announcements"]
    assert a["body"] == before


def test_applied_version_is_the_base_of_the_next_ask(sample, db):  # noqa: F811
    web, client, aid = sample
    ask(web, aid, Chat())
    assert approve(web, aid, draft(web, aid)["sha"]).json()["announcements"][0]["draft"]["offer"] is None
    [a] = ask(web, aid, Chat(answer(BETTER))).json()["announcements"]
    assert a["draft"]["offer"] == {"before": GOOD}
    [a] = keep(web, aid, a["draft"]["sha"]).json()["announcements"]
    assert a["body"] == GOOD and a["draft"]["approved"] is True


def test_text_that_waited_for_the_client_waits_after_keep(sample, db):  # noqa: F811
    web, client, aid = sample
    ask(web, aid, Chat())
    first = draft(web, aid)["versions"][0]["id"]
    web.put(f"{URL}/{aid}/announcements/tg/version", json={"id": first}, headers=HEADERS)  # выбрал, но не утвердил
    ask(web, aid, Chat(answer(BETTER)))
    [a] = keep(web, aid, draft(web, aid)["sha"]).json()["announcements"]
    assert a["draft"]["approved"] is False and a["draft"]["edited"] is True


def test_other_version_seen_on_the_screen_is_not_rejected(sample, db):  # noqa: F811
    web, client, aid = sample
    ask(web, aid, Chat())
    seen = draft(web, aid)["sha"]
    ask(web, aid, Chat(answer(BETTER)))
    r = keep(web, aid, seen)
    assert (r.status_code, r.json()) == (409, {"error": "stale_version"}) and shown(web, aid)[0]["body"] == BETTER


def test_invitation_of_a_rejected_version_leaves_with_it(sample, db):  # noqa: F811
    web, client, aid = sample
    invite = answer(GOOD, "Вопросы можно задать в боте КОНТАКТ1")
    [a] = ask(web, aid, Chat(invite), "Пригласи в бот @kuhni_bot").json()["announcements"]
    assert a["call"]["text"] == BOT
    [a] = keep(web, aid, a["draft"]["sha"]).json()["announcements"]
    assert a["call"]["text"] == "" and a["call"]["own"] is False
    # своя подпись, поставленная после просьбы, остается
    ask(web, aid, Chat(invite), "Пригласи в бот @kuhni_bot")
    web.put(f"{URL}/{aid}/announcements/tg/call", json={"text": "Советы на kuhni.ru"}, headers=HEADERS)
    [a] = keep(web, aid, draft(web, aid)["sha"]).json()["announcements"]
    assert a["call"]["text"] == "Советы на kuhni.ru"
    # и прежняя своя возвращается
    ask(web, aid, Chat(invite), "Пригласи в бот @kuhni_bot")
    assert shown(web, aid)[0]["call"]["text"] == BOT
    [a] = keep(web, aid, draft(web, aid)["sha"]).json()["announcements"]
    assert a["call"]["text"] == "Советы на kuhni.ru"


def test_only_this_post_changes(sample, db):  # noqa: F811
    web, client, aid = sample
    consent(db, client.id, "-200", channel="vk", now=T0)
    db.commit()
    before = {a["channel"]: (a["body"], a["call"]["text"]) for a in shown(web, aid)}
    page = card(web, aid)
    assert set(before) == {"tg", "vk"}
    ask(web, aid, Chat(answer(VK_GOOD)), channel="vk")
    after = {a["channel"]: (a["body"], a["call"]["text"]) for a in shown(web, aid)}
    assert after["tg"] == before["tg"] and after["vk"][0] == VK_GOOD
    assert card(web, aid)["content_sha256"] == page["content_sha256"] and card(web, aid)["status"] == page["status"]


def test_kept_post_follows_the_article_again(sample, db):  # noqa: F811
    """Клиент ничего не менял: пришел новый файл статьи, пост собран из него и клиента не ждет."""
    web, client, aid = sample
    ask(web, aid, Chat())
    keep(web, aid, draft(web, aid)["sha"])
    content.import_article(db, client.id, new_file(), now=T0)
    db.commit()
    [a] = shown(web, aid)
    assert "Как выбрать ручки" in a["body"] and a["draft"]["edited"] is False


@pytest.mark.parametrize("own", [False, True])
def test_new_file_during_the_offer_is_not_approved_by_keep(sample, db, own):  # noqa: F811
    """Файл статьи сменился, пока клиент решал: текст из прежней статьи нажатие не согласует."""
    web, client, aid = sample
    post = {"variants": [variant("tg", GOOD.replace("Где", "Там, где"))]} if own else {}
    if own:
        content.import_article(db, client.id, packet(**post), now=T0)
        db.commit()
    before = shown(web, aid)[0]["body"]
    ask(web, aid, Chat())
    content.import_article(db, client.id, new_file(**post), now=T0)
    db.commit()
    [a] = keep(web, aid, draft(web, aid)["sha"]).json()["announcements"]
    if own:  # пост автора сервер сам не соберет: ждет клиента
        assert a["body"] == before and (a["draft"]["edited"], a["draft"]["approved"]) == (True, False)
    else:
        assert "Как выбрать ручки" in a["body"] and a["draft"]["edited"] is False


def test_post_of_the_author_returns_as_it_was(sample, db):  # noqa: F811
    web, client, aid = sample
    content.import_article(db, client.id, packet(variants=[variant("tg", GOOD.replace("Где", "Там, где"))]), now=T0)
    db.commit()
    keys = ("origin", "body", "body_sha256", "content_sha256", "format", "price_sha", "edited_at", "approved_sha256")
    was = [getattr(var_of(db, aid), k) for k in keys]
    ask(web, aid, Chat())
    assert keep(web, aid, draft(web, aid)["sha"]).status_code == 200
    assert [getattr(var_of(db, aid), k) for k in keys] == was


@pytest.mark.parametrize("reset", ["cancel", "file"])
def test_applied_version_is_not_offered_again(sample, db, reset):  # noqa: F811
    """Согласие с примененным вариантом снято: прежний текст обратно не предлагаем, дальше сравниваем с нынешним."""
    web, client, aid = sample
    ask(web, aid, Chat())
    sha = draft(web, aid)["sha"]
    approve(web, aid, sha)
    if reset == "cancel":
        approve(web, aid, sha, False)
    else:
        content.import_article(db, client.id, new_file(), now=T0)
        db.commit()
    d = draft(web, aid)
    assert (d["offer"], d["edited"], d["approved"]) == (None, True, False)
    assert keep(web, aid, sha).status_code == 409
    [a] = ask(web, aid, Chat(answer(BETTER))).json()["announcements"]
    assert a["draft"]["offer"] == {"before": GOOD}
    [a] = keep(web, aid, a["draft"]["sha"]).json()["announcements"]
    assert a["body"] == GOOD and a["draft"]["approved"] is False


def test_signature_set_between_two_asks_stays(sample, db):  # noqa: F811
    web, client, aid = sample
    invite = answer(GOOD, "Вопросы можно задать в боте КОНТАКТ1")
    ask(web, aid, Chat(), "Короче")
    web.put(f"{URL}/{aid}/announcements/tg/call", json={"text": "Советы на kuhni.ru"}, headers=HEADERS)
    ask(web, aid, Chat(answer(BETTER, "Вопросы можно задать в боте КОНТАКТ1")), "Пригласи в бот @kuhni_bot")
    assert shown(web, aid)[0]["call"]["text"] == BOT and invite
    [a] = keep(web, aid, draft(web, aid)["sha"]).json()["announcements"]
    assert (a["call"]["text"], a["call"]["own"]) == ("Советы на kuhni.ru", True)


# ---------- статья ----------


def test_kept_article_is_the_same_file_and_goes_out(site, db):  # noqa: F811
    web, client, aid = site
    was = art_of(db, aid)
    sha, html, price = was.content_sha256, was.html, was.price_sha
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    offer = got["site_draft"]["offer"]
    assert offer["title"] == was.title != got["title"] and offer["blocks"][0] == {"type": "h2", "text": "Как мерить"}
    r = keep(web, aid, got["site_draft"]["sha"], "site")
    assert r.status_code == 200, r.text
    art = art_of(db, aid)
    assert (art.content_sha256, art.source_sha256, art.html, art.price_sha) == (sha, None, html, price)
    assert r.json()["site_draft"]["offer"] is None and r.json()["site_draft"]["edited"] is False
    content.import_article(db, client.id, file(), now=T0)  # тот же файл еще раз: ничего нового
    db.commit()
    assert art_of(db, aid).content_sha256 == sha


def test_approval_given_before_the_ask_comes_back_with_the_text(site, db):  # noqa: F811
    web, client, aid = site
    sha = art_of(db, aid).content_sha256
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": sha}, headers=HEADERS)
    assert r.status_code == 200
    was = (art_of(db, aid).approved_at, art_of(db, aid).approved_by)
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    assert got["status"] == "in_review"
    keep(web, aid, got["site_draft"]["sha"], "site")
    art = art_of(db, aid)
    assert (art.status, art.approved_sha256, art.approved_at, art.approved_by) == ("approved", sha, *was)


@pytest.mark.parametrize("auto", [True, False])
def test_article_the_system_would_accept_is_approved_by_the_click(site, db, monkeypatch, auto):  # noqa: F811
    web, client, aid = site
    monkeypatch.setattr(service_publication, "automatic_ids", lambda *a: {aid} if auto else set())
    monkeypatch.setattr(service_publication, "releases", lambda *a: True)
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    assert got["status"] == "in_review"
    keep(web, aid, got["site_draft"]["sha"], "site")
    assert art_of(db, aid).status == ("approved" if auto else "in_review")


@pytest.mark.parametrize("change", ["off", "restored", "client_joined", "prices"])
def test_keep_is_not_a_consent_when_things_changed(site, db, monkeypatch, change):  # noqa: F811
    """Пока вариант ждал, режим выключили, базу восстановили, вошел клиент или сменились цены: «Оставить текущий»
    возвращает текст, а статья ждет решения."""
    web, client, aid = site
    monkeypatch.setattr(service_publication, "automatic_ids", lambda *a: {aid})
    monkeypatch.setattr(service_publication, "releases", lambda *a: change != "off")
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    if change == "restored":
        content.audit(db, client.id, restore_guard.CLIENT_DECIDES, role="system", object_id=aid, now=T0)
        db.commit()
    if change == "client_joined":
        monkeypatch.setattr(rewrite_site.client_seat, "joined", lambda *a: (None, SimpleNamespace(id=uuid.uuid4())))
    if change == "prices":
        monkeypatch.setattr(rewrite_site.prices, "changed", lambda *a: True)
    r = keep(web, aid, got["site_draft"]["sha"], "site")
    assert r.status_code == 200, r.text
    art = art_of(db, aid)
    assert (art.status, art.approved_sha256, art.body_md) == ("in_review", None, MD.strip())


@pytest.mark.parametrize("change", ["restored", "client_joined", "prices", None])
@pytest.mark.parametrize("by_person", [True, False])
def test_approved_article_returns_approved_only_when_nothing_changed(site, db, monkeypatch, by_person, change):  # noqa: F811
    """Прежнее согласие человека или системы: решать стал другой, базу восстановили, цены сменились, значит ждет."""
    web, client, aid = site
    who = db.scalar(select(AppUser.id).limit(1)) if by_person else None
    db.execute(update(Article).values(status="approved", approved_sha256=Article.content_sha256, approved_at=T0,
                                      approved_by=who))
    db.commit()
    monkeypatch.setattr(service_publication, "enabled", lambda *a: True)
    monkeypatch.setattr(service_publication, "authorized", lambda *a: True)
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    if change == "restored":
        content.audit(db, client.id, restore_guard.CLIENT_DECIDES, role="system", object_id=aid, now=T0)
        db.commit()
    if change == "client_joined":
        monkeypatch.setattr(rewrite_site.client_seat, "joined", lambda *a: (None, SimpleNamespace(id=uuid.uuid4())))
    if change == "prices":
        monkeypatch.setattr(rewrite_site.prices, "changed", lambda *a: True)
    assert keep(web, aid, got["site_draft"]["sha"], "site").status_code == 200
    art = art_of(db, aid)
    assert (art.status, art.approved_by) == (("approved", who) if change is None else ("in_review", None))
    assert art.body_md == MD.strip()


@pytest.mark.parametrize("on", [True, False])
def test_acceptance_of_the_system_returns_only_while_the_mode_is_on(site, db, monkeypatch, on):  # noqa: F811
    web, client, aid = site
    db.execute(update(Article).values(status="approved", approved_sha256=Article.content_sha256, approved_at=T0))
    db.commit()
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    monkeypatch.setattr(service_publication, "enabled", lambda *a: on)
    monkeypatch.setattr(service_publication, "authorized", lambda *a: True)
    keep(web, aid, got["site_draft"]["sha"], "site")
    art = art_of(db, aid)
    assert (art.status, art.approved_by) == ("approved" if on else "in_review", None)
    if not on:  # не застряла: клиент может утвердить
        assert decide(web, aid, art.content_sha256).status_code == 200


def test_applied_article_is_not_offered_again(site, db):  # noqa: F811
    web, client, aid = site
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    assert decide(web, aid, got["content_sha256"]).status_code == 200
    db.execute(update(Article).values(status="in_review", approved_sha256=None))  # согласие сняло другое событие
    db.commit()
    assert card(web, aid)["site_draft"]["offer"] is None


def test_article_with_a_new_file_waits_for_the_client_after_keep(site, db):  # noqa: F811
    web, client, aid = site
    sha = art_of(db, aid).content_sha256
    web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": sha}, headers=HEADERS)
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    db.execute(update(Article).values(source_sha256="f" * 64))  # файл в репозитории сменился, пока клиент решал
    db.commit()
    keep(web, aid, got["site_draft"]["sha"], "site")
    art = art_of(db, aid)
    assert art.status == "in_review" and art.approved_sha256 is None and art.body_md == MD.strip()
    assert art.source_sha256 == "f" * 64 != art.content_sha256


def test_posts_stay_when_the_article_is_rewritten_and_kept(site, db):  # noqa: F811
    web, client, aid = site
    before = shown(web, aid)[0]["body"]
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    assert got["announcements"][0]["body"] == before
    assert keep(web, aid, got["site_draft"]["sha"], "site").json()["announcements"][0]["body"] == before


@pytest.mark.parametrize("change", ["channel", "off_and_on", "restored", "prices", None])
def test_approved_post_returns_approved_only_when_nothing_changed(sample, db, monkeypatch, change):  # noqa: F811
    """Согласие на свой пост дано этому каналу, этим ценам и этой базе: сменилось что-то, прежний текст ждет."""
    web, client, aid = sample
    ask(web, aid, Chat())
    approve(web, aid, draft(web, aid)["sha"])
    ask(web, aid, Chat(answer(BETTER)))
    if change == "channel":
        consent(db, client.id, "-100777", now=now())
    if change == "off_and_on":
        crosspost.revoke(db, client.id, "tg", user_id=None, now=now())
        consent(db, client.id, "-100123", now=now())
    if change == "restored":
        content.audit(db, client.id, restore_guard.CLIENT_DECIDES, role="system", object_id=aid, now=now())
    if change == "prices":
        monkeypatch.setattr(rewrite.prices, "changed", lambda *a: True)
    db.commit()
    assert keep(web, aid, draft(web, aid)["sha"]).status_code == 200
    var = var_of(db, aid)
    assert var.body == GOOD and (var.approved_sha256 == var.content_sha256) is (change is None)


def test_consent_given_after_the_restore_stays(sample, db):  # noqa: F811
    """Базу восстановили давно, пост клиент согласовал уже после этого: «Оставить текущий» лишнего нажатия не просит."""
    web, client, aid = sample
    content.audit(db, client.id, restore_guard.CLIENT_DECIDES, role="system", object_id=aid, now=now())
    db.commit()
    ask(web, aid, Chat())
    approve(web, aid, draft(web, aid)["sha"])
    ask(web, aid, Chat(answer(BETTER)))
    assert keep(web, aid, draft(web, aid)["sha"]).status_code == 200
    var = var_of(db, aid)
    assert var.body == GOOD and var.approved_sha256 == var.content_sha256


@pytest.mark.parametrize("restored", [True, False])
def test_article_approved_after_the_restore_stays_approved(site, db, restored):  # noqa: F811
    web, client, aid = site
    if restored:
        content.audit(db, client.id, restore_guard.CLIENT_DECIDES, role="system", object_id=aid, now=now())
        db.commit()
    assert decide(web, aid, art_of(db, aid).content_sha256).status_code == 200
    got = ask(web, aid, Chat(SHORT), channel="site").json()
    keep(web, aid, got["site_draft"]["sha"], "site")
    assert art_of(db, aid).status == "approved"


@pytest.mark.parametrize("change", ["off_and_on", None])
def test_agreed_author_post_keeps_its_approval(sample, db, change):  # noqa: F811
    """Пост автора клиент утвердил, не меняя: после «Оставить текущий» он снова утвержден, если канал не трогали."""
    web, client, aid = sample
    content.import_article(db, client.id, packet(variants=[variant("tg", GOOD.replace("Где", "Там, где"))]), now=T0)
    db.execute(update(ArticleVariant).values(approved_sha256=ArticleVariant.content_sha256, approved_at=now()))
    db.commit()
    ask(web, aid, Chat())
    if change:
        crosspost.revoke(db, client.id, "tg", user_id=None, now=now())
        consent(db, client.id, "-100123", now=now())
        db.commit()
    assert keep(web, aid, draft(web, aid)["sha"]).status_code == 200
    var = var_of(db, aid)
    assert var.edited_at is None and (var.approved_sha256 == var.content_sha256) is (change is None)


# ---------- реклама в просьбе ----------


@pytest.mark.parametrize("channel, text, refused", [
    ("tg", "Прорекламируй нас", True), ("tg", "Поменьше рекламы", False),
    ("tg", "Сделай продающий пост", True), ("tg", "Напиши, что у нас скидка 20%", True),
    ("tg", "Добавь призыв: закажите кухню", True),
    ("threads", "Расскажи про наши услуги", True), ("threads", "Прорекламируй нас: купите сейчас", True),
    ("tg", "Сделай рекламу", True), ("tg", "Сделай короче и живее", False), ("tg", "Убери рекламу", False),
    ("tg", "Без скидок и акций, только польза", False), ("tg", "Не надо продажного тона", False),
    ("tg", "Сделай менее рекламным", False), ("tg", "Слишком рекламно, перепиши спокойнее", False),
    ("tg", "Текст звучит как реклама, исправь", False), ("tg", "Смягчи продающий тон", False),
    ("tg", "Сократи и убери слово «акция»", False), ("threads", "Похоже на рекламу, нужна польза", False),
    ("tg", "Сделай не менее продающим", True), ("tg", "Не только польза, но и скидка", True),
    ("tg", "Убери воду и добавь скидку", True), ("tg", "Без воды, но со скидкой", True),
    ("tg", "Не забудь про скидку", True),
    ("tg", "Слишком скучно, сделай продающим", True), ("tg", "Меньше воды, больше рекламы", True),
    ("tg", "Cкидка на все", True), ("tg", "Не стесняйся, напиши про скидки", True),
    ("tg", "Предложи купить кухню", True),
    ("tg", "Позови в магазин", True), ("tg", "Напиши, что дарим мойку", True),
    ("tg", "Пригласи в бота @kuhni_bot", False),
    ("vk", "Расскажи про наши услуги", False), ("vk", "Добавь скидку 20%", False), ("site", "Добавь скидку", False)])
def test_ad_in_the_ask(channel, text, refused):
    assert rewrite.ask_ads(channel, text)[1] is refused


def test_vk_names_the_words_it_will_not_write():
    assert rewrite.ask_ads("vk", "Добавь скидку 20% и призыв «закажите»") == (["скидку", "закажите"], False)


def test_topic_of_the_article_is_not_an_ad():
    assert rewrite.ask_ads("tg", "Подробнее про скидки", "Как магазину считать скидки и не уйти в минус")[1] is False


def test_ad_is_refused_before_paying(sample, db):  # noqa: F811
    web, client, aid = sample
    before, chat = shown(web, aid), Chat()
    r = ask(web, aid, chat, "Сделай продающий пост со скидкой")
    assert (r.status_code, r.json()) == (400, {"error": "ask_ad"})
    assert chat.asked == [] and rows(db) == [] and shown(web, aid) == before


def test_ask_check_is_free_and_says_the_words(sample, db):  # noqa: F811
    web, client, aid = sample

    def check(text, channel="tg", article=aid):
        return web.post(f"{URL}/{article}/announcements/{channel}/ask-check", json={"ask": text}, headers=HEADERS)

    assert check("Сделай продающий пост").json() == {"words": ["продающий"], "refused": True}
    assert check("Короче").json() == {"words": [], "refused": False}
    assert check("Добавь скидку", "vk").json() == {"words": ["скидку"], "refused": False}
    assert check("Короче", "ok").status_code == 404 and rows(db) == []


# ---------- длина ----------


def test_new_text_leaves_room_for_the_signature(sample, db):  # noqa: F811
    """Пост без подписи поместился бы, а с ней нет: нейросети назван меньший предел, длинный ответ исправляется."""
    web, client, aid = sample
    sign = "Вопросы " + "можно задать " * 14
    post_calls.put(db, client.id, None, "tg", sign.strip(), user_id=None, now=now(), every=5)
    db.commit()
    long = "**Где ошибаются с высотой шкафов**\n\n" + (FACT * 9).strip() + "\n\n[Читать статью](" + MARK + ")"
    chat = Chat(answer(long), answer())
    got = ask(web, aid, chat, "Подробнее")
    assert got.status_code == 200 and len(chat.asked) == 2
    limit = shown(web, aid)[0]["size"]["max"]
    assert rewrite.post_len(long) < limit < rewrite.post_len(long) + len(sign)
    assert "Пост слишком длинный: %d знаков" % rewrite.post_len(long) in chat.asked[1][-1]["content"]
    [a] = got.json()["announcements"]
    assert a["size"]["now"] <= a["size"]["max"]
