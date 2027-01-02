"""Клиент переделывает черновик поста (publishing/rewrite.py, ai_gateway.py): пределы, проверка ответа, удержание."""
import json
import re
import uuid
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from helpers import sign_in
from notify_support import HEADERS, client_of
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_announce import BODY
from test_article_announcements_api import URL, packet, shown
from test_client_invites import boss, box  # noqa: F401
from test_client_seat import hire, listed, olga, pair  # noqa: F401
from test_crosspost import CHAT, World, article
from test_publisher import T0, consent, variant

from echo_api import ai_gateway, ai_keys, articles_routes, brief, labels, telegram_publisher
from echo_api.ai_probe_live import _bad
from echo_api.ai_providers import AccessRefused, NotSent, Retryable, SentNoAnswer
from echo_api.main import app
from echo_api.models import (
    AppUser,
    Article,
    ArticleVariant,
    AuditLog,
    Brief,
    Client,
    DraftVersion,
    Membership,
    PostCall,
    Publication,
    Site,
    now,
)
from echo_api.publishing import content, crosspost, marker, prices, promo, rewrite, vk_channel

MARK = "{{article_url}}"
KEY = "sk-" + "test" * 8  # не настоящий ключ
PRICE = ai_gateway.Price("anthropic/claude-sonnet-5.5", 0.0002, 0.001)
FACT = "Высоту верхних шкафов считают от столешницы, а не от пола. Проверьте это до заказа техники. "
GOOD = "**Где ошибаются с высотой шкафов**\n\n" + (FACT * 3).strip() + "\n\n[Читать статью](" + MARK + ")"
VK_GOOD = "Где ошибаются с высотой шкафов\n\n" + (FACT * 3).strip() + "\n\nЧитать статью: " + MARK


def answer(post=GOOD, invite=""):
    return json.dumps({"post": post, "invite": invite}, ensure_ascii=False)


class Chat:
    """Поддельная нейросеть: ответы по порядку, последний повторяется. Исключение поднимается."""

    def __init__(self, *script, cost=300):
        self.script, self.cost, self.asked = list(script) or [answer()], cost, []

    def __call__(self, key, price, messages, max_tokens):
        self.asked.append(messages)
        got = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(got, Exception):
            raise got
        return ai_gateway.Reply(got, self.cost)


@pytest.fixture
def sample(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    admin = db.scalar(select(AppUser).limit(1))
    ai_keys.create(db, admin, "RouterAI", ai_gateway.BASE_URL, "", KEY, False)
    rewrite.switch(db, admin, True, now())
    db.add(Site(client_id=client.id, url="https://kuhni.ru"))
    aid = content.import_article(db, client.id, packet(), now=T0).article_id
    consent(db, client.id, CHAT, now=now() - timedelta(days=1))
    db.commit()
    app.dependency_overrides[articles_routes.ai_price] = lambda: lambda key: PRICE
    yield web, client, aid
    app.dependency_overrides.pop(articles_routes.ai_price, None)
    app.dependency_overrides.pop(articles_routes.ai_chat, None)


def ask(web, aid, chat, text="Сделайте короче", channel="tg"):
    app.dependency_overrides[articles_routes.ai_chat] = lambda: chat
    return web.post(f"{URL}/{aid}/announcements/{channel}/rewrite", json={"ask": text}, headers=HEADERS)


def approve(web, aid, sha, on=True, channel="tg"):
    return web.put(f"{URL}/{aid}/announcements/{channel}/approve", json={"sha": sha, "on": on}, headers=HEADERS)


def var_of(db, aid, channel="tg"):
    db.expire_all()
    return db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid, ArticleVariant.channel == channel))


def rows(db, status=None):
    db.expire_all()
    return db.scalars(select(DraftVersion).where(DraftVersion.status == status if status else True)
                      .order_by(DraftVersion.created_at)).all()


def test_ask_hides_addresses_but_not_a_forgotten_space():
    assert rewrite.clean_ask("Сделайте короче.Добавьте сайт окна.рф, бота @kuhni_bot и t.me/x.") == (
        "Сделайте короче. Добавьте сайт КОНТАКТ1, бота КОНТАКТ3 и КОНТАКТ2.", ["окна.рф", "t.me/x", "@kuhni_bot"])


# ---------- путь клиента ----------


def test_new_version_waits_for_approval_and_old_one_can_be_returned(sample, db):
    web, client, aid = sample
    before = shown(web, aid)[0]
    assert before["draft"] == {"sha": None, "edited": False, "approved": False, "can_rewrite": True, "left": 30,
                               "busy": False, "offer": None, "versions": []}
    got = ask(web, aid, Chat())
    assert got.status_code == 200, got.text
    [a] = got.json()["announcements"]
    assert a["body"] == GOOD and a["state"] == "planned"
    d = a["draft"]
    assert (d["edited"], d["approved"], d["left"]) == (True, False, 29)
    assert [(v["ask"], v["current"]) for v in d["versions"]] == [("", False), ("Сделайте короче", True)]
    assert approve(web, aid, "0" * 64).json() == {"error": "stale_version"}
    [a] = approve(web, aid, d["sha"]).json()["announcements"]
    assert a["draft"]["approved"] is True
    back = web.put(f"{URL}/{aid}/announcements/tg/version", json={"id": d["versions"][0]["id"]}, headers=HEADERS)
    [a] = back.json()["announcements"]
    assert a["body"] == before["body"] and a["draft"]["approved"] is False  # другой текст: прежнее согласие не для него
    assert [v["current"] for v in a["draft"]["versions"]] == [True, False]
    [a] = approve(web, aid, a["draft"]["sha"]).json()["announcements"]
    [a] = approve(web, aid, a["draft"]["sha"], on=False).json()["announcements"]
    assert a["draft"]["approved"] is False


def world(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    return w, aid


def edited(db, w, aid, body=GOOD, channel="tg"):
    rewrite._put(db, db.get(Article, aid), channel, body, w.clock())
    db.commit()


@pytest.mark.parametrize("days", [0, 9])
def test_edited_post_goes_only_after_approval_even_late(db, days):
    """Главное: без «Утвердить» пост не уходит, а срок анонса, пока клиент думал, не мешает."""
    w, aid = world(db)
    edited(db, w, aid)
    w.run(times=3)
    if days:
        w.clock.advance(days=days)
        w.run(times=3)
    assert w.tg_row(aid).status == "pending" and w.tg_platform.posts == []
    art = db.get(Article, aid)
    [item] = [a for a in crosspost.for_article(db, art, w.clock()) if a["channel"] == "tg"]
    assert item["state"] == "planned"
    rewrite.approve(db, art, "tg", var_of(db, aid).content_sha256, True, user_id=w.allow(), now=w.clock())
    db.commit()
    w.run(times=3)
    assert w.tg_row(aid).status == "published"


def test_untouched_post_still_goes_by_itself(db):
    w, aid = world(db)
    w.run(times=3)
    assert w.tg_row(aid).status == "published"


def test_new_import_keeps_the_text_of_the_client(sample, db):
    web, client, aid = sample
    sha = ask(web, aid, Chat()).json()["announcements"][0]["draft"]["sha"]
    approve(web, aid, sha)
    content.import_article(db, client.id, packet(variants=[variant("tg")]), now=T0)  # пришел готовый пост автора
    db.commit()
    v = var_of(db, aid)
    assert v.body == GOOD and v.approved_sha256 == sha
    content.import_article(db, client.id, packet(html="<p>Новая</p>", variants=[variant("tg")]), now=T0)
    db.commit()
    v = var_of(db, aid)
    assert v.body == GOOD and v.approved_sha256 is None  # статья сменилась: пусть клиент посмотрит снова


def test_vk_post_is_returned_to_the_publisher_only_after_approval(sample, db):
    web, client, aid = sample
    consent(db, client.id, "vk:1", channel="vk", now=now() - timedelta(days=1))
    content.import_article(db, client.id, packet(variants=[variant("vk")]), now=T0)
    db.commit()
    got = ask(web, aid, Chat(answer(VK_GOOD)), channel="vk")
    assert got.status_code == 200, got.text
    a = next(a for a in got.json()["announcements"] if a["channel"] == "vk")
    db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "site").values(
        status="published", url="https://kuhni.ru/kitchen/", published_at=now()))
    db.commit()
    db.execute(update(Article).values(status="approved", approved_sha256=Article.content_sha256))
    db.commit()
    ref = (client.id, aid, "vk")
    assert ref not in crosspost.candidates(db, now())  # ждет «Утвердить»
    assert approve(web, aid, a["draft"]["sha"], channel="vk").status_code == 200
    late = now() + timedelta(days=30)  # стояла пауза: срок анонса для согласия клиента не важен
    assert ref in crosspost.candidates(db, late)
    assert crosspost.prepare(db, *ref, late) == "approved"
    db.commit()
    db.expire_all()
    assert db.scalar(select(Publication.mode).where(Publication.channel == "vk")) == "auto"
    assert var_of(db, aid, "vk").approved_by is not None


