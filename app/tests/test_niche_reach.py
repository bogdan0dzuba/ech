"""Замер ниши: разбор страниц Telegram и ответов ВКонтакте, сравнение с обычной записью канала. Сети нет."""
import json
import re
import time
import urllib.parse
from collections import Counter
from datetime import date, datetime, timedelta

import httpx
import pytest
from test_strategy_generation_input import load_script

from echo_api import crypto, vk_reader
from echo_api import niche_reach as nr
from echo_api.site_probe import ProbeError

DAY = date(2026, 12, 30)
SINCE = DAY - timedelta(days=nr.WINDOW)
FAR = time.monotonic() + 10**6
KEY = "vk1.a." + "Z" * 60


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(nr, "PAUSE", 0)
    monkeypatch.setattr(vk_reader, "PAUSE", 0)


def ago(days):
    return (DAY - timedelta(days=days)).isoformat()


def message(number, views="100", day=None, text="Как выбрать котел", extra="", cls="", name="lead"):
    body = "" if text is None else '<div class="tgme_widget_message_text js-message_text" dir="auto">%s</div>' % text
    return ('<div class="tgme_widget_message js-widget_message %s" data-post="%s/%d">'
            '<div class="tgme_widget_message_author"><a href="#"><span>Котлы</span></a></div>%s%s'
            '<div class="tgme_widget_message_footer"><span class="tgme_widget_message_views">%s</span>'
            '<time datetime="%sT10:00:00+00:00">13:00</time></div></div>'
            % (cls, name, number, extra, body, views, day or ago(10)))


def site(*pages):
    """Страницы по порядку запросов; вместо страницы можно дать отказ. Возвращает (чтение, спрошенные адреса)."""
    asked, left = [], list(pages)

    def fetch(url):
        asked.append(url)
        page = left.pop(0) if left else ""
        if isinstance(page, Exception):
            raise page
        return page

    return fetch, asked


def telegram(*pages):
    fetch, asked = site(*pages)
    return nr.read_telegram("lead", SINCE, fetch, FAR), asked


def post(number, views=100, text="Как выбрать котел", days=10, **kw):
    return nr.Post(number, DAY - timedelta(days=days), views, text, **kw)


# ---------- запрос ----------

def ask(*items, **extra):
    return json.dumps({"schema": 1, "items": list(items), **extra})


def test_request_is_read():
    text = ask({"slug": "klient", "sources": [["telegram", "kotly"], ["vk", "kotly.rf"]]})
    assert nr.parse(text) == [("klient", [("telegram", "kotly"), ("vk", "kotly.rf")])]


@pytest.mark.parametrize("text", [
    "", "[]", "null", '{"schema":1}', ask(extra=1), json.dumps({"schema": 2, "items": []}),
    ask({"slug": "Klient", "sources": [["vk", "ab"]]}), ask({"slug": "a", "sources": []}), ask({"slug": "a"}),
    ask({"slug": "a", "sources": [["vk", "ab"]], "more": 1}), ask({"slug": "a", "sources": [["dzen", "abcd"]]}),
    ask({"slug": "a", "sources": [["telegram", "abc/../x"]]}), ask({"slug": "a", "sources": [["telegram", "Lead"]]}),
    ask({"slug": "a", "sources": [["vk", "id123"]]}), ask({"slug": "a", "sources": [["vk", "ab"], ["vk", "ab"]]}),
    ask({"slug": "a", "sources": [["vk", 5]]}), ask({"slug": "a", "sources": [["vk", "ab", "c"]]}),
    ask({"slug": "a", "sources": [["vk", "ab"]]}, {"slug": "a", "sources": [["vk", "cd"]]}),
    ask({"slug": "a", "sources": [["vk", "ab\n"]]}), ask("a"), "[" * 100_000])
def test_strange_request_is_refused(text):
    with pytest.raises(nr.RequestError):
        nr.parse(text)


def test_request_over_the_run_limit_is_refused():
    many = [["telegram", "kanal%d" % n] for n in range(nr.RUN_SOURCES + 1)]
    assert len(nr.parse(ask({"slug": "a", "sources": many[1:]}))[0][1]) == nr.RUN_SOURCES
    with pytest.raises(nr.RequestError):
        nr.parse(ask({"slug": "a", "sources": many}))


