"""Раздел (рубрика) WordPress для статей: выбор без человека, выбор сотрудника, публикация. Сайт поддельный."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN
from sqlalchemy import select, text
from test_publishing_wordpress import FakeWordPress, art, make
from test_wp_credentials import FakeSite, connect, owner_with_site, row, unlimit

from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AuditLog
from echo_api.publishing import wp_sections
from echo_api.publishing.base import NotSent, Outgoing, Rejected, UnknownNeedsHuman
from echo_api.publishing.channels import WordPressChannel
from echo_api.publishing.live import LiveSource
from echo_api.publishing.wordpress import WordPressAdapter

H = {"Origin": ORIGIN}
URL = "/api/connections/wordpress"
TRENDUM = {1: ("Без рубрики", "bez-rubriki", 2, 0), 5: ("Новости", "novosti", 60, 0), 7: ("Статьи", "stati", 43, 0)}


def adapter(fake):
    creds = wpc.WordPressCredentials("https://client.example", *fake.expect_auth)
    return WordPressAdapter(creds, marker_secret=b"S" * 32,
                            transport=httpx.MockTransport(fake), resolver=lambda h, p: ["93.184.216.34"])


@pytest.fixture
def site(env):
    fake = FakeSite()
    fake.sections = dict(TRENDUM)
    app.dependency_overrides[wpc.get_checker] = lambda: wpc.Checker(
        lambda creds: WordPressAdapter(creds, marker_secret=b"S" * 32, transport=httpx.MockTransport(fake),
                                       resolver=lambda h, p: ["93.184.216.34"]))
    yield fake
    app.dependency_overrides.pop(wpc.get_checker, None)


# ---- выбор раздела ------------------------------------------------------------------------------------------------

def cat(id_, name, slug="", count=0, parent=0):
    return {"id": id_, "name": name, "slug": slug, "count": count, "parent": parent}


@pytest.mark.parametrize("items, want", [
    ([cat(1, "Без рубрики", "bez-rubriki", 9), cat(7, "Статьи", "stati", 43)], 7),
    ([cat(1, "Новости", "novosti", 90), cat(2, "СТАТЬИ")], 2),                       # меньше записей, но название то
    ([cat(3, "Советы мастера", "blog", 4)], 3),                                      # по адресу
    ([cat(3, "Блог", "%d0%b1%d0%bb%d0%be%d0%b3", 4), cat(4, "Статьи", "stati", 9)], 4),  # полнее
    ([cat(3, "Блог", "blog", 0), cat(4, "Статьи", "stati", 0)], 4),                  # поровну: «Статьи» раньше
    ([cat(3, "Статьи", "a", 2), cat(4, "Статьи", "b", 2)], None),                    # одинаковые: не угадываем
    ([cat(3, "Статьи о ремонте", "remont", 2)], 3),
    ([cat(3, "Статьи о ремонте", "x", 2), cat(4, "Статьи о мебели", "y", 9)], None),
    ([cat(1, "Без рубрики", "uncategorized", 50), cat(2, "Портфолио", "works", 70)], None),
    ([cat(2, "Блогеры", "blogery", 70)], None),                                      # часть слова не считается
    ([], None),
])
def test_pick(items, want):
    assert wp_sections.pick(wp_sections.parse(items)) == want


def test_names_are_plain_text_with_parents_and_cycles_do_not_hang():
    items = [cat(1, "Блог &amp; <b>идеи</b>\x00\u202e", count=1), cat(2, "Ремонт", count=5, parent=1),
             cat(3, "А", parent=4), cat(4, "Б", parent=3), cat(5, "")]
    got = {s["id"]: s["name"] for s in wp_sections.shown(wp_sections.parse(items))}
    assert got[1] == "Блог & <b>идеи</b>" and got[2] == "Блог & <b>идеи</b> / Ремонт"
    assert got[3] == "Б / А" and got[5] == "Без названия"
    assert len(wp_sections.shown(wp_sections.parse([cat(i, "я" * 900) for i in range(1, 401)]))) == wp_sections.LIMIT


@pytest.mark.parametrize("bad", [None, {}, ["x"], [{"id": "7"}], [{"id": True}], [{"id": 0}], [{"id": 2**40}]])
def test_unexpected_list_is_not_a_list(bad):
    assert wp_sections.parse(bad) is None


# ---- чтение с сайта -----------------------------------------------------------------------------------------------

def test_all_pages_are_read_up_to_the_limit():
    fake = FakeSite()
    fake.sections = {i: ("Р%d" % i, "r%d" % i, i, 0) for i in range(1, 151)}
    assert len(adapter(fake).sections()) == 150
    fake.sections = {i: ("Р%d" % i, "r%d" % i, i, 0) for i in range(1, 500)}
    got = adapter(fake).sections()
    assert len(got) == 300 and min(s["count"] for s in got) == 200


@pytest.mark.parametrize("fail", ["connect", 500, 403, "html"])
def test_unreadable_list_is_none(fail):
    fake = FakeSite()
    fake.sections, fake.fail_get = dict(TRENDUM), fail
    assert adapter(fake).sections() is None


# ---- подключение и выбор сотрудника -------------------------------------------------------------------------------

def section(web):
    return web.get(URL).json()["section"]


def choose(web, section_id, **params):
    return web.put(URL + "/section", json={"section_id": section_id}, params=params, headers=H)


def test_new_connection_finds_the_section(web, db, gw, site):
    owner_with_site(web)
    body = connect(web).json()
    assert body["section"] == {"source": "auto", "id": 7, "name": "Статьи"}
    assert [s["id"] for s in body["sections"]] == [5, 7, 1]


def test_no_section_found_and_no_list_do_not_stop_the_connection(web, db, gw, site):
    owner_with_site(web)
    site.sections = None
    body = connect(web).json()
    assert body["status"] == "connected" and body["sections"] is None
    assert body["section"] == {"source": "auto", "id": None, "name": None}
    site.sections = dict(TRENDUM)  # сайт ответил на следующей проверке: ищем снова
    unlimit(db)
    assert web.post(URL + "/check", headers=H).json()["section"]["id"] == 7


def test_old_connection_without_a_choice_is_left_alone(web, db, gw, site):
    """Подключенные до миграции: ни проверка, ни повторное разрешение раздел за человека не выбирают."""
    owner_with_site(web)
    connect(web)
    db.execute(text("UPDATE wp_credential SET section_id = NULL, section_name = NULL, "
                    "section_source = NULL, sections = NULL"))
    unlimit(db)
    none = {"source": None, "id": None, "name": None}
    checked = web.post(URL + "/check", headers=H).json()
    assert checked["section"] == none and len(checked["sections"]) == 3
    unlimit(db)
    assert connect(web).json()["section"] == none
    assert LiveSource(b"S" * 32).get(db, row(db).client_id, "site")._section_id is None


def test_choice_of_a_person_survives_check_and_reconnect(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    assert choose(web, 5).json()["section"] == {"source": "manual", "id": 5, "name": "Новости"}
    unlimit(db)
    site.sections[5] = ("Новости компании", "novosti", 61, 0)
    assert web.post(URL + "/check", headers=H).json()["section"]["name"] == "Новости компании"
    del site.sections[5]  # удалили на сайте: другой раздел молча не подставляем
    unlimit(db)
    assert web.post(URL + "/check", headers=H).json()["section"]["id"] == 5
    unlimit(db)
    assert connect(web).json()["section"]["id"] == 5
    assert choose(web, None).json()["section"] == {"source": "manual", "id": None, "name": None}
    unlimit(db)
    assert web.post(URL + "/check", headers=H).json()["section"] == {"source": "manual", "id": None, "name": None}
    detail = [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.action == "wordpress.section")
                                           .order_by(AuditLog.id))]
    assert detail == [{"section_id": 5}, {"section_id": None}]


def test_found_section_removed_on_site_is_searched_again(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    del site.sections[7]
    site.sections[8] = ("Блог", "blog", 1, 0)
    unlimit(db)
    assert web.post(URL + "/check", headers=H).json()["section"] == {"source": "auto", "id": 8, "name": "Блог"}


def test_found_section_outside_a_cut_list_is_kept(web, db, gw, site):
    """Разделов больше, чем читаем: «нет в списке» еще не значит «нет на сайте»."""
    owner_with_site(web)
    connect(web)
    site.sections = {i: ("Р%d" % i, "r%d" % i, 1000 + i, 0) for i in range(100, 400)}
    unlimit(db)
    got = web.post(URL + "/check", headers=H).json()
    assert got["section"] == {"source": "auto", "id": 7, "name": "Статьи"} and len(got["sections"]) == 300


def test_other_install_and_new_connection_search_again(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    choose(web, 5)
    unlimit(db)
    assert connect(web, path="/blog").json()["section"]["id"] == 7  # другой WordPress: номера разделов другие
    choose(web, 5)
    assert web.delete(URL, headers=H).status_code == 200
    stored = row(db)
    assert (stored.section_id, stored.section_name, stored.section_source, stored.sections) == (None,) * 4
    unlimit(db)
    assert connect(web).json()["section"] == {"source": "auto", "id": 7, "name": "Статьи"}


def test_site_change_forgets_the_section(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    assert web.put("/api/site", json={"url": "other.example", "engine": "wordpress"}, headers=H).status_code == 200
    stored = row(db)
    assert stored.reason == "site_changed"
    assert (stored.section_id, stored.section_name, stored.section_source, stored.sections) == (None,) * 4


def test_refused_choices(web, db, gw, site):
    owner_with_site(web)
    assert (choose(web, 7).status_code, choose(web, 7).json()) == (409, {"error": "not_connected"})
    shown = connect(web).json()["version"]
    before = len(site.requests)
    assert (choose(web, 999).status_code, choose(web, 999).json()) == (422, {"error": "section_unknown"})
    assert choose(web, 0).status_code == 422
    assert choose(web, 5, expected="2020-01-01T00:00:00+00:00").status_code == 409
    assert section(web)["id"] == 7
    assert choose(web, 5, expected=shown).status_code == 200
    assert len(site.requests) == before  # выбор на сайт не ходит


def test_only_owner_chooses(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert choose(web, 5).status_code == 403 and section(web)["id"] == 7


def test_two_clients_with_the_same_site_keep_their_own_sections(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False, base_url=web.base_url)
    owner_with_site(other)
    connect(other)
    assert choose(other, 5).json()["section"]["id"] == 5
    assert (section(web)["id"], section(other)["id"]) == (7, 5)


# ---- публикация ---------------------------------------------------------------------------------------------------

def posted(fake):
    return [json.loads(r.content) for r in fake.requests if r.method == "POST"]


def article(section_id):
    a = art()
    return type(a)(key=a.key, slug=a.slug, title=a.title, html=a.html, section_id=section_id)


def test_post_goes_to_the_section_and_without_choice_nothing_is_sent():
    fake = FakeWordPress()
    fake.sections = dict(TRENDUM)
    make(fake).publish(article(7))
    assert posted(fake)[0]["categories"] == [7]
    make(fake).publish(article(None))
    assert "categories" not in posted(fake)[1]
    assert sum("/categories" in r.url.path for r in fake.requests) == 1


def test_missing_section_is_refused_before_the_post():
    fake = FakeWordPress()
    fake.sections = dict(TRENDUM)
    with pytest.raises(Rejected, match="больше нет"):
        make(fake).publish(article(99))
    assert posted(fake) == [] and fake.posts == []


@pytest.mark.parametrize("fail, error", [("connect", NotSent), (500, NotSent), (429, NotSent), (403, Rejected),
                                         ("html", NotSent)])
def test_unchecked_section_never_creates_a_post(fail, error):
    fake = FakeWordPress()
    fake.sections, fake.fail_get = dict(TRENDUM), fail
    with pytest.raises(error, match="раздел|429|не установлено|площадка отказала"):
        make(fake).publish(article(7))
    assert posted(fake) == []


@pytest.mark.parametrize("code", [401, 403, 404])
def test_closed_sections_are_named_in_the_reason(code):
    fake = FakeWordPress()
    fake.sections, fake.fail_get = dict(TRENDUM), code
    with pytest.raises(Rejected, match=r"раздел для статей: сайт не дал его прочитать.*HTTP %d" % code):
        make(fake).publish(article(7))
    assert posted(fake) == []


def saved_with(fake, got, gone=False, then=None):
    """Сайт сохраняет запись с рубриками got. gone: раздел удалили сразу после проверки; then: ответ сайта дальше."""
    real = fake._post

    def post(request):
        answer = real(request).json()
        if gone:
            fake.sections.pop(7)
        fake.fail_get = then
        return httpx.Response(201, json={**answer, **({} if got is None else {"categories": got})})
    fake._post = post


@pytest.mark.parametrize("got, gone", [([], True), ([], False), ([1], True)])
def test_article_that_lost_its_section_goes_to_a_person(got, gone):
    """Раздел удалили между проверкой и записью: WordPress молча выпускает запись без него."""
    fake = FakeWordPress()
    fake.sections = dict(TRENDUM)
    saved_with(fake, got, gone)
    with pytest.raises(UnknownNeedsHuman, match="без раздела") as e:
        make(fake).publish(article(7))
    assert (e.value.external_id, e.value.url) == ("10", fake.posts[0]["link"]) and len(fake.posts) == 1


@pytest.mark.parametrize("got, then", [([7], None), ([1, 7], None), ([70], None), (None, None), ("7", None),
                                       ([70], "connect"), ([70], 403), ([70], 500), ([70], 404)])
def test_section_in_place_or_unknown_is_not_a_loss(got, then):
    """70: перевод раздела от плагина языков. Сайт молчит после записи: ничего не утверждаем."""
    fake = FakeWordPress()
    fake.sections = dict(TRENDUM)
    saved_with(fake, got, then=then)
    assert make(fake).publish(article(7)).external_id == "10"


def test_without_a_section_the_answer_is_not_compared():
    fake = FakeWordPress()
    fake.sections = dict(TRENDUM)
    saved_with(fake, [])
    assert make(fake).publish(article(None)).external_id == "10"


def test_section_comes_from_the_same_reading_as_the_access(web, db, gw, site):
    """Сайт сменили, пока открывался адаптер: доступ и раздел остаются от одной установки."""
    owner_with_site(web)
    connect(web)
    client_id = row(db).client_id

    def opened(creds):
        with session_factory()() as other:
            other.execute(text("UPDATE wp_credential SET section_id = 5"))
            other.commit()
        db.expire_all()
        return adapter(site)

    assert LiveSource(b"S" * 32, adapter_factory=opened).get(db, client_id, "site")._section_id == 7


def test_redirect_on_the_section_check_names_the_reason():
    """Причина та же, что у записи: сотруднику нужен точный адрес сайта, а не код ответа."""
    fake = FakeWordPress()
    fake.sections, fake.fail_get = dict(TRENDUM), 301
    with pytest.raises(Rejected, match="укажите точный адрес сайта"):
        make(fake).publish(article(7))
    assert posted(fake) == []


@pytest.mark.parametrize("body", [[], {}, {"id": "7"}, {"id": True}])
def test_section_answer_without_an_id_is_not_a_success(body):
    fake = FakeWordPress()
    fake._sections = lambda path, q: httpx.Response(200, json=body)
    fake.sections = dict(TRENDUM)
    with pytest.raises(NotSent, match="не разобран"):
        make(fake).publish(article(7))
    assert posted(fake) == []


def test_publisher_takes_the_saved_section(web, db, gw, site):
    owner_with_site(web)
    connect(web)
    channel = LiveSource(b"S" * 32, adapter_factory=lambda creds: adapter(site)).get(db, row(db).client_id, "site")
    channel.publish(Outgoing(key="echo-1-1", channel="site", slug="kak-vybrat", title="Т", body="<p>т</p>",
                             published_on="2026-12-23"))
    assert posted(site)[0]["categories"] == [7]


# ---- страницы под отрасли (docs/STRATEGY.md, раздел 5а) ------------------------------------------------------------

@pytest.mark.parametrize("items, want", [
    ([cat(7, "Статьи", "stati", 43), cat(9, "ОТРАСЛИ", "x")], 9),
    ([cat(9, "Решения", "otrasli")], 9),                                             # по адресу
    ([cat(8, "Для кого", "dlya-kogo", 5), cat(9, "Отрасли", "otrasli", 0)], None),   # подходят две: не угадываем
    ([cat(8, "Новости отрасли", "novosti-otrasli", 90)], None),                      # похожее название не берем
    ([cat(7, "Статьи", "stati", 43)], None),
    ([], None),
])
def test_pick_segment(items, want):
    assert wp_sections.pick_segment(wp_sections.parse(items)) == want


def outgoing(segment):
    return Outgoing(key=art().key, channel="site", slug="s", title="Т", body="<p>x</p>", published_on="2026-12-29",
                    segment=segment)


@pytest.mark.parametrize("segment, on_site, want", [
    ("логистика", True, [9]),   # рубрика «Отрасли» есть
    ("логистика", False, [7]),  # нет: туда же, куда статьи
    ("", True, [7]),            # обычная статья в «Отрасли» не попадает
])
def test_industry_page_goes_to_its_section(segment, on_site, want):
    fake = FakeWordPress()
    fake.sections = {**TRENDUM, **({9: ("Отрасли", "otrasli", 0, 0)} if on_site else {})}
    WordPressChannel(make(fake), "https://client.example", section_id=7).publish(outgoing(segment))
    assert posted(fake)[0]["categories"] == want


def test_industry_page_on_site_without_article_section():
    fake = FakeWordPress()
    fake.sections = {1: TRENDUM[1]}
    WordPressChannel(make(fake), "https://client.example").publish(outgoing("логистика"))
    assert "categories" not in posted(fake)[0]


def test_industry_page_goes_out_when_the_list_is_unreadable(monkeypatch):
    fake = FakeWordPress()
    fake.sections = dict(TRENDUM)
    site = make(fake)
    monkeypatch.setattr(site, "sections", lambda deadline=None: None)
    WordPressChannel(site, "https://client.example", section_id=7).publish(outgoing("логистика"))
    assert posted(fake)[0]["categories"] == [7]