def test_old_text_does_not_leave_while_the_new_one_is_written(db):
    w, aid = world(db)
    row = DraftVersion(client_id=w.cid, article_id=aid, channel="tg", status="working", cost_kop=1, day=now().date(),
                       created_at=w.clock() + timedelta(minutes=20))
    db.add(row)
    db.commit()
    w.run(times=4)
    assert w.site.calls == 1 and w.tg_platform.calls == 0
    row.status = "failed"
    db.commit()
    w.run(times=3)
    assert w.tg_platform.calls == 1  # переделать не вышло: пост выходит как раньше


def test_approval_ends_with_the_channel(db):
    """Выключили канал: согласие было для него, в новый или включенный снова пост сам не уйдет."""
    w, aid = world(db)
    edited(db, w, aid)
    user = w.allow()
    rewrite.approve(db, db.get(Article, aid), "tg", var_of(db, aid).content_sha256, True, user_id=user, now=w.clock())
    crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
    db.commit()
    w.allow()
    w.run(times=4)
    assert w.tg_platform.calls == 0 and var_of(db, aid).approved_sha256 is None


def test_old_price_stays_old_after_a_rewrite(db):
    w, aid = world(db)
    brief = Brief(client_id=w.cid, data={"price_note": "Замер 5 000 руб."})
    db.add(brief)
    db.commit()
    edited(db, w, aid, GOOD + " Замер 5 000 руб.")
    brief.data = {"price_note": "Замер 7 000 руб."}
    db.commit()
    assert prices.changed(db, var_of(db, aid))
    edited(db, w, aid, "Короче. " + GOOD + " Замер 5 000 руб.")
    assert prices.changed(db, var_of(db, aid))
    edited(db, w, aid, GOOD)
    assert not prices.changed(db, var_of(db, aid))


def test_client_in_the_cabinet_of_a_manager_edits_and_approves(pair, db):  # noqa: F811
    staff, shop = pair
    aid = article(db, staff.cid)
    rewrite._put(db, db.get(Article, aid), "tg", GOOD, now())
    db.commit()
    shop.headers["X-Echo-Project"] = str(staff.cid)
    sha = var_of(db, aid).content_sha256
    # канал не подключен: до правила о посте доходит, а доступ есть у обоих
    assert approve(shop, aid, sha).json() == approve(staff, aid, sha).json() == {"error": "not_decidable"}
    db.execute(update(Membership).where(Membership.client_id == staff.cid, Membership.role == "owner").values(
        role="member"))
    db.commit()
    assert approve(staff, aid, sha).json() == {"error": "owner_only"}


# ---------- приглашение в бота ----------


def test_invite_becomes_the_call_and_the_contact_never_leaves(sample, db):
    web, client, aid = sample
    chat = Chat(answer(invite="Вопросы можно задать в боте КОНТАКТ1"))
    got = ask(web, aid, chat, "В конце пригласите написать нам в бота @ventprom_help.")
    [a] = got.json()["announcements"]
    assert a["call"]["text"] == "Вопросы можно задать в боте @ventprom_help"
    assert a["draft"]["versions"][-1]["note"] is None
    assert "ventprom" not in json.dumps(chat.asked, ensure_ascii=False) and "ventprom" not in var_of(db, aid).body


@pytest.mark.parametrize("invite,note", [("Скидка в боте КОНТАКТ1", "call_sale"), ("Пишите в КОНТАКТ7", "call_link")])
def test_bad_invite_is_named_and_the_text_stays(sample, db, invite, note):
    web, _, aid = sample
    [a] = ask(web, aid, Chat(answer(invite=invite)), "Пригласите в t.me/kuhni_bot").json()["announcements"]
    assert a["body"] == GOOD and a["draft"]["versions"][-1]["note"] == note
    assert db.scalar(select(func.count()).select_from(PostCall)) == 0


@pytest.mark.parametrize("invite", [
    "Напишите ЛИЧНОЕ1 в бот КОНТАКТ1", "Мы на ЛИЧНОЕ2, вопросы в КОНТАКТ1", "Спросите Ивана Петрова в боте КОНТАКТ1",
    "Мы на ул. Советская, д. 15, пишите в КОНТАКТ1", "Вам ответит ИМЯ1 ИМЯ2 в боте КОНТАКТ1"])
def test_full_name_and_address_do_not_get_into_the_call(sample, db, invite):
    web, _, aid = sample
    said = "Пригласите написать менеджеру Ивану Петрову в бот @kuhni_bot, мы на ул. Советская, 15. " \
        "Подпишите: Марина. Фамилия Петрова"
    [a] = ask(web, aid, Chat(answer(invite=invite)), said).json()["announcements"]
    assert a["body"] == GOOD and a["draft"]["versions"][-1]["note"] == "call_personal"
    assert db.scalar(select(func.count()).select_from(PostCall)) == 0


# ---------- просьба и ответ ----------


@pytest.mark.parametrize("text,code", [
    ("  ", "ask_empty"), ("...", "ask_empty"), ("а" * 601, "ask_long"), ("Короче\x00", "ask_symbols"),
    ("Короче \ud800", "ask_symbols"), ("Пишите: ivan собака kuhni точка ru", "ask_personal"),
    ("Почта ivanpetrov at mail.ru", "ask_personal"),
    ("Спросите Mаpину", "ask_personal")])
def test_bad_ask_costs_nothing(sample, db, text, code):
    web, _, aid = sample
    chat = Chat()
    app.dependency_overrides[articles_routes.ai_chat] = lambda: chat
    got = web.post(f"{URL}/{aid}/announcements/tg/rewrite", content=json.dumps({"ask": text}),
                   headers={**HEADERS, "Content-Type": "application/json"})
    assert (got.status_code, got.json()) == (400, {"error": code})
    assert chat.asked == [] and rows(db) == []


JOB = rewrite.Job(None, "tg", PRICE, [], 2, "**Черновик**\n\nТекст.\n\n[Читать](%s)" % MARK, "Высота 60 см",
                  ("дешевый пластик", "топ", "надёжн"), None, 900)


@pytest.mark.parametrize("change,code", [
    (lambda t: t, None), (lambda t: t + "\n\nСтавим за 60 дней", None),
    (lambda t: t.replace(MARK, "https://evil.ru"), "address"), (lambda t: t + " " + MARK, "link"),
    (lambda t: t + " Подробнее на чужие.москва/x", "address"),
    (lambda t: t + " Пишите @kuhni", "address"), (lambda t: t + " Пишите КОНТАКТ1", "link"),
    (lambda t: t + " Смотрите evil.ru", "address"), (lambda t: "[Читать](%s)" % MARK, "length"),
    (lambda t: t.replace(FACT, FACT * 9), "length"), (lambda t: t + " Наша компания поможет.", "ad"),
    (lambda t: t + " Скидка до пятницы.", "ad"), (lambda t: t + " Закажите кухню.", "ad"),
    (lambda t: t + " Цена 60 руб.", "price"), (lambda t: t + " Прослужит 25 лет.", "number"),
    (lambda t: t + " Гарантируем результат.", "promise"), (lambda t: t + " Не берите дешевый пластик.", "banned"),
    (lambda t: t + " Это топ.", "banned"), (lambda t: t + " Поставьте стоп на дверь.", None),
    (lambda t: t + " Фасад надежнее.", "banned"), (lambda t: t + " #кухни", "format"),
    (lambda t: t + " Откройте tg://resolve?domain=x", "address"), (lambda t: t + " Смотрите http://1.2.3.4", "address"),
    (lambda t: t + " Купи кухню.", "ad"), (lambda t: t + " Скидочка внутри.", "ad"),
    (lambda t: t + " Дарим подарок.", "ad"),
    (lambda t: t + " Оформите заказ.", "ad"), (lambda t: t + " Успей до пятницы.", "ad"),
    (lambda t: t + " Приходите в салон.", "ad"), (lambda t: t + " Кухни под ключ.", "ad"),
    (lambda t: t + " Проверьте размеры до заказа и покупки.", None),
    (lambda t: t + " Спросите мастера Ивана Петрова.", "personal"), (lambda t: JOB.old, "same")])