# ---------- Telegram ----------

def test_text_and_media_of_a_telegram_page():
    got, asked = telegram(
        message(5, "1.2K", text='Котел шумит?<br/>Три причины:<div class="q">накипь</div>и воздух &amp; грязь',
                extra='<a class="tgme_widget_message_photo_wrap" href="#"></a>')
        + message(6, "300", text="Опрос", extra='<div class="tgme_widget_message_poll"></div>')
        + message(7, "80", text=None, extra='<i class="tgme_widget_message_video_player"></i>'))
    assert (got.status, got.link) == ("ok", "https://t.me/lead/")
    assert asked == ["https://t.me/s/lead", "https://t.me/s/lead?before=5"]
    five, six, seven = got.posts
    assert (five.id, five.views, five.day, five.media) == (5, 1200, DAY - timedelta(days=10), {"photo"})
    assert five.text == "Котел шумит?\nТри причины:накипьи воздух & грязь"
    assert (six.media, seven.media, seven.text) == ({"poll"}, {"video"}, "")


def test_record_without_a_day_and_the_same_page_again():
    page = '<div class="tgme_widget_message" data-post="lead/4">без даты</div>' + message(5) + message(6)
    got, asked = telegram(page, page, page)
    assert [p.id for p in got.posts] == [5, 6] and len(asked) == 2


def test_quoted_record_is_not_the_text_of_the_answer():
    quote = ('<a class="tgme_widget_message_reply" href="https://t.me/lead/1">'
             '<div class="tgme_widget_message_author">Котлы</div>'
             '<div class="tgme_widget_message_text js-message_reply_text">Прежняя запись</div></a>')
    got, _ = telegram(message(8, text='Ответ <a href="#">здесь</a>, смотрите', extra=quote)
                      + message(9, text=None, extra=quote[:-4]) + message(10, text="Новая запись"))
    assert [p.text for p in got.posts] == ["Ответ здесь, смотрите", "", "Новая запись"]


def test_service_records_and_reposts():
    service = ('<div class="tgme_widget_message service_message" data-post="lead/8">'
               '<div class="tgme_widget_message_text">Канал создан</div>'
               '<time datetime="2026-12-01T10:00:00+00:00"></time></div>')
    foreign = message(9, "850K", extra='<a class="tgme_widget_message_forwarded_from">Чужой</a>')
    got, _ = telegram(message(7, text="Свое") + service + foreign)
    assert [(p.id, p.text, p.foreign) for p in got.posts] == [(7, "Свое", False), (9, "Как выбрать котел", True)]


def test_pages_go_back_until_the_window_ends():
    days = {40: 5, 41: 4, 38: 60, 39: 50, 36: 95, 37: 80, 35: 96}
    one = {n: message(n, day=ago(d)) for n, d in days.items()}
    got, asked = telegram(one[40] + one[41], one[38] + one[39], one[36] + one[37], one[35])
    assert [u.partition("?")[2] for u in asked] == ["", "before=40", "before=38"]
    assert len(got.posts) == 6
    _, asked = telegram(message(1) + message(2))
    assert len(asked) == 1  # первая запись канала: раньше ничего нет
    _, asked = telegram(*[message(1000 - n) for n in range(nr.TG_PAGES + 3)])
    assert len(asked) == nr.TG_PAGES


def test_channel_without_open_posts_and_silent_telegram():
    lost = ProbeError("timeout", "долго")
    assert telegram("<html></html>")[0].status == "closed"
    got, asked = telegram(lost, lost)
    assert got.status == "no_data" and len(asked) == 2
    got, _ = telegram(lost, message(1))
    assert got.status == "ok" and len(got.posts) == 1  # вторая попытка
    got, _ = telegram(message(30), lost, lost)
    assert got.status == "ok" and [p.id for p in got.posts] == [30]


def test_time_is_over():
    fetch, asked = site(message(1))
    assert nr.read_telegram("lead", SINCE, fetch, time.monotonic() - 1).status == "no_data" and asked == []


# ---------- ВКонтакте ----------

