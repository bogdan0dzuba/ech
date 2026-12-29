"""Призыв клиента в конце поста (publishing/post_calls.py): что принимаем, куда ставим, что уходит. Без сети."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from helpers import sign_in
from notify_support import HEADERS, client_of
from sqlalchemy import func, select, update
from test_announce import BODY, DESC
from test_article_announcements_api import MERGE, URL, actions, packet, sha, shown
from test_crosspost import CHAT, World, article
from test_person_locks import until_waits
from test_publisher import SECRET, T0, consent, variant

from echo_api import dzen_setup
from echo_api.models import Article, ArticleVariant, Client, DzenSetup, Membership, PostCall, Publication, Site, now
from echo_api.publishing import content, crosspost, post_calls
from echo_api.publishing.announce import text_size, utf16
from echo_api.publishing.marker import article_link

SITE = "https://kuhni.ru"
LINK = article_link(SITE + "/kitchen/", "tg", "0" * 24)
CALL = "Вопросы можно задать в боте @kuhni_bot"
MARK = "{{article_url}}"


# ---------- что принимаем ----------


@pytest.mark.parametrize("text", [
    CALL, "Напишите нам в бот: https://t.me/kuhni_bot?start=post", "Поддержка: t.me/kuhni_help.",
    "Подробности на kuhni.ru/kontakty/",
    "Обсудить можно на blog.kuhni.ru", "Спросите в нашей группе vk.com/kuhni",
    "Напишите нашему специалисту @kuhni_help", "Наши специалисты ответят в боте @kuhni_bot",
    "Адрес с телефона: m.vk.com/kuhni", "Пишите: t.me/kuhni_bot?start=a__b", "Отвечаем с 2024 года каждый день",
    "Вопросы по заказу в боте @kuhni_bot", "Статус заказа подскажет @kuhni_bot",
    "Спросите про заказ в боте @kuhni_bot", "Т.е. пишите в бот @kuhni_bot",
    "Отвечаем с 9.00 до 18.30", "Мы в Telegram и на сайте", "Прошлый призыв был другим"])
def test_accepted_in_telegram(text):
    assert post_calls.clean(text, "tg", SITE) == text


@pytest.mark.parametrize("channel", ["tg", "vk", "threads"])
@pytest.mark.parametrize("text", [
    "Скидка 10% в боте t.me/kuhni_bot", "Промокод в боте", "Акция до пятницы", "Закажите кухню в боте",
    "Купить можно в боте",
    "Бесплатный замер в боте", "Кухни от 90 000 руб.", "Узнайте цену в боте", "Дешёвле, чем у других",
    "Ски\u200bдка в боте",
    "Мы лучшие, пишите в бот", "Оставьте заявку в боте", "Успейте написать в бот", "Подарок за сообщение",
    "СКИДКИ в боте",
    "Кухни №1, пишите", "Ски\u0301дка в боте", "-20% на все кухни", "Кухни от 90000 в боте", "Замер бесплатен",
    "Купон в боте", "Дарим мойку", "Лучшее качество", "Суперскидка в боте", "Расценки в боте",
    "Заказ в боте", "Заказы принимаем в боте", "Принимаем ваши заказы", "Розыгрыш в боте", "Разыгрываем мойку",
    "Призы в боте", "Cкидка в боте", "CKИДKA в боте"])
def test_sale_is_refused_everywhere(text, channel):
    with pytest.raises(post_calls.CallError) as e:
        post_calls.clean(text, channel, SITE)
    assert e.value.code == "call_sale"


@pytest.mark.parametrize("text", [
    "Мы поможем с проектом, пишите", "Наша компания на связи", "Запишитесь на замер в боте",
    "Оказываем услуги", "Приходите в наш салон", "Продаем кухни", "Запись на замер в боте", "Поможем с проектом",
    "Начните с аудита на kuhni.ru", "Приглашаем в шоурум", "Наши мастера соберут кухню за день",
    "Кухни на заказ от производителя", "Кухни под ключ"])
def test_own_services_only_where_selling_is_allowed(text):
    assert post_calls.clean(text, "vk", SITE) == text
    for channel in ("tg", "threads"):
        with pytest.raises(post_calls.CallError) as e:
            post_calls.clean(text, channel, SITE)
        assert e.value.code == "call_pitch"


@pytest.mark.parametrize("text,code", [
    ("   ", "call_empty"), ("...", "call_empty"), ("а" * 201, "call_long"), ("[бот](t.me/kuhni)", "call_symbols"),
    ("Пишите {{article_url}}", "call_symbols"), ("Пишите **сюда**", "call_symbols"), ("Пишите\x00сюда", "call_symbols"),
    ("Пишите \ud800", "call_symbols"), ("🙂" * 101 + "а", "call_long"),
    ("Пишите на info@kuhni.ru", "call_contact"), ("Звоните +7 (900) 123-45-67", "call_contact"),
    ("Пишите в https://t.me@evil.ru/x", "call_contact"), ("Пишите в t.me/a и t.me/b", "call_links"),
    ("Пишите @kuhni_bot или t.me/kuhni", "call_links"), ("Пишите на evil.ru", "call_link"),
    ("Пишите в t.me.evil.ru/x", "call_link"), ("Пишите в ftp://kuhni.ru/x", "call_link"),
    ("Пишите в notkuhni.ru", "call_link"), ("Пишите на http://1.2.3.4/x", "call_link"), ("1.2.3.4 пишите", "call_link"),
    ("Пишите tg://resolve?domain=evil", "call_link"), ("Пишите на evil.москва", "call_link"),
    ("evil.ком/x пишите", "call_link"), ("Пишите на evil1.москва", "call_link"),
    ("Пишите на https://окна.орг", "call_link")])
def test_refused_with_a_reason(text, code):
    with pytest.raises(post_calls.CallError) as e:
        post_calls.clean(text, "tg", SITE)
    assert e.value.code == code


def test_name_with_at_sign_only_in_telegram():
    for channel in ("vk", "threads"):
        with pytest.raises(post_calls.CallError) as e:
            post_calls.clean(CALL, channel, SITE)
        assert e.value.code == "call_mention"
    assert post_calls.clean("Пишите: t.me/kuhni_bot", "vk", SITE)


def test_text_becomes_one_plain_line():
    assert post_calls.clean("- Пишите\n\n  в бот\u202e @kuhni_bot ", "tg", SITE) == "Пишите в бот @kuhni_bot"


def test_forgotten_space_after_a_full_stop():
    assert post_calls.clean("Здравствуйте.Пишите в бот", "vk", SITE) == "Здравствуйте. Пишите в бот"
    assert post_calls.clean("1.пишите 2.Спросите", "vk", SITE) == "1. пишите 2. Спросите"


@pytest.mark.parametrize("site,text", [("https://xn--80atjc.xn--80adxhks", "Пишите на окна.москва/kontakty"),
                                       ("https://xn--24-6kc3bpe.xn--c1avg", "Пишите на https://окна24.орг")])
def test_own_site_in_any_zone(site, text):
    assert post_calls.clean(text, "tg", site) == text
    with pytest.raises(post_calls.CallError):
        post_calls.clean(text + " и t.me/kuhni", "tg", site)


def test_own_site_in_cyrillic():
    assert post_calls.clean("Ответим на окна.рф", "tg", "https://xn--80atjc.xn--p1ai")


# ---------- куда ставим ----------


FACT = "Высоту верхних шкафов считают от столешницы, а не от пола. " * 4


@pytest.mark.parametrize("body,want", [
    (FACT + "\n\n[Читать статью](" + MARK + ")", FACT.strip() + "\n\n" + CALL + "\n\n[Читать статью](" + MARK + ")"),
    (FACT + "\nЧитать статью: " + MARK, FACT + "\n\n" + CALL + "\n\nЧитать статью: " + MARK),
    (FACT + "\n\nВся таблица здесь:\n" + MARK, FACT.strip() + "\n\n" + CALL + "\n\nВся таблица здесь:\n" + MARK),
    (FACT + "\n\nВся таблица здесь:\n\n" + MARK, FACT.strip() + "\n\n" + CALL + "\n\nВся таблица здесь:\n\n" + MARK),
    ("Разбор: " + MARK + "\n\n" + FACT, "Разбор: " + MARK + "\n\n" + FACT.strip() + "\n\n" + CALL)])
def test_call_stands_before_the_article_link(body, want):
    out, fits = post_calls.attach(body, CALL, "tg", LINK)
    assert fits and out.replace(" \n", "\n") == want.replace(" \n", "\n")
    assert post_calls.attach(body, "", "tg", LINK) == (body, True)


@pytest.mark.parametrize("channel,limit,visible", [("tg", 2900, 13), ("vk", 1500, None), ("threads", 500, 0)])
def test_length_limit_of_the_network(channel, limit, visible):
    """Ровно предел площадки проходит, знаком больше нет: тогда пост остается прежним."""
    link = article_link(SITE + "/kitchen/", channel, "0" * 24)
    tail = "[Читать статью](%s)" % MARK if channel == "tg" else MARK
    taken = len(link) if visible is None else visible
    room = limit - taken - len(CALL) - (4 if channel != "threads" else 2)
    body = "а" * room + "\n\n" + tail
    out, fits = post_calls.attach(body, CALL, channel, link)
    assert fits and CALL in out
    longer = "а" * (room + 1) + "\n\n" + tail
    assert post_calls.attach(longer, CALL, channel, link) == (longer, False)


def test_threads_counts_emoji_by_its_own_rule():
    """Эмодзи в Threads занимает больше, чем в UTF-16: пост ровно по UTF-16 площадка бы не приняла."""
    link, call = article_link(SITE + "/kitchen/", "threads", "0" * 24), "Пишите нам " + "🙂" * 20
    assert text_size(call) > utf16(call)
    for room, fits in ((500 - text_size(call) - 2, True), (500 - utf16(call) - 2, False)):
        assert post_calls.attach("а" * room + "\n\n" + MARK, call, "threads", link)[1] is fits


@pytest.mark.parametrize("channel", ["tg", "vk", "threads"])
def test_server_post_leaves_room_for_the_call(channel):
    long = "## Замер\n\n" + "\n\n".join((
        "Длину стены проверяют рулеткой возле пола и потолка.", "Розетки располагают выше столешницы на ладонь.",
        "Вытяжка требует отдельного кабеля и воздуховода.", "Фартук кладут раньше навесных полок.",
        "Холодильник отодвигают от плиты минимум на полметра.", "Плинтус закрывает зазор между цоколем и плиткой.",
        "Петли регулируют отверткой после навески дверей.", "Сифон прячут в тумбу возле мойки целиком.",
        "Подсветку монтируют под верхним рядом шкафов.", "Угловой модуль собирают первым, остальные следом."))
    art = type("A", (), {"title": "Как выбрать кухню", "meta_description": "", "body_md": long, "slug": "kitchen"})
    call = "Вопросы по размерам и материалам можно задать в поддержке: t.me/kuhni_help"
    body = crosspost.compose(art, SITE + "/kitchen/", SITE, channel, call)
    out, fits = post_calls.attach(body, call, channel, article_link(SITE + "/kitchen/", channel, "0" * 24))
    assert fits and call in out
    if channel == "threads":
        plain = crosspost.compose(art, SITE + "/kitchen/", SITE, channel)
        assert text_size(plain.split("\n\nЧитать")[0]) + utf16(call) + 2 > 500  # без запаса призыв бы не вошел


# ---------- карточка и маршрут ----------


@pytest.fixture
def sample(web, gw, db):
    sign_in(web)
    client = client_of(db, "ivan")
    db.add(Site(client_id=client.id, url=SITE))
    aid = content.import_article(db, client.id, packet(), now=T0).article_id
    consent(db, client.id, CHAT, now=now() - timedelta(days=1))
    db.commit()
    return web, client, aid


def put(web, aid, text=CALL, every=False, channel="tg"):
    return web.put(f"{URL}/{aid}/announcements/{channel}/call", json={"text": text, "every": every}, headers=HEADERS)


def second(db, client):
    aid = content.import_article(db, client.id, content.ImportedArticle(
        slug="shkaf", title="Как выбрать шкаф", html="<p>2</p>", content_sha256=sha("2"), merge_sha=MERGE,
        meta_description=DESC, body_md=BODY), now=T0).article_id
    db.commit()
    return aid


def test_call_of_one_post(sample, db):
    web, client, aid = sample
    other = second(db, client)
    free = {"text": "", "fits": True, "common": "", "every": 0, "own": False, "last": ""}
    numbers = [shown(web, x)[0]["call"].pop("number") for x in (aid, other)]
    assert sorted(numbers) == [1, 2]  # дня выхода нет у обеих, импорт был в одну секунду
    free["number"] = numbers[0]
    assert shown(web, aid)[0]["call"] == free
    [a] = put(web, aid).json()["announcements"]
    assert a["call"] == {**free, "text": CALL, "own": True, "last": CALL}
    assert a["body"].endswith("\n\n" + CALL + "\n\n[Читать статью]({{article_url}})")
    [b] = shown(web, other)
    assert CALL not in b["body"] and b["call"] == {**free, "number": numbers[1], "last": CALL}
    assert "call" not in "".join(put(web, aid, "").json()["announcements"][0]["body"])
    assert CALL not in shown(web, aid)[0]["body"]
    assert actions(db, client)[-2:] == ["post_call_set", "post_call_removed"]


def test_common_call_goes_to_all_posts_except_removed(sample, db):
    web, client, aid = sample
    other = second(db, client)
    put(web, aid, "Прежний призыв")
    put(web, aid, CALL, every=True)  # общий заменяет и свой призыв этого поста
    assert [CALL in shown(web, x)[0]["body"] for x in (aid, other)] == [True, True]
    assert shown(web, other)[0]["call"]["common"] == CALL
    put(web, other, "")
    assert [CALL in shown(web, x)[0]["body"] for x in (aid, other)] == [True, False]
    put(web, aid, "", every=True)
    assert [CALL in shown(web, x)[0]["body"] for x in (aid, other)] == [False, False]
    assert db.scalar(select(func.count()).select_from(PostCall)) == 1  # у второго поста отказ остается


def test_repeat_does_not_make_a_second_row(sample, db):
    web, _, aid = sample
    for _ in range(2):
        assert put(web, aid, every=True).status_code == 200
    assert db.scalar(select(func.count()).select_from(PostCall)) == 1


def test_refusal_keeps_the_previous_call(sample, db):
    web, _, aid = sample
    put(web, aid)
    r = put(web, aid, "Скидка в боте @kuhni_bot")
    assert (r.status_code, r.json()) == (400, {"error": "call_sale"})
    assert put(web, aid, "а" * 5000).json() == {"error": "call_long"}
    assert shown(web, aid)[0]["call"]["text"] == CALL


def test_post_without_room_is_told_at_once(sample, db):
    web, client, aid = sample
    body = "а" * 2880 + "\n\n[Читать статью]({{article_url}})"
    content.import_article(db, client.id, packet(variants=[variant("tg", body)]), now=T0)
    db.commit()
    r = put(web, aid)
    assert (r.status_code, r.json()) == (400, {"error": "call_no_room"})
    assert db.scalar(select(func.count()).select_from(PostCall)) == 0
    [a] = put(web, aid, every=True).json()["announcements"]  # остальным постам он подходит
    assert (a["call"]["fits"], a["body"]) == (False, body)


def test_only_a_waiting_post_takes_a_call(sample, db):
    web, client, aid = sample
    put(web, aid, every=True)
    web.post(f"{URL}/{aid}/announcements/tg/decline", headers=HEADERS)
    assert put(web, aid).json() == {"error": "not_decidable"}
    assert shown(web, aid)[0]["call"] is None
    assert put(web, aid, "", every=True).status_code == 200  # перестать ставить общий призыв можно всегда
    assert post_calls.common(db, client.id, "tg") == ""
    assert put(web, aid, channel="vk").status_code == 409  # канала у клиента нет
    assert put(web, aid, channel="max").status_code == 404


def test_only_the_owner_sets_a_call(sample, db):
    web, client, aid = sample
    db.execute(update(Membership).where(Membership.client_id == client.id).values(role="member"))
    db.commit()
    assert put(web, aid).status_code == 403
    assert db.scalar(select(func.count()).select_from(PostCall)) == 0


def test_article_of_another_client_is_not_found(sample, db):
    web, client, _ = sample
    alien = Client(name="Чужой", slug="alien")
    db.add(alien)
    db.flush()
    db.add(Site(client_id=alien.id, url="https://okna.ru"))
    aid = content.import_article(db, alien.id, packet(), now=T0).article_id
    db.commit()
    assert put(web, aid).status_code == 404


def test_dzen_repeats_the_telegram_post(sample, db):
    web, client, aid = sample
    assert shown(web, aid)[0]["to_dzen"] is False
    db.execute(update(Client).where(Client.id == client.id).values(dzen_url="https://dzen.ru/kuhni"))
    db.commit()
    assert shown(web, aid)[0]["to_dzen"] is True
    assert web.get(f"/api/articles/{aid}").json()["to_dzen"] is False
    db.add(DzenSetup(client_id=client.id, host=dzen_setup.host_of(db, client.id), feed_status="accepted",
                     feed_status_at=now()))
    db.commit()
    assert shown(web, aid)[0]["to_dzen"] is False  # Дзен берет статью лентой
    assert web.get(f"/api/articles/{aid}").json()["to_dzen"] is True
    site = update(Publication).where(Publication.article_id == aid, Publication.channel == "site")
    for flag in ({"maybe_posted": True}, {"restore_check": True}, {"status": "published"}):
        db.execute(site.values(**flag))
        db.commit()
        assert web.get(f"/api/articles/{aid}").json()["to_dzen"] is False
        db.execute(site.values(maybe_posted=False, restore_check=False, status="pending"))
        db.commit()
        assert web.get(f"/api/articles/{aid}").json()["to_dzen"] is True
    for values in ({"segment": "Стройка"}, {"segment": "", "status": "rejected"}):
        db.execute(update(Article).where(Article.id == aid).values(**values))
        db.commit()
        assert web.get(f"/api/articles/{aid}").json()["to_dzen"] is False


# ---------- что уходит ----------


def test_published_post_has_the_call_and_the_card_remembers_it(db):
    w = World(db)
    w.allow()
    post_calls.put(db, w.cid, None, "tg", CALL, user_id=None, now=T0)
    db.commit()
    aid = article(db, w.cid)
    w.run(3)
    [item] = w.tg.items
    assert item.body.count(CALL) == 1 and item.body.index(CALL) < item.body.index("utm_source=tg")
    assert CALL not in db.scalar(select(ArticleVariant.body))  # текст поста призыва не содержит
    post_calls.put(db, w.cid, None, "tg", "Новый призыв", user_id=None, now=T0)
    db.commit()
    [a] = crosspost.for_article(db, db.get(content.Article, aid), w.clock())
    assert a["state"] == "published" and CALL in a["body"] and "Новый призыв" not in a["body"]


def test_later_common_call_is_not_shown_in_an_old_post(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    w.run(3)
    post_calls.put(db, w.cid, None, "tg", CALL, user_id=None, now=T0)
    db.commit()
    [a] = crosspost.for_article(db, db.get(content.Article, aid), w.clock())
    assert a["state"] == "published" and CALL not in a["body"] and a["call"]["text"] == ""


def test_removed_call_does_not_go_out(db):
    w = World(db)
    w.allow()
    post_calls.put(db, w.cid, None, "tg", CALL, user_id=None, now=T0)
    aid = article(db, w.cid)
    post_calls.put(db, w.cid, aid, "tg", "", user_id=None, now=T0)
    db.commit()
    w.run(3)
    assert [CALL in i.body for i in w.tg.items] == [False]


def test_manual_text_has_the_same_call(db):
    w = World(db)
    post_calls.put(db, w.cid, None, "vk", "Пишите: vk.com/kuhni", user_id=None, now=T0)
    aid = article(db, w.cid, variants=[variant("vk", "Анонс статьи\n\n{{article_url}}")])
    w.run(2)
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert content.approve_variant(db, w.cid, aid, "vk", var.content_sha256, user_id=None, role="client", now=T0)
    pid = db.scalar(select(Publication.id).where(Publication.article_id == aid, Publication.channel == "vk"))
    text = content.show_manual_text(db, w.cid, pid, user_id=None, role="client", now=T0, secret=SECRET).body
    assert text.startswith("Анонс статьи\n\nПишите: vk.com/kuhni\n\nhttps://")
    post_calls.put(db, w.cid, None, "vk", "Другой призыв", user_id=None, now=T0)
    assert content.manual_text(db, w.cid, pid, secret=SECRET) == text  # выданный текст не меняется


def test_call_is_remembered_when_the_text_was_not_copied(db):
    """Отметили «Вышло», не нажимая «Скопировать»: карточка помнит призыв, с которым записан текст."""
    w = World(db)
    post_calls.put(db, w.cid, None, "vk", "Пишите: vk.com/kuhni", user_id=None, now=T0)
    aid = article(db, w.cid, variants=[variant("vk", "Анонс статьи\n\n{{article_url}}")])
    w.run(2)
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert content.approve_variant(db, w.cid, aid, "vk", var.content_sha256, user_id=None, role="client", now=T0)
    pid = db.scalar(select(Publication.id).where(Publication.article_id == aid, Publication.channel == "vk"))
    text = content.manual_text(db, w.cid, pid, secret=SECRET)
    assert content.mark_manual_published(db, w.cid, pid, url="https://vk.com/wall-1_2", user_id=None, role="client",
                                         now=T0, secret=SECRET)
    pub = db.get(Publication, pid, populate_existing=True)
    assert (pub.call_text, pub.published_sha256) == ("Пишите: vk.com/kuhni", sha(text))


@pytest.mark.parametrize("status", ["publishing", "unknown"])
def test_card_shows_the_call_of_a_post_on_its_way(db, status):
    """Пост уже ушел или мог уйти, клиент поменял общий призыв: карточка показывает прежний."""
    w = World(db)
    w.allow()
    post_calls.put(db, w.cid, None, "tg", CALL, user_id=None, now=T0)
    db.commit()
    aid = article(db, w.cid)
    w.run(3)
    db.execute(update(Publication).where(Publication.article_id == aid, Publication.channel == "tg")
               .values(status=status))
    post_calls.put(db, w.cid, None, "tg", "Другой призыв", user_id=None, now=T0)
    db.commit()
    [a] = crosspost.for_article(db, db.get(content.Article, aid, populate_existing=True), w.clock())
    assert (a["state"], a["call"]["text"]) == (status, CALL) and CALL in a["body"]


def test_calls_of_another_client_are_not_used(db):
    w, x = World(db), World(db, slug="okna")
    w.allow()
    post_calls.put(db, x.cid, None, "tg", CALL, user_id=None, now=T0)
    db.commit()
    article(db, w.cid)
    w.run(3)
    assert len(w.tg.items) == 1 and CALL not in w.tg.items[0].body


def test_call_removed_while_the_post_waits_for_a_retry(db):
    """Площадка не приняла пост, клиент убрал общий призыв: повтор уходит без него."""
    w = World(db, script=["notsent"])
    w.allow()
    post_calls.put(db, w.cid, None, "tg", CALL, user_id=None, now=T0)
    db.commit()
    aid = article(db, w.cid)
    while not w.tg.items:
        w.run()
    assert [CALL in i.body for i in w.tg.items] == [True] and w.tg_row(aid).status == "pending"
    post_calls.drop(db, w.cid, None, "tg")
    db.commit()
    w.run(3)
    assert [CALL in i.body for i in w.tg.items] == [True, False] and w.tg_row(aid).status == "published"


def test_common_call_added_after_the_text_was_handed_out(db):
    """Текст скопировали без призыва: вторая копия и запись о выходе те же."""
    w = World(db)
    aid = article(db, w.cid, variants=[variant("vk", "Анонс статьи\n\n{{article_url}}")])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert content.approve_variant(db, w.cid, aid, "vk", var.content_sha256, user_id=None, role="client", now=T0)
    db.commit()
    w.run(2)
    pid = db.scalar(select(Publication.id).where(Publication.article_id == aid, Publication.channel == "vk"))
    first = content.show_manual_text(db, w.cid, pid, user_id=None, role="client", now=T0, secret=SECRET)
    post_calls.put(db, w.cid, None, "vk", "Пишите: vk.com/kuhni", user_id=None, now=T0)
    assert content.show_manual_text(db, w.cid, pid, user_id=None, role="client", now=T0, secret=SECRET) == first
    assert content.mark_manual_published(db, w.cid, pid, url="https://vk.com/wall-1_2", user_id=None, role="client",
                                         now=T0, secret=SECRET)
    assert db.get(Publication, pid, populate_existing=True).published_sha256 == first.sha256


def test_failed_post_shows_the_call_of_the_next_try(db):
    w = World(db, script=["reject"])
    w.allow()
    aid = article(db, w.cid)
    w.run(3)
    post_calls.put(db, w.cid, None, "tg", CALL, user_id=None, now=T0)
    db.commit()
    [a] = crosspost.for_article(db, db.get(content.Article, aid), w.clock())
    assert a["state"] == "failed" and CALL in a["body"]


def test_call_belongs_to_one_network_and_one_client(db):
    w, x = World(db), World(db, slug="okna")
    post_calls.put(db, w.cid, None, "tg", CALL, user_id=None, now=T0)
    for cid, channel in ((w.cid, "vk"), (x.cid, "tg")):
        assert post_calls.common(db, cid, channel) == post_calls.last(db, cid, channel) == ""
    aid = article(db, w.cid)
    post_calls.put(db, w.cid, aid, "tg", "", user_id=None, now=T0 + timedelta(days=1))
    assert post_calls.last(db, w.cid, "tg") == CALL  # пустой «без призыва» подставлять нечего
    post_calls.put(db, w.cid, None, "vk", "Другой", user_id=None, now=T0)
    post_calls.drop(db, w.cid, None, "tg")
    assert (post_calls.common(db, w.cid, "vk"), db.scalar(select(func.count()).select_from(PostCall))) == ("Другой", 2)


def test_project_handed_over_while_the_request_waits(sample, db):
    """Пока запрос ждал публикатора, проект передали другому: прежний владелец призыв уже не пишет."""
    web, client, aid = sample
    cid = client.id
    with ThreadPoolExecutor(1) as pool:
        content.lock_client(db, cid)
        asked = pool.submit(put, web, aid)
        until_waits(db, asked)
        assert not asked.done()  # запрос ждет замка клиента, а не читает состояние мимо него
        db.execute(update(Membership).where(Membership.client_id == cid).values(role="member"))
        db.commit()
        assert asked.result(timeout=20).status_code == 403
    assert db.scalar(select(func.count()).select_from(PostCall)) == 0