def test_answer_is_checked(change, code):
    got = rewrite.problems(change(GOOD), "", JOB)
    assert (code in got) if code else got == []


@pytest.mark.parametrize("words,ok", [
    ("Проверьте файл robots.txt и sitemap.xml.", True), ("Ресурс example.com охватывает все.", False),
    ("Откройте evil.ru/robots.txt.", False), ("Откройте https://robots.txt.", False),
    ("Сохраните отчет.pdf.", True), ("Файл robots.txt.ru.", False)])
def test_file_name_is_not_an_address(words, ok):
    text = GOOD.replace("Проверьте это", words + " Проверьте это", 1)
    assert rewrite.problems(text, "", JOB) == ([] if ok else ["address"])


@pytest.mark.parametrize("change,want", [
    (lambda t: t.replace("[Читать статью](%s)" % MARK, "").strip(), "[Читать](%s)" % MARK),  # ссылка черновика
    (lambda t: t.replace(MARK, "{article_url}"), "[Читать статью](%s)" % MARK),
    (lambda t: t.replace(MARK, "{{ article_url }}"), "[Читать статью](%s)" % MARK),
    (lambda t: t.replace(MARK, "{{ARTICLE_URL}}"), "[Читать статью](%s)" % MARK),
    (lambda t: t.replace("[Читать статью]", "[**Читать статью**]"), "[Читать статью](%s)" % MARK),
    (lambda t: t.replace("[Читать статью](", "[Читать статью] ("), "[Читать статью](%s)" % MARK),
    (lambda t: t.replace("[Читать статью](%s)" % MARK, "Читать статью: " + MARK), "[Читать статью](%s)" % MARK),
    (lambda t: t.replace("[Читать статью](%s)" % MARK, MARK), "[Читать](%s)" % MARK)])
def test_lost_or_bent_link_is_put_back_by_the_server(change, want):
    body, _, found = rewrite._answer(answer(change(GOOD)), JOB)
    assert found == [] and body.count(MARK) == 1 and body.endswith("\n\n" + want)
    assert "article_url" not in body.replace(MARK, "").lower()


@pytest.mark.parametrize("change", [
    lambda t, line: t + "\n\n" + line, lambda t, line: t.replace("\n\n", "\n\n%s\n\n" % line, 1),
    lambda t, line: t.replace("\n\n", "\n\nПодробнее тут: %s\n\n" % line, 1), lambda t, line: t + " " + line,
    lambda t, line: t.replace(line, "Читать статью:\n" + MARK),
    lambda t, line: (t + "\n\n" + line).replace("Читать статью", "Смотреть разбор")])
def test_repeated_call_does_not_stay_without_its_link(change):
    assert rewrite._answer(answer(change(GOOD, GOOD.splitlines()[-1])), JOB)[2] == ["link"]


def leaves(body, channel):
    """Уйдет ли пост: те же проверки ссылки, что у адаптеров перед отправкой."""
    link = "https://kuhni.ru/blog/shkafy?utm_content=" + "0" * 24
    text = body.replace(MARK, link)
    if channel == "tg":
        try:
            telegram_publisher.article_post(text, link)
        except telegram_publisher.PostError:
            return False
        return True
    text = vk_channel.plain_text(text)
    return text.count(link) == 1 and len(re.findall(marker.LINK_START + re.escape(link) + marker.LINK_END, text)) == 1


@pytest.mark.parametrize("channel,last,ok", [
    ("tg", "**[Читать статью]({{article_url}})**", True), ("tg", "**[Читать статью]({article_url})**", True),
    ("tg", "«{{article_url}}", True), ("tg", "\"{{article_url}}", True), ("tg", "👉 {{article_url}}", False),
    ("tg", "- {{article_url}}", True), ("tg", "[👉]({{article_url}})", False),
    ("tg", "[article_url](article_url)", False),
    ("tg", "**Читать статью: [тут]({{article_url}})**", True), ("tg", "[Читать статью]({{article_url}})", True),
    ("vk", "Читать статью: {article_url}", True), ("vk", "{article_url}/", False), ("vk", "www.{article_url}", False),
    ("vk", "Читать статью: ({{article_url}})", True), ("vk", "Читать статью: {{article_url}}", True)])
def test_accepted_post_passes_the_check_before_sending(channel, last, ok):
    good = GOOD if channel == "tg" else VK_GOOD
    job = replace(JOB, channel=channel, old=good.replace("Где ошибаются", "Черновик"))
    body, _, found = rewrite._answer(answer(good.replace(good.splitlines()[-1], last)), job)
    assert leaves(good, channel)
    assert (found == []) == ok, (found, body)
    if ok:
        assert leaves(body, channel), body


@pytest.mark.parametrize("change", [
    lambda t: t + "**", lambda t: t.replace("Проверьте", "**Проверьте", 1),
    lambda t: t.replace("Проверьте", "****Проверьте", 1),
    lambda t: t.replace("шкафов**\n\nВысоту", "шкафов\n\nВысоту**", 1),
    lambda t: t.replace("Проверьте", "** **Проверьте", 1),
    lambda t: t.replace("\n\n", "\u2028", 1)])
def test_markup_telegram_refuses_does_not_cost_a_try(change):
    text = change(GOOD)
    assert text != GOOD
    body, _, found = rewrite._answer(answer(text), JOB)
    assert found == [] and leaves(body, "tg") and body.replace("**", "").split() == GOOD.replace("**", "").split()


@pytest.mark.parametrize("channel", ["tg", "vk"])
@pytest.mark.parametrize("bent", ["%s**1", "%s**1**", "**%s**1", "%s****1"])
def test_markup_inside_a_label_does_not_open_a_name(channel, bent):
    names = labels.Labels()
    assert names.hide("Упомяните анна мороз", ask=True) == "Упомяните %s1" % labels.OTHER
    good = GOOD if channel == "tg" else VK_GOOD
    job = replace(JOB, channel=channel, old=good.replace("Где ошибаются", "Черновик"), names=names)
    text = good.replace("\n\n", "\n\nОб этом говорит " + bent % labels.OTHER + ". ", 1)
    assert rewrite._answer(answer(text), job)[2] in (["personal"], ["labels"])


def test_good_markup_stays():
    text = GOOD.replace("Проверьте это", "**Проверьте** это", 1)
    assert rewrite._answer(answer(text), JOB)[0] == text


def test_last_word_is_the_check_before_sending(monkeypatch):
    def refuse(text, link):
        raise telegram_publisher.PostError("новое правило отправки")
    monkeypatch.setattr(rewrite, "article_post", refuse)
    assert rewrite._answer(answer(GOOD), JOB)[2] == ["format"]


def test_retry_names_the_words_that_made_an_ad(sample, db):
    web, _, aid = sample
    bad = GOOD.replace("Проверьте это", "Замер бесплатный, позвоните. Проверьте это", 1)
    chat = Chat(answer(bad), answer(GOOD))
    assert ask(web, aid, chat).status_code == 200
    assert "Уберите или замените: «бесплатный», «позвоните»." in chat.asked[1][-1]["content"]
    said = db.scalars(select(AuditLog.detail).where(AuditLog.action == "draft_rewritten")).one()
    assert said["tried"] == ["ad %d/%d" % ((rewrite.post_len(bad),) * 2)]