def record(number, views=100, days=10, text="Как выбрать котел", **kw):
    at = datetime.combine(DAY - timedelta(days=days), datetime.min.time(), nr.MSK) + timedelta(hours=12)
    return {"id": number, "date": int(at.timestamp()), "text": text, "views": {"count": views}, **kw}


def api(group, *walls):
    """ВКонтакте: ответ groups.getById и страницы стены (список записей или номер отказа)."""
    calls, left = [], list(walls)

    def handle(request):
        method = request.url.path.rpartition("/")[2]
        calls.append((method, dict(urllib.parse.parse_qsl(request.content.decode()))))
        said = group if method == "groups.getById" else left.pop(0)
        if type(said) is int:
            return httpx.Response(200, json={"error": {"error_code": said, "error_msg": KEY}})
        said = said if method == "groups.getById" else {"count": 999, "items": said}
        return httpx.Response(200, json={"response": said})

    return httpx.MockTransport(handle), calls


def vk(group, *walls):
    transport, calls = api(group, *walls)
    return nr.read_vk("kotly", SINCE, KEY, FAR, transport), calls


OPEN = {"groups": [{"id": 7, "is_closed": 0}]}


def test_vk_records():
    got, calls = vk(OPEN, [record(1, is_pinned=1), record(2, copy_history=[{}]), record(3, marked_as_ads=1),
                           record(4, attachments=[{"type": "photo"}, {"type": "link"}]),
                           {**record(5, text=None), "views": None}, record(6, text="Скидка. Реклама. ООО Котел")])
    assert (got.status, got.link) == ("ok", "https://vk.com/wall-7_")
    assert [(p.id, p.foreign, p.paid, p.views) for p in got.posts] == [(2, True, False, 100), (3, False, True, 100),
                                                                       (4, False, False, 100), (5, False, False, None),
                                                                       (6, False, True, 100)]
    assert got.posts[2].media == {"photo"} and got.posts[2].day == DAY - timedelta(days=10) and got.posts[3].text == ""
    assert [c[1].get("offset") for c in calls] == [None, "0"]
    assert calls[1][1]["owner_id"] == "-7" and calls[1][1]["filter"] == "owner"  # записи людей не читаем


def test_vk_second_page_only_when_the_window_is_not_covered():
    full = [record(1000 - n, days=20) for n in range(vk_reader.PAGE)]
    got, calls = vk(OPEN, full, [record(1, days=30)])
    assert len(got.posts) == vk_reader.PAGE + 1 and [c[1].get("offset") for c in calls[1:]] == ["0", "100"]
    _, calls = vk(OPEN, [*full[1:], record(1, days=95)])
    assert len(calls) == 2
    got, _ = vk(OPEN, full, 6, 6)
    assert got.status == "ok" and len(got.posts) == vk_reader.PAGE  # вторая страница не ответила: хватит первой


@pytest.mark.parametrize("group, walls, status", [
    ({"groups": []}, [], "not_group"), (100, [], "not_group"), (5, [], "no_key"), (10, [], "no_data"),
    ({}, [], "no_data"), ({"groups": [{"id": 0}]}, [], "no_data"),
    ({"groups": [{"id": 7, "is_closed": 1}]}, [], "closed"),
    ({"groups": [{"id": 7, "deactivated": "banned"}]}, [], "closed"),
    (OPEN, [15], "closed"), (OPEN, [27], "no_key"), (OPEN, [10, 10], "no_data")])
def test_vk_refusals(group, walls, status):
    assert vk(group, *walls)[0].status == status


# ---------- сравнение ----------

def test_hits_are_compared_with_the_usual_post():
    usual = [post(n, 400) for n in range(1, 12)]
    odd = [post(20, 800), post(21, 799), post(22, 9000, foreign=True), post(23, 9000, paid=True),
           post(24, 9000, "Розыгрыш: подпишись"), post(25, 9000, days=1), post(26, 9000, days=91), post(27, None),
           post(28, 1600, days=2), post(29, 1600, days=90)]
    median, fair, hits = nr.compared(usual + odd, DAY)
    assert median == 400 and [p.id for p in hits] == [28, 29, 20]
    assert {p.id for p in fair} == {*range(1, 12), 20, 21, 28, 29}