def test_empty_post_with_our_link_is_seen_in_the_log():
    """Нейросеть вернула пустой пост, ссылку поставил сервер: без второго числа это похоже на короткий текст."""
    got = rewrite.run(KEY, JOB, Chat(answer("")))
    own = "[Читать](%s)" % MARK  # строка со ссылкой из черновика JOB
    assert got.tried == ("length %d/0" % rewrite.post_len(own),) * 2


def test_gateway_failure_ends_the_list_of_tries():
    got = rewrite.run(KEY, JOB, Chat("не json", ai_gateway.Failed("no_answer", 5)))
    assert got.tried == ("format", "no_answer") and got.error == "no_answer"


def test_company_name_makes_an_ad_where_selling_is_not_allowed():
    text = GOOD.replace("Проверьте", "Так делают в Ventprom. Проверьте", 1)
    job = replace(JOB, brand=promo.brand_of("https://ventprom.ru"))
    assert rewrite._answer(answer(text), job)[2] == ["ad"] and rewrite.ad_words(answer(text), job) == ["ventprom"]
    vk = VK_GOOD.replace("Проверьте", "Так делают в Ventprom. Проверьте", 1)
    assert rewrite._answer(answer(vk), replace(job, channel="vk", old="Черновик " + VK_GOOD))[2] == []


def test_retry_names_the_words_that_promise():
    bad = GOOD.replace("Проверьте это", "Google не гарантирует топ. Проверьте это", 1)
    chat = Chat(answer(bad), answer(GOOD))
    assert rewrite.run(KEY, JOB, chat).error is None
    assert "Уберите даже вместе с «не»: «гарантирует», «топ»." in chat.asked[1][-1]["content"]