def test_small_channels_and_short_history():
    ads = [post(100 + n, 1000, paid=True) for n in range(20)]
    assert nr.compared([post(n, 1000) for n in range(9)] + ads, DAY)[0] == 0
    assert nr.compared([post(n, 100) for n in range(10)] + ads, DAY)[0] == 100  # реклама обычной записью не бывает
    median, _, hits = nr.compared([post(n, 40) for n in range(9)] + [post(50, 499), post(51, 500)], DAY)
    assert median == 40 and [p.id for p in hits] == [51]
    assert nr.compared([post(n, 0) for n in range(9)] + [post(9, 700)], DAY)[2][0].id == 9  # ноль просмотров не делит


@pytest.mark.parametrize("text", ["Реклама. ООО Ромашка, erid: 2Vt", "Скидка\n\n реклама \n", "Пост на правах рекламы",
                                  "Котлы #реклама", "Рекламодатель ООО Ромашка"])
def test_paid_posts(text):
    assert nr._PAID.search(text)


def test_story_about_advertising_is_not_paid():
    assert not nr._PAID.search("Реклама в Директе съела бюджет: три причины") and not nr._PAID.search("перидот")


@pytest.mark.parametrize("text, contest", [
    ("Большой розыгрыш котла", True), ("Разыгрываем насос", True), ("Выиграйте котел", True), ("Гивэвей!", True),
    ("Итоги нашего летнего конкурса", True), ("Участвуйте в конкурсе", True), ("Объявляем конкурс", True),
    ("Как выиграть суд у застройщика", False), ("Конкурсный управляющий забрал дом", False),
    ("Победитель тендера не вышел на объект", False), ("Условия, при которых котел шумит", False)])
def test_contest_is_not_a_topic_but_a_lawsuit_is(text, contest):
    assert bool(nr._CONTEST.search(text)) is contest


def test_words_leave_without_people_links_and_nicks():
    title, rest = nr.said("Мастер Иван Петров: котел шумит https://a.ru/x\n\n@kotly_msk\n"
                          "Пишите ivan@mail.ru или +7 916 123-45-67")
    assert "Петров" not in title and title.endswith("котел шумит")
    assert "kotly" not in rest and "mail" not in rest and "916" not in rest and "Пишите" in rest
    assert nr.said("🔥\n\n \u200b#Котлы на_газе\nдальше") == ("Котлы на_газе", "дальше")
    assert nr.said("\n 🔥 12 \n") is None and nr.said("") is None


@pytest.mark.parametrize("text, want", [
    ("Спросили [id229404|Мельник] о котле", "Спросили о котле"), ("@id229404 (Мельник) ответил", "ответил"),
    ("[id5:bp-1_2|Мельник], котел шумит", ", котел шумит"), ("Пишет @ivan.petrov о котле", "Пишет о котле"),
    ("В [club12|Котлы и печи] обзор", "В Котлы и печи обзор"), ("[https://vk.com/id5|Иван] о котле", "ИМЯ1 о котле"),
    ("[idea.ru|Идеи] для кухни", "Идеи для кухни"), ("В телеграм marina_shop про котлы", "В про котлы"),
    ("Инстаграм reels для салона", "Инстаграм reels для салона"), ("Магазин kotly.shop открылся", "Магазин открылся"),
    ("мой-сайт.рф о котлах", "о котлах"), ("Пишем на Node.js, т.е. быстро", "Пишем на Node.js, т.е. быстро")])
def test_pages_of_people_nicks_and_addresses_leave_nothing(text, want):
    assert nr.said(text) == (want, "")


def test_surname_on_the_next_line_is_hidden():
    assert "Мельник" not in "".join(nr.said("Рассказывает Ольга\nМельник о котлах"))


def test_long_words_are_cut():
    title, rest = nr.said("слово " * 60 + "\n" + "дальше " * 90)
    assert nr.TITLE - 10 < len(title) <= nr.TITLE + 1 and title.endswith("слово…")
    assert nr.REST - 10 < len(rest) <= nr.REST + 1 and rest.endswith("дальше…")
    for size in range(150, 162):  # метка длиннее имени, а длиннее предела скрипт не примет ни одного ответа
        names = "Оля и Аня рассказали " + "слово " * 40
        title, rest = nr.said(names[:size] + "\n" + names + names[:size])
        assert len(title) <= nr.TITLE + 1 and len(rest) <= nr.REST + 1, size


def test_people_on_the_edge_are_hidden_before_the_cut():
    for size in range(nr.TITLE - 30, nr.TITLE + 1):
        start = ("слово " * 40)[:size].rstrip() + " "
        said = " ".join(nr.said(start + "Анна Мельник, +7 916 123-45-67\n" + "дальше " * 20 + start + "Анна Мельник"))
        assert "Мельник" not in said and "+7" not in said and "Анна" not in said, size
    assert nr.said("а" * (nr.TITLE + nr.SPARE + 5)) is None  # одно слово длиннее предела: показывать нечего


def test_people_on_the_edge_of_the_spare_are_hidden_too():
    """Метка короче имени: в плотном списке край запаса после скрытия попадает в показ."""
    people = "Анна Мельник, Павел Зайцев, Ольга Кузнецова, Игорь Соколов, +7 916 123-45-67, "
    for size in range(80):
        names = ("слово " * 20)[:size].rstrip() + " " + people * 6
        for said in nr.said(names), nr.said("Окна\n" + names):
            shown = " ".join(said)
            assert not re.search("Мельник|Зайцев|Кузнецов|Соколов|Анна|Павел|Ольга|Игорь|916", shown), (size, shown)


def test_text_that_cannot_be_cleaned_does_not_leave(monkeypatch):
    def leak(*_a, **_k):
        raise nr.labels.Leak(["phone"])

    monkeypatch.setattr(nr.labels.Labels, "hide", leak)
    assert nr.said("Котел шумит") is None


@pytest.mark.parametrize("text, media, want", [
    ("Почему котел шумит?\nтекст", (), {"question", "short"}),
    ("5 причин\nКотел шумит?", ("photo",), {"number", "short", "photo"}),
    ("Причины\n- накипь\n- воздух\n3) насос", (), {"list", "short"}), ("а" * nr.LONG, ("video",), {"long", "video"}),
    ("а" * nr.SHORT, ("poll",), {"poll"}), ("", ("photo",), {"photo"})])
def test_signs(text, media, want):
    assert nr.signs(post(1, text=text, media=frozenset(media))) == want


# ---------- клиент и запуск ----------

def test_client_snapshot():
    usual = [post(n, 100) for n in range(1, 21)]
    loud = [post(50 + n, 1000 + n, "Котел шумит? %d" % n) for n in range(8)]
    club = [*usual, post(60, 2550, "Окна потеют"), post(61, 9000, "")]
    channels = {"big": nr.Source("ok", usual + loud, "https://t.me/big/"), "gone": nr.Source("closed"),
                "small": nr.Source("ok", [post(1, 100)], "https://t.me/small/"),
                "club": nr.Source("ok", club, "https://vk.com/wall-7_")}
    counts = Counter()
    asked = []

    def read(platform, name, since):
        asked.append((platform, name, since))
        return channels[name]

    order = [("telegram", "big"), ("telegram", "small"), ("telegram", "gone"), ("vk", "club")]
    got = nr.client(order, DAY, read, counts)
    assert got["date"] == "2026-12-30" and {s for _, _, s in asked} == {SINCE}
    assert [(s["name"], s["status"], s["posts"], s["median"], s["hits"]) for s in got["sources"]] == [
        ("big", "ok", 28, 100, 8), ("small", "few", 1, 0, 0), ("gone", "closed", 0, 0, 0), ("club", "ok", 22, 100, 2)]
    assert [(p["url"], p["times"]) for p in got["posts"]] == [("https://vk.com/wall-7_60", 25)] + [
        ("https://t.me/big/%d" % n, 10) for n in range(57, 51, -1)]
    assert got["posts"][0] == {
        "url": "https://vk.com/wall-7_60", "platform": "vk", "name": "club", "date": ago(10), "views": 2550,
        "times": 25, "title": "Окна потеют", "text": ""}
    seen = [8, 8, 2.29, 1.21]  # ждали 8 * 8 / 28
    assert got["forms"]["telegram"] == {"posts": 28, "hits": 8, "signs": {
        **{k: [0, 0, 0, 0] for k in nr.SIGNS}, "question": seen, "number": seen, "short": [28, 8, 8, 0]}}
    assert got["forms"]["vk"]["posts"] == 22 and got["forms"]["vk"]["hits"] == 2
    assert counts == {"read_ok": 2, "read_few": 1, "read_closed": 1, "without_text": 1, "posts": 7}