def test_long_answer_is_told_how_much_to_cut():
    """Нейросеть не считает знаки: на «3832, а нужно до 2800» она вернула 3759. Называем долю и число предложений."""
    long = GOOD.replace(FACT, FACT * 9)
    now, goal = rewrite.post_len(long), JOB.longest * 3 // 4
    chat = Chat(answer(long), answer(GOOD))
    assert now > JOB.longest and rewrite.run(KEY, JOB, chat).error is None
    said = chat.asked[1][-1]["content"]
    assert "Пост слишком длинный: %d знаков, лишнего %d%%." % (now, 100 - 100 * goal // now) in said
    assert "не больше %d знаков, это примерно %d коротких предложений" % (goal, goal // rewrite.SENTENCE) in said


def test_endless_and_short_answers_get_their_own_words():
    chat = Chat(answer("слово " * JOB.longest), answer("[Читать](%s)" % MARK))
    assert rewrite.run(KEY, JOB, chat).error == "length"
    assert "Пост слишком длинный. Напишите его заново" in chat.asked[1][-1]["content"]
    assert rewrite._length_words(120, 900) == "Пост слишком короткий: 120 знаков, а нужно не меньше 250."


@pytest.mark.parametrize(
    "size, usual, top, more", [(700, 700, 900, 787), (100, 400, 900, 787), (2880, 2450, 2800, 2450)]
)
def test_request_names_the_size_in_sentences(size, usual, top, more):
    """Обычный размер: черновик, но не под самый предел площадки. Просят подробнее: 7/8 предела.
    Дзен повторяет посты, а короткий остается коротким."""
    old = "я" * size + MARK
    art = SimpleNamespace(title="Т", body_md="Статья")
    messages, longest, _ = rewrite._request(art, "tg", "короче", old, {"to_dzen": True, "room": 0}, "", labels.Labels())
    assert longest == top
    assert messages[1]["content"].endswith(
        "Размер: в черновике %d знаков. Новый пост не больше %d знаков, это примерно %d коротких предложений, а если "
        "клиент просит подробнее, не больше %d знаков, это примерно %d коротких предложений. Статью "
        "целиком не пересказывай." % (size, usual, usual // 90, more, more // 90))


def test_words_of_the_draft_are_not_named():
    job = replace(JOB, old=GOOD.replace("Проверьте", "Замер бесплатный. Проверьте", 1))
    text = GOOD.replace("Проверьте", "Замер бесплатный, купите. Проверьте", 1)
    assert rewrite.ad_words(answer(text), job) == ["купите"] and rewrite.ad_words("не json", job) == []


def test_markup_leaves_a_network_without_it():
    job = replace(JOB, channel="vk", old=VK_GOOD)
    body, _, found = rewrite._answer(answer(VK_GOOD.replace("Где ошибаются", "**Где** ошибаются")), job)
    assert found == ["same"] and body == VK_GOOD


def test_every_refused_try_is_in_the_log(sample, db):
    web, _, aid = sample
    short = "**Коротко**\n\n[Читать статью](%s)" % MARK
    assert ask(web, aid, Chat("не json", answer(short))).json() == {"error": "rewrite_length"}
    said = db.scalars(select(AuditLog.detail).where(AuditLog.action == "draft_rewrite_failed")).one()
    assert said["reason"] == "length" and said["tried"] == ["format", "length %d/%d" % ((rewrite.post_len(short),) * 2)]


def test_shortest_post_is_measured_like_before_sending():
    tail = "\n\n[Читать статью](%s)" % MARK
    job = replace(JOB, old="Черновик" + tail)
    for size in range(180, 190):
        body = "а" * size + tail
        assert ("length" in rewrite.problems(body, "", job)) != leaves(body, "tg"), size


def test_lost_link_in_a_network_without_markup():
    job = replace(JOB, channel="vk", old=VK_GOOD)
    body, _, found = rewrite._answer(answer(VK_GOOD.replace("Читать статью: " + MARK, "Проверьте.")), job)
    assert found == [] and body.endswith("Проверьте.\n\nЧитать статью: " + MARK)
    twice = rewrite._answer(answer(VK_GOOD + "\n" + MARK), job)
    assert twice[2] == ["link"]  # где лишняя, сервер не знает


SCRAPS = ["[Читать статью](url)", "[Читать статью](ссылка)", "[Читать статью]()", "[Читать статью]",
          "[Читать статью]({{ссылка на статью}})", "Читать статью: {{url}}", "Читать статью: [ссылка]",
          "Читать статью: url", "Читать статью: url.", "Читать статью:", "Читать статью", "{{ARTICLE_LINK}}",
          "[Подробнее](url)", "Полный разбор: url", "Полная статья: url", "Источник: url", "Полный разбор: <ссылка>",
          "Полный разбор: article-url", "Источник: ссылка", "Полный разбор:", "Читать статью: url\n\nСохраните пост.",
          "Читать статью:\nurl", "Читать статью: [article_url]", "Читать статью: (article_url)", "Разбор: $article_url",
          "Читать статью: %article_url%", "Читать статью: <article_url>", "Полный разбор: ${article_url}",
          "Полный разбор: article", "Полный разбор: адрес статьи", "Полный разбор: kuhnya.html",
          "Полный разбор: /blog/x", "Полный разбор: …"]
UNCLEAR = SCRAPS[SCRAPS.index("{{ARTICLE_LINK}}"):]
UNCLEAR.remove("[Подробнее](url)")


@pytest.mark.parametrize("channel,good", [("tg", GOOD), ("vk", VK_GOOD)])
@pytest.mark.parametrize("scrap", SCRAPS)
def test_piece_of_a_spoiled_link_does_not_stay_in_the_post(channel, good, scrap):
    line = good.splitlines()[-1]
    job = replace(JOB, channel=channel, old=good.replace("Где ошибаются", "Черновик"))
    body, _, found = rewrite._answer(answer(good.replace(line, scrap)), job)
    # свои слова ссылки сервер знает по черновику, «Подробнее» и «Читать статью» знает всегда
    assert found == ["link"] if scrap in UNCLEAR else (found, body) == ([], good)
    # посреди текста сервер ничего не вырезает: исправит нейросеть
    middle = good.replace(line, "").replace("\n\n", "\n\n%s\n\n" % scrap, 1).strip()
    if not scrap.startswith("Полный разбор:") or "url" in scrap:  # двоеточие в середине обычно: «Что проверить:»
        assert "link" in rewrite._answer(answer(middle), job)[2]


KEPT = ["- план кухни\n- подробный чертеж с розетками", "Подробности замера: высота от столешницы",
        "Статья расходов, о которой забывают: доставка", "Читайте паспорт техники до замера: там указана высота",
        "Статья поможет выбрать шкаф.", "Стать увереннее", "Подробнее о размерах спросите замерщика"]


@pytest.mark.parametrize("channel,good", [("tg", GOOD), ("vk", VK_GOOD)])
@pytest.mark.parametrize("last", KEPT)
def test_words_of_the_post_are_never_dropped(channel, good, last):
    line = good.splitlines()[-1]
    job = replace(JOB, channel=channel, old=good + "\n\nЕще.")
    body, _, found = rewrite._answer(answer(good.replace(line, last)), job)
    assert found == [] and body == good.replace(line, last + "\n\n" + line)


@pytest.mark.parametrize("last,code", [("С уважением, [Имя]", "link"), ("[Читать](https://evil.ru)", "address")])
def test_unclear_place_of_the_link_goes_back(last, code):
    body, _, found = rewrite._answer(answer(GOOD.replace("[Читать статью](%s)" % MARK, last)), JOB)
    assert last in body and code in found


def test_only_the_link_is_taken_from_a_line_of_the_draft():
    job = replace(JOB, old=JOB.old.replace("[Читать](%s)" % MARK, "Все размеры: [таблица](%s), там же ошибки" % MARK))
    body, _, found = rewrite._answer(answer(GOOD.replace("\n\n[Читать статью](%s)" % MARK, "")), job)
    assert found == [] and body.endswith("\n\n[таблица](%s)" % MARK)


@pytest.mark.parametrize("scrap", ["[Читать статью](url)", "{{ссылка}}", "article_url"])
def test_piece_of_a_link_next_to_the_right_one_is_refused(scrap):
    assert rewrite._answer(answer(GOOD.replace("Проверьте это", scrap + " Проверьте это", 1)), JOB)[2] == ["link"]


def test_foreign_link_instead_of_the_article_is_refused(sample, db):
    web, _, aid = sample
    chat = Chat(answer(GOOD.replace(MARK, "https://evil.ru")))
    assert ask(web, aid, chat).json() == {"error": "rewrite_address"} and len(chat.asked) == 2
    assert rewrite.WORDS["address"] in chat.asked[1][-1]["content"]


@pytest.mark.parametrize("words", ["Проверьте контакты розетки.", "Читайте нас ВКонтакте.",
                                   "Подойдет контактная сварка."])
def test_ordinary_words_are_not_the_contact_mark(words):
    assert rewrite.problems(GOOD.replace("Проверьте это", words + " Проверьте это", 1), "", JOB) == []


# ---------- личные данные за границу не уходят ----------


def test_personal_data_of_the_ask_goes_as_labels_and_comes_back(sample, db):
    web, _, aid = sample
    chat = Chat(answer(GOOD + " Замеры ведет ИМЯ1."))
    said = "Напишите, что замеры ведет Марина, ее телефон +7 900 123-45-67, почта m@kuhni.ru, директор Иван Петров"
    got = ask(web, aid, chat, said)
    assert got.status_code == 200, got.text
    sent = json.dumps(chat.asked, ensure_ascii=False)
    assert [x for x in ("Марин", "123-45", "m@kuhni", "Иван", "Петров") if x in sent] == []
    assert "замеры ведет ИМЯ1, ее телефон ЛИЧНОЕ1, почта ЛИЧНОЕ2" in chat.asked[0][1]["content"]
    assert "Замеры ведет Марина." in var_of(db, aid).body and rows(db, "done")[0].ask == said  # просьба хранится у нас


def test_letter_yo_of_the_ask_does_not_get_into_the_post(sample, db):
    web, _, aid = sample
    assert ask(web, aid, Chat(answer(GOOD + " Замеры ведет ИМЯ1.")), "Замеры ведет Артём").status_code == 200
    assert "Замеры ведет Артем." in var_of(db, aid).body


@pytest.mark.parametrize("extra,code", [(" Звоните: ЛИЧНОЕ1", "personal"), (" Ждет ИМЯ7.", "labels"),
                                        (" Ждет Имя1.", "labels"), (" Ждет ИМЯ 1.", "labels")])
def test_labels_in_the_answer_are_checked(sample, db, extra, code):
    web, _, aid = sample
    body = var_of(db, aid)
    chat = Chat(answer(GOOD + extra))
    assert ask(web, aid, chat, "Марина, +7 900 123-45-67, просит короче").json() == {"error": "rewrite_" + code}
    assert len(chat.asked) == 2 and "Марина" not in json.dumps(chat.asked, ensure_ascii=False)
    after = var_of(db, aid)
    assert (after and after.body) == (body and body.body)


def test_names_of_the_article_the_draft_and_the_brief_are_hidden(sample, db, monkeypatch):
    web, client, aid = sample
    reviewed(db, client.id, {**BRIEF, "facts": "Замеры ведет Зульфия"})
    body = BODY + "\n\nСоветы дал мастер Ильдар Хабибуллин."
    db.execute(update(Article).values(title="Кухня с Мариной", body_md=body))
    db.commit()
    monkeypatch.setattr(crosspost, "draft_body", lambda *a: GOOD + " Советует Гульнара.")
    chat = Chat(answer(GOOD + " Советует ИМЯ1, коротко."))
    ask(web, aid, chat)
    sent = json.dumps(chat.asked, ensure_ascii=False)
    assert "Советует ИМЯ" in sent and "Замеры ведет ИМЯ" in sent
    assert not any(x in sent for x in ("Зульфи", "Марин", "Ильдар", "Хабибуллин", "Гульнар"))


@pytest.mark.parametrize("value", ["+7 903 123-45-67", "zulfiya.k@example.org", "Кириллова Анна Петровна"])
def test_cut_text_keeps_no_piece_of_personal_data(sample, db, value):
    """Предел длины приходится на каждый знак номера, почты и имени: в запросе нет и куска."""
    names = labels.Labels()
    for longest, make in ((14_000, _article_text), (1200, _brief_text)):
        for back in range(len(value) + 2):
            start = longest - back - (len("Статья «Окна»:\n") if make is _article_text else 0)
            sent = make(db, sample, ("слово " * 3000)[:start - 1] + " " + value + " дальше" * 20, names)
            assert longest - 10 < len(sent) <= longest or back >= len("ЛИЧНОЕ1")
            assert not re.search(r"\+7|903|zulf|example|Кирил|Анн|Петр", sent), sent[-60:]
            tail = sent.split()[-1]  # половины метки тоже нет
            assert labels.LABEL.fullmatch(tail) or "слово".startswith(tail) or "дальше".startswith(tail), tail


def _article_text(db, sample, text, names):
    art = Article(title="Окна", body_md=text)
    item = {"to_dzen": False, "room": 0}
    [_, asked], *_ = rewrite._request(art, "vk", "короче", "Черновик", item, "", names)
    return asked["content"].split("\n\nЧерновик поста:")[0]


def _brief_text(db, sample, text, names):
    db.execute(delete(Brief))
    reviewed(db, sample[1].id, {**BRIEF, "services": text})
    company, _ = rewrite._brief(db, sample[1].id, names)
    return next(x for x in company.split("\n") if "слово" in x).partition(": ")[2]


def test_full_name_of_the_draft_stays_and_a_new_one_is_refused(sample, db, monkeypatch):
    web, _, aid = sample
    monkeypatch.setattr(crosspost, "draft_body", lambda *a: GOOD + " Советует Иван Петров.")
    chat = Chat(answer(GOOD + " Советует ЛИЧНОЕ1 и Сергей Сидоров."))
    assert ask(web, aid, chat).json() == {"error": "rewrite_personal"} and "Петров" not in json.dumps(chat.asked)
    assert ask(web, aid, Chat(answer(GOOD + " Коротко: советует ЛИЧНОЕ1."))).status_code == 200
    assert "советует Иван Петров." in var_of(db, aid).body


@pytest.mark.parametrize("said", ["ivan.petrov @ mail.ru", "ivanpetrov [at] mail.ru", "ivanpetrov(собака)mail.ru",
                                  "ivanpetrov собака mail.ru"])
def test_mail_written_against_spam_does_not_leave(sample, db, said):
    web, _, aid = sample
    chat = Chat()
    ask(web, aid, chat, "Почта %s, сделайте короче" % said)
    assert "Почта ЛИЧНОЕ1, сделайте короче" in chat.asked[0][1]["content"]


def test_name_of_the_ask_can_stand_in_the_call(sample, db):
    web, _, aid = sample
    said = "Подпишите: Марина, пригласите в бот @kuhni_bot"
    [a] = ask(web, aid, Chat(answer(invite="ИМЯ1 ответит в боте КОНТАКТ1")), said).json()["announcements"]
    assert a["call"]["text"] == "Марина ответит в боте @kuhni_bot"


def test_number_of_a_label_is_not_a_fact(sample, db):
    web, _, aid = sample
    names = ("Марина", "Иван", "Ольга", "Анна", "Борис", "Инна", "Глеб", "Лариса", "Нина")
    n = next(n for n in range(2, 10) if str(n) not in rewrite._NUMBER.findall(BODY + GOOD))
    chat = Chat(answer(GOOD + " Таких кухонь %d." % n))
    assert ask(web, aid, chat, "Подпишите: " + ", ".join(names[:n])).json() == {"error": "rewrite_number"}


def test_latin_full_name_of_the_ask_gets_neither_into_the_post_nor_into_the_call(sample, db):
    web, _, aid = sample
    said = "Подпишите: John Smith, пригласите в бот @kuhni_bot"
    assert ask(web, aid, Chat(answer(GOOD + " Ждет ЛИЧНОЕ1.")), said).json() == {"error": "rewrite_personal"}
    [a] = ask(web, aid, Chat(answer(invite="ЛИЧНОЕ1 в боте КОНТАКТ1")), said).json()["announcements"]
    assert a["draft"]["versions"][-1]["note"] == "call_personal" and "John" not in a["body"]


@pytest.mark.parametrize("said,sent", [
    ("шкаф 120-60-75 см", "шкаф 120×60×75 см"), ("Размеры 123-62-78, глубже", "Размеры 123×62×78, глубже"),
    ("шкаф 120-60-75", "шкаф ЛИЧНОЕ1"), ("для связи 220-35-40", "для связи ЛИЧНОЕ1"),
    ("звоните 45-67-89 м. Динамо", "звоните ЛИЧНОЕ1 м. Динамо"), ("родилась 10-05-85", "ЛИЧНОЕ1"),
    ("+7 (912) 345-67-89 см. сайт", "ЛИЧНОЕ1 см. сайт"), ("сайт site.ru/shkaf-120-60-75 см", "сайт КОНТАКТ1 см"),
    ("Звоните 345-67-89 см. сайт", "Звоните ЛИЧНОЕ1 см. сайт"), ("Телефон 45-67-89 см", "Телефон ЛИЧНОЕ1 см"),
    ("Наш 345-67-89 см. сайт", "Наш ЛИЧНОЕ1 см. сайт"), ("+7 (912)\n345-67-89 см. сайт", "ЛИЧНОЕ1 см. сайт"),
    ("Размер 8 912\xa0345-67-89 см", "Размер ЛИЧНОЕ1 см"), ("+7 912  345-67-89 см", "ЛИЧНОЕ1 см"),
    ("родилась 10-05-85 см. паспорт", "ЛИЧНОЕ1 см. паспорт"), ("Мария, 10-05-85 см", "ИМЯ1, ЛИЧНОЕ1 см"),
    ("диспетчер 345-67-89 см Сайт", "диспетчер ЛИЧНОЕ1 см Сайт"), ("☎ 345-67-89 см. 2 этаж", "☎ ЛИЧНОЕ1 см. 2 этаж"),
    ("диспетчер 345-67-89 см. ivan@mail.ru", "диспетчер ЛИЧНОЕ1 см. ЛИЧНОЕ2"),
    ("диспетчер 345-67-89 см ivan@mail.ru", "диспетчер ЛИЧНОЕ1 см ЛИЧНОЕ2"),
    ("тел. ivan@mail.ru 345-67-89 см", "тел. ЛИЧНОЕ1 ЛИЧНОЕ2 см"),
    ("звоните ivan@mail.ru, 345-67-89 см.", "звоните ЛИЧНОЕ1, ЛИЧНОЕ2 см."),
    ("размер 120-60-75@mail.ru", "размер ЛИЧНОЕ1"), ("шкаф 120-60-75 см, ivan@mail.ru", "шкаф 120×60×75 см, ЛИЧНОЕ1"),
    ("наш 85-05-10 см", "наш ЛИЧНОЕ1 см"),
    ("диспетчер 345-67-89 см", "диспетчер ЛИЧНОЕ1 см"),
    ("т. 345-67-89 см", "т. ЛИЧНОЕ1 см"), ("шкаф 120-60-75 см, глубже", "шкаф 120×60×75 см, глубже"),
    ("шкаф 120-60-75 мм глубже", "шкаф 120×60×75 мм глубже"),
    ("размер 120-60-75 и 60-60-90 см", "размер 120×60×75 и 60×60×90 см")])
def test_sizes_are_not_phones(said, sent):
    assert rewrite.clean_ask(said)[0] == sent


def test_letter_yo_in_a_name_of_the_draft_is_not_a_new_name(sample, db, monkeypatch):
    web, _, aid = sample
    monkeypatch.setattr(crosspost, "draft_body", lambda *a: GOOD + " Советует Фёдор Королёв.")
    assert ask(web, aid, Chat(answer(GOOD + " Коротко советует ЛИЧНОЕ1."))).status_code == 200


def test_two_labels_do_not_make_a_full_name_in_the_post(sample, db):
    web, _, aid = sample
    chat = Chat(answer(GOOD + " Советует ИМЯ1 ИМЯ2."))
    assert ask(web, aid, chat, "Подпишите: Марина. Фамилия Петрова").json() == {"error": "rewrite_personal"}


def test_latin_names_and_nicks_are_hidden_everywhere(sample, db, monkeypatch):
    web, _, aid = sample
    db.execute(update(Article).values(body_md=BODY + "\n\nДизайнер John Smith, телеграм john_smith."))
    db.commit()
    said = " Советует Maria Petrova, наш Telegram Maria Petrova."
    monkeypatch.setattr(crosspost, "draft_body", lambda *a: GOOD + said)
    chat = Chat()
    ask(web, aid, chat)
    sent = json.dumps(chat.asked, ensure_ascii=False)
    assert sent and not any(x in sent for x in ("Maria", "Petrova", "John", "Smith", "john_smith"))


def test_names_in_the_ask_are_found_in_small_letters():
    assert rewrite.clean_ask("пусть вера ведет замеры")[0] == "пусть ИМЯ1 ведет замеры"


def test_draft_that_cannot_be_hidden_is_not_sent(sample, db, monkeypatch):
    web, _, aid = sample
    monkeypatch.setattr(crosspost, "draft_body", lambda *a: GOOD + " Mаpина ждет")  # буквы двух алфавитов
    chat = Chat()
    assert ask(web, aid, chat).json() == {"error": "rewrite_private"} and chat.asked == [] and rows(db) == []


def test_letter_yo_is_replaced():
    assert rewrite._parse('{"post": "Ещё Ёлка", "invite": "Всё тут"}') == ("Еще Елка", "Все тут")


def test_half_of_a_symbol_is_a_bad_answer():
    assert rewrite._parse('{"post": "Текст \\ud83d", "invite": ""}') == (None, "")


def test_services_only_where_selling_is_allowed():
    text = VK_GOOD.replace("\n\nЧитать", "\n\nНаша компания делает замер и проект.\n\nЧитать")
    assert rewrite.problems(text, "", replace(JOB, channel="vk")) == []
    assert rewrite.problems(text + " Напишите нам.", "", replace(JOB, channel="vk")) == ["ad"]
    assert "ad" in rewrite.problems(text, "", replace(JOB, channel="threads"))
    gifts = text + " Дарим подарок."  # магазину подарков во ВКонтакте это обычные слова
    assert rewrite.problems(gifts, "", replace(JOB, channel="vk")) == []
    assert all("ad" in rewrite.problems(gifts, "", replace(JOB, channel=c)) for c in ("tg", "threads"))


def test_bad_answer_is_corrected_once_then_refused(sample, db):
    web, _, aid = sample
    chat = Chat("не json", answer())
    assert ask(web, aid, chat).status_code == 200
    assert len(chat.asked) == 2 and rewrite.WORDS["format"] in chat.asked[1][-1]["content"]
    assert rows(db, "done")[0].cost_kop == 600
    body = var_of(db, aid).body
    chat = Chat(answer(GOOD + " Скидка!"))
    got = ask(web, aid, chat, "Сделайте поживее")
    assert (got.status_code, got.json()) == (409, {"error": "rewrite_ad"}) and len(chat.asked) == 2
    assert var_of(db, aid).body == body and rows(db, "failed")[0].cost_kop == 600
    assert shown(web, aid)[0]["draft"]["left"] == 29  # неудача просьбу не тратит, а деньги считает


def test_text_that_does_not_fit_with_the_real_link_is_not_saved(sample, db, monkeypatch):
    web, _, aid = sample
    monkeypatch.setattr(rewrite, "POST", replace(rewrite.POST, fits=lambda *a: False))
    assert ask(web, aid, Chat()).json() == {"error": "rewrite_length"} and rows(db, "done") == []


def test_requests_of_all_clients_at_once_are_limited(sample, db, monkeypatch):
    web, client, aid = sample
    other = World(db)
    db.add(DraftVersion(client_id=other.cid, article_id=article(db, other.cid), channel="tg", status="working",
                        cost_kop=1, day=now().date()))
    db.commit()
    monkeypatch.setattr(rewrite, "AT_ONCE", 1)
    got = ask(web, aid, Chat())
    assert (got.status_code, got.json()) == (503, {"error": "rewrite_queue"})
    db.execute(update(DraftVersion).values(created_at=now() - rewrite.BUSY - timedelta(seconds=1)))
    db.commit()
    assert ask(web, aid, Chat()).status_code == 200  # сервер перезапускали: старая строка место не занимает


@pytest.mark.parametrize("same", [True, False])
def test_two_requests_at_once_are_counted_one_by_one(sample, db, monkeypatch, same):
    """Пока первая просьба не записана, вторая ждет: иначе обе увидят свободное место и деньги."""
    web, client, aid = sample
    other = World(db)
    second = aid if same else article(db, other.cid)
    db.commit()
    monkeypatch.setattr(rewrite, "AT_ONCE", 1)
    monkeypatch.setattr(rewrite, "available", lambda *a: True)
    monkeypatch.setattr(rewrite, "POST", replace(rewrite.POST, planned=lambda *a: {"to_dzen": False, "room": 0},
                                                 current=lambda *a: GOOD))
    rewrite.start(db, db.get(Article, aid), "tg", "Короче", PRICE, user_id=None, now=now())
    with Session(db.get_bind()) as late:
        late.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(OperationalError, match="lock timeout"):
            rewrite.start(late, late.get(Article, second), "tg", "Короче", PRICE, user_id=None, now=now())
        late.rollback()
        db.commit()
        with pytest.raises(rewrite.RewriteError) as e:
            rewrite.start(late, late.get(Article, second), "tg", "Короче", PRICE, user_id=None, now=now())
    assert e.value.code == ("rewrite_busy" if same else "rewrite_queue")


# ---------- деньги ----------


def test_nothing_is_promised_when_the_money_is_almost_over(sample, db):
    web, client, aid = sample
    spend(db, client, aid, rewrite.CLIENT_MONTH_KOP - rewrite.LEAST + 1)
    assert shown(web, aid)[0]["draft"]["left"] == 0


def test_money_is_reserved_before_the_request(sample, db):
    web, client, aid = sample
    seen = []

    def chat(key, price, messages, max_tokens):
        [row] = rows(db)
        seen.append((row.status, row.cost_kop))
        assert ask(web, aid, chat).json() == {"error": "rewrite_busy"} if len(seen) == 1 else True
        return ai_gateway.Reply(answer(), 250)

    assert ask(web, aid, chat).status_code == 200
    [(status, held)] = seen
    assert status == "working" and held >= 600 and rows(db, "done")[0].cost_kop == 250


def spend(db, client, aid, kop, count=1, status="done", day=None):
    for _ in range(count):
        db.add(DraftVersion(client_id=client.id, article_id=aid, channel="vk", status=status, ask="а",
                            body="б" if status == "done" else None, cost_kop=kop,
                            day=day or rewrite.moscow_day(now()), created_at=now() - timedelta(hours=1)))
    db.commit()


@pytest.mark.parametrize("kop,count,status,allowed", [
    (29_900, 1, "done", False), (29_900, 1, "failed", False), (30_500, 1, "working", False), (0, 30, "done", False),
    (0, 29, "done", True), (0, 60, "failed", True)])
def test_month_limits_of_the_client(sample, db, kop, count, status, allowed):
    web, client, aid = sample
    spend(db, client, aid, kop, count, status)
    chat = Chat()
    got = ask(web, aid, chat)
    assert (got.status_code == 200) is allowed
    if not allowed:
        assert got.json() == {"error": "rewrite_limit"} and chat.asked == []


def test_last_month_and_other_projects_do_not_count(sample, db):
    web, client, aid = sample
    spend(db, client, aid, 30_000, day=rewrite.moscow_day(now()).replace(day=1) - timedelta(days=1))
    assert ask(web, aid, Chat()).status_code == 200


def test_near_the_limit_only_one_try_is_paid(sample, db):
    web, client, aid = sample
    art = db.get(Article, aid)
    job = rewrite.start(db, art, "tg", "Сделайте короче", PRICE, user_id=None, now=now())  # та же просьба, что ниже
    quote = rows(db)[0].cost_kop // 2
    db.rollback()
    assert job.tries == 2
    spend(db, client, aid, rewrite.CLIENT_MONTH_KOP - quote)
    chat = Chat("не json")
    assert ask(web, aid, chat).json() == {"error": "rewrite_format"} and len(chat.asked) == 1


def _http(status):
    error = Retryable()
    error.status = status
    return error


@pytest.mark.parametrize("error,cost,code", [(NotSent(), 0, "not_sent"), (SentNoAnswer(), None, "no_answer"),
                                             (AccessRefused("http_401"), 0, "access"),
                                             (AccessRefused("http_403"), 0, "refused"),
                                             (_bad("http_402"), 0, "refused"),
                                             (_http(429), 0, "queue"), (_http(503), None, "no_answer"),
                                             (_bad("too_long"), None, "no_answer")])
def test_lost_answer_is_counted_as_paid(error, cost, code):
    def post(*a, **kw):
        raise error
    with pytest.raises(ai_gateway.Failed) as e:
        ai_gateway.chat(KEY, PRICE, [{"role": "user", "content": "а" * 1500}], 1000, post)
    assert (e.value.code, e.value.cost) == (code, PRICE.quote(1500, 1000) if cost is None else cost)


@pytest.mark.parametrize("usage,cost", [
    ({"prompt_tokens": 1000, "completion_tokens": 500}, 70),
    ({"prompt_tokens": 1000, "completion_tokens": 500, "cost": 2.5}, 250),
    ({"prompt_tokens": 1000, "completion_tokens": 500, "cost": 0.0001}, 70), ({}, 120)])
def test_cost_is_never_understated(usage, cost):
    data = {"choices": [{"message": {"content": "да"}, "finish_reason": "stop"}], "usage": usage}
    got = ai_gateway.chat(KEY, PRICE, [{"role": "user", "content": "а" * 1500}], 1000, lambda *a, **kw: data)
    assert got == ai_gateway.Reply("да", cost)


def test_rejected_key_stops_everybody(sample, db):
    web, _, aid = sample
    assert ask(web, aid, Chat(ai_gateway.Failed("access", 0))).json() == {"error": "rewrite_access"}
    assert shown(web, aid)[0]["draft"]["can_rewrite"] is False
    assert ask(web, aid, Chat()).json() == {"error": "rewrite_off"}


class Models:
    def __init__(self, *rows, status=200):
        self.body, self.status, self.truncated = json.dumps({"data": list(rows)}).encode(), status, False

    def get(self, url, limit, **kw):
        assert url == "https://routerai.ru/api/v1/models" and kw["follow"] is False
        return self


def model(name, cost_in, cost_out):
    return {"id": name, "pricing": {"prompt": cost_in, "completion": cost_out}}


def test_price_comes_from_the_catalog():
    ai_gateway.forget_price()
    sonnet = model(ai_gateway.MODELS[1], 0.0002178787, "0.0010893935")
    got = ai_gateway.price(KEY, fetcher=Models(sonnet))
    assert got == ai_gateway.Price(ai_gateway.MODELS[1], 0.0002178787, 0.0010893935)
    assert ai_gateway.price(KEY, fetcher=None) == got  # час берем из памяти
    ai_gateway.forget_price()
    for bad in (Models(), Models(status=500), Models(model("other", 1, 1)),
                Models(model(ai_gateway.MODELS[0], 217, 1089)),
                Models(model(ai_gateway.MODELS[0], 0.0004, 0.001)),
                Models(model(ai_gateway.MODELS[0], 0, 0)), Models(model(ai_gateway.MODELS[0], None, "nan"))):
        with pytest.raises(ai_gateway.Unavailable):
            ai_gateway.price(KEY, fetcher=bad)


# ---------- кому и когда нельзя ----------


def test_no_key_means_no_button(sample, db):
    web, _, aid = sample
    db.execute(ai_keys.PlatformSecret.__table__.delete())
    db.commit()
    assert shown(web, aid)[0]["draft"]["can_rewrite"] is False
    assert ask(web, aid, Chat()).json() == {"error": "rewrite_off"}


def test_nothing_is_on_until_the_super_admin_turns_it_on(db):
    assert rewrite.summary(db, now())["enabled"] is False


def test_switch_of_the_super_admin(sample, db):
    web, _, aid = sample
    admin = db.scalar(select(AppUser).limit(1))
    rewrite.switch(db, admin, False, now())
    db.commit()
    assert ask(web, aid, Chat()).json() == {"error": "rewrite_off"} and rewrite.summary(db, now())["enabled"] is False
    rewrite.switch(db, admin, True, now())
    db.commit()
    assert ask(web, aid, Chat()).status_code == 200
    assert rewrite.summary(db, now()) == {"enabled": True, "has_key": True, "month_kop": 300, "asks": 1, "clients": 1,
                                          "client_cap_kop": 30_000, "client_asks": 30}


def test_only_the_owner_and_only_this_project(sample, db):
    web, client, aid = sample
    db.execute(update(Membership).where(Membership.client_id == client.id).values(role="member"))
    db.commit()
    assert ask(web, aid, Chat()).status_code == 403
    db.execute(update(Membership).where(Membership.client_id == client.id).values(role="owner"))
    other = Client(name="Чужой", slug="other")
    db.add(other)
    db.flush()
    foreign = content.import_article(db, other.id, packet(), now=T0).article_id
    db.commit()
    assert ask(web, foreign, Chat()).status_code == 404
    assert approve(web, foreign, "0" * 64).status_code == 404


def test_post_that_left_meanwhile_is_not_changed(sample, db):
    web, client, aid = sample
    content.import_article(db, client.id, packet(variants=[variant("tg")]), now=T0)
    db.commit()
    body = var_of(db, aid).body

    def chat(*a):
        db.execute(update(Publication).where(Publication.channel == "tg").values(maybe_posted=True))
        db.commit()
        return ai_gateway.Reply(answer(), 300)

    assert ask(web, aid, chat).json() == {"error": "not_decidable"}
    assert var_of(db, aid).body == body and rows(db, "failed")[0].cost_kop == 300


def test_draft_replaced_meanwhile_is_not_overwritten(sample, db):
    web, client, aid = sample
    ask(web, aid, Chat())

    def chat(*a):
        rewrite._put(db, db.get(Article, aid), "tg", GOOD + " Дополнение.", now())
        db.commit()
        return ai_gateway.Reply(answer(GOOD + " Другое."), 300)

    assert ask(web, aid, chat).json() == {"error": "rewrite_changed"}
    assert var_of(db, aid).body == GOOD + " Дополнение."


def test_project_handed_over_during_the_request(sample, db):
    web, client, aid = sample

    def chat(*a):
        db.execute(update(Membership).where(Membership.client_id == client.id).values(role="member"))
        db.commit()
        return ai_gateway.Reply(answer(), 300)

    assert ask(web, aid, chat).json() == {"error": "not_decidable"}
    assert var_of(db, aid) is None and rows(db, "failed")[0].cost_kop == 300  # деньги потрачены, текст не тронут


def test_versions_belong_to_one_post_and_return_without_the_old_approval(sample, db):
    web, client, aid = sample
    d = ask(web, aid, Chat()).json()["announcements"][0]["draft"]
    approve(web, aid, d["sha"])
    first, second = (v["id"] for v in d["versions"])

    def choose(version):
        return web.put(f"{URL}/{aid}/announcements/tg/version", json={"id": version}, headers=HEADERS)

    choose(first)
    [a] = choose(second).json()["announcements"]
    assert a["body"] == GOOD and a["draft"]["approved"] is False  # вернули утвержденный текст: нажать надо снова
    alien = DraftVersion(id=uuid.uuid4(), client_id=client.id, article_id=article(db, client.id), channel="tg",
                         status="done", body="Чужой", day=now().date())
    db.add(alien)
    db.commit()
    assert choose(str(alien.id)).status_code == 404


BRIEF = {"company": "Делаем кухни", "services": "Кухни на заказ", "regions": "Тверь", "facts": "Работаем с 2009 года",
         "banned_words": "топ, пластик", "contact_phone": "+79001234567", "price_note": "от 90 000 руб."}


def reviewed(db, client_id, data, after=None):
    """Анкета, которую просмотрели в виде data; after: что поменяли уже после просмотра."""
    row = Brief(client_id=client_id, data=data)
    db.add(row)
    db.flush()
    row.approved_sha, row.approved_at = brief.public_state(db, client_id, row)["full_sha"], now()
    row.data = {**data, **(after or {})}
    db.commit()


def test_article_is_sent_as_data_and_brief_without_contacts(sample, db):
    web, client, aid = sample
    reviewed(db, client.id, BRIEF)
    chat = Chat()
    ask(web, aid, chat)
    said = json.dumps(chat.asked, ensure_ascii=False)
    assert "Делаем кухни" in said and "с 2009 года" in said and BODY[:40] in chat.asked[0][1]["content"]
    assert "9001234567" not in said and "90 000" not in said


@pytest.mark.parametrize("before,after", [
    (None, BRIEF), (BRIEF, {"facts": "Работаем с 2009 года, отвечает Марина"}),
    ({**BRIEF, "facts": "перевод на карту 4276 1234 5678 9014"}, {}), ({**BRIEF, "services": ""}, {})])
def test_brief_nobody_reviewed_stays_with_us(sample, db, before, after):
    """Не просмотрена, изменена после просмотра, с личными данными или неполная: в запрос не идет ни одной строки."""
    web, client, aid = sample
    if before is None:
        db.add(Brief(client_id=client.id, data=after))
        db.commit()
    else:
        reviewed(db, client.id, before, after)
    chat = Chat(answer(GOOD + " Это топ."), answer())
    assert ask(web, aid, chat).status_code == 200
    said = json.dumps(chat.asked, ensure_ascii=False)
    assert "Бриф компании" not in said and "Делаем кухни" not in said and "2009" not in said and "4276" not in said
    assert len(chat.asked) == 2 and "запрещенных клиентом" in chat.asked[1][-1]["content"]  # запрет слов действует