def test_bought_views_are_neither_a_topic_nor_a_form():
    posts = [post(n, 100) for n in range(1, 21)] + [post(30, 1500, "Котел шумит?"), post(31, 1501, "Премьера в банке?")]
    counts = Counter()
    order = [("telegram", "bank"), ("vk", "club")]  # во ВКонтакте запись разносит лента, предела там нет
    got = nr.client(order, DAY, lambda *_a: nr.Source("ok", posts, "https://t.me/a/"), counts)
    assert [(s["posts"], s["hits"]) for s in got["sources"]] == [(21, 1), (22, 2)]
    assert [(p["platform"], p["title"]) for p in got["posts"]] == [
        ("vk", "Премьера в банке?"), ("telegram", "Котел шумит?"), ("vk", "Котел шумит?")]
    assert got["forms"]["telegram"]["hits"] == 1 and counts["bought"] == 1


def test_habit_of_one_channel_is_not_a_reason_for_views():
    """Канал, где фото в каждой записи, набирает чаще другого: по общей куче фото казалось бы причиной."""
    def channel(photo, loud):
        media = frozenset({"photo"} if photo else ())
        return nr.Source("ok", [nr.Post(n, DAY - timedelta(days=9), 5000 if n < loud else 1000, "Слово", media)
                                for n in range(20)], "https://t.me/x/")
    channels = {"lucky": channel(True, 8), "plain": channel(False, 1)}
    got = nr.client([("telegram", "lucky"), ("telegram", "plain")], DAY, lambda _p, name, _s: channels[name], Counter())
    form = got["forms"]["telegram"]
    assert (form["posts"], form["hits"], form["signs"]["photo"]) == (40, 9, [20, 8, 8.0, 0.0])


def test_one_client_does_not_get_more_than_the_limit():
    posts = [post(n, 100) for n in range(1, 21)] + [post(50 + n, 1000) for n in range(6)]
    source = nr.Source("ok", posts, "https://t.me/x/")
    counts = Counter()
    got = nr.client([("telegram", "kanal%d" % n) for n in range(8)], DAY, lambda *_a: source, counts)
    assert len(got["posts"]) == counts["posts"] == nr.TOP


def test_build_without_the_key_still_reads_telegram(monkeypatch):
    fetch, _ = site("".join(message(n, "100" if n < 20 else "1K") for n in range(1, 22)))
    items = [("a", [("vk", "kotly"), ("telegram", "lead")])]
    got = nr.build(items, fetch, lambda: None, today=DAY)
    assert set(got) == {"schema", "items", "counts"} and got["schema"] == 1
    assert got["counts"] == {"clients": 1, "sources": 2, "read_no_key": 1, "read_ok": 1, "posts": 2}
    assert [p["times"] for p in got["items"][0]["posts"]] == [10, 10] and got["items"][0]["slug"] == "a"
    assert got["items"][0]["date"] == DAY.isoformat()
    days = [datetime.now(nr.MSK).date().isoformat()]
    today = nr.build([("a", [("vk", "kotly")])], fetch, lambda: None)["items"][0]["date"]
    assert today in days + [datetime.now(nr.MSK).date().isoformat()]

    def broken():
        raise crypto.CryptoError("нет ключа")

    monkeypatch.setattr(vk_reader, "_saved_key", broken)
    assert nr._key() is None


@pytest.mark.parametrize("odd", [{"date": 10**18}, {"date": -10**14}, {"date": None}, {"attachments": 5}, {"views": 5},
                                 {"views": {"count": "много"}}, {"views": {"count": -1}}, {"id": None}, {"id": 0}])
def test_strange_answer_of_one_channel_does_not_stop_the_others(odd):
    fetch, _ = site(message(1))
    items = [("a", [("vk", "kotly"), ("telegram", "lead")])]
    got = nr.build(items, fetch, lambda: KEY, api(OPEN, [{**record(1), **odd}])[0], DAY)
    assert [s["status"] for s in got["items"][0]["sources"]] == ["no_data", "few"]


def test_long_text_is_read_only_from_the_start():
    assert len(vk(OPEN, [record(1, text="слово " * 3000)])[0].posts[0].text) == nr.TEXT
    assert len(telegram(message(1, text="слово " * 3000))[0].posts[0].text) == nr.TEXT


def test_build_stops_at_the_run_budget(monkeypatch):
    monkeypatch.setattr(nr, "RUN_BUDGET", -1.0)
    fetch, asked = site(message(1))
    items = [("a", [("telegram", "lead"), ("vk", "kotly")])]
    got = nr.build(items, fetch, lambda: KEY, httpx.MockTransport(lambda _r: 1 / 0), DAY)
    assert got["counts"]["read_no_data"] == 2 and asked == []


def test_repository_script_and_server_understand_each_other(tmp_path):
    """Запрос scripts/niche_reach.py принимает сервер, ответ сервера принимает скрипт; имена и пределы у них общие."""
    script = load_script("niche_reach")
    assert {k: v.pattern for k, v in script.NAMES.items()} == {k: v.pattern for k, v in nr.NAMES.items()}
    assert set(script.SIGNS) == set(nr.SIGNS)
    assert (script.TOP, script.RUN_SOURCES, script.TITLE, script.REST) == (
        nr.TOP, nr.RUN_SOURCES, nr.TITLE + 1, nr.REST + 1)
    folder = tmp_path / "content/klient/reach"
    folder.mkdir(parents=True)
    (folder.parent / "brief-public.md").write_text("Услуги", encoding="utf-8")
    (folder / "sources.txt").write_text("telegram lead\ntelegram gone\nvk kotly\n", encoding="utf-8")
    items = nr.parse(json.dumps(script.build_request(tmp_path)[0]))
    assert items == [("klient", [("telegram", "lead"), ("telegram", "gone"), ("vk", "kotly")])]
    page = "".join(message(n, "100" if n < 20 else "1K", text="Совет %d " % n + "слово " * 200) for n in range(1, 22))
    wall = [record(n, 9000 if n == 30 else 90, text="Окна\nтекут") for n in range(10, 31)]

    def fetch(url):
        return page if "/lead" in url else "<html></html>"
    got = nr.build(items, fetch, lambda: KEY, api(OPEN, wall)[0], DAY)
    assert got["counts"] == {"clients": 1, "sources": 3, "read_ok": 2, "read_closed": 1, "posts": 3}
    assert script.check_answer(json.loads(json.dumps(got))) == got


def test_command_line(tmp_path, capsys, monkeypatch):
    answer = {"schema": 1, "items": [{"slug": "klient"}], "counts": {"clients": 1}}
    monkeypatch.setattr(nr, "build", lambda items: answer if items == [("klient", [("vk", "ab")])] else None)
    path = tmp_path / "request"
    path.write_text(ask({"slug": "klient", "sources": [["vk", "ab"]]}), encoding="utf-8")
    assert nr.main(["run", str(path)]) == 0
    assert capsys.readouterr().out == '{"counts":{"clients":1},"items":[{"slug":"klient"}],"schema":1}\n'
    path.write_text(ask({"slug": "klient", "sources": [["vk", "ТАЙНА"]]}), encoding="utf-8")
    assert nr.main(["run", str(path)]) == 2 and nr.main(["run"]) == 2 and nr.main(["run", str(tmp_path / "нет")]) == 2
    path.write_text(ask({"slug": "klient", "sources": [["vk", "ab"]]}), encoding="utf-8")
    assert nr.main(["go", str(path)]) == 2
    said = capsys.readouterr()
    assert said.out == "" and "ТАЙНА" not in said.err and "klient" not in said.err
