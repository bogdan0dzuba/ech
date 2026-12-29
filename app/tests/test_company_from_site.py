"""Анкета пуста, а сведения собраны с сайта (Refs #1206, #1316): черновик виден сотруднику и клиенту как «подтвердите»,
типовые главные без страницы «Услуги» дают услуги, причина пустой анкеты читается в сводке сервера кодами."""
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from helpers import sign_in
from sqlalchemy import event, select, update
from test_company_draft import FACTS
from test_company_profile import MAIN, H, brief_data, confirm, get, owner, refresh, tools  # noqa: F401 - фикстуры
from test_site_plan_api import FakeTools, expire, save_site
from test_sites_overview import join, make

from echo_api import (
    audit_crawl,
    client_analysis,
    client_progress,
    company_extract,
    numbers_summary,
    page_capture,
    site_probe,
)
from echo_api import company_draft as cd
from echo_api import company_profile_service as cps
from echo_api import site_plan_service as svc
from echo_api import sites_overview as so
from echo_api.main import app
from echo_api.models import AppUser, Brief, Client, CompanyProfileDraft, CompanyProfileRun, Site, SitePlan, now

ABOUT = "Мы шьем шторы на заказ и помогаем подобрать ткань под интерьер квартиры или офиса."
CARDS = {"/": """<h1>Шторы на заказ</h1><p>%s</p>
<h2>Услуги ателье</h2><h3>Пошив штор</h3><p>Любая ткань.</p><h4>Подгиб низа</h4><h3>Установка карнизов</h3>
<h2>Наши преимущества</h2><h3>Свой раскройный стол</h3>""" % ABOUT}


def page(body, nav="", foot=""):
    return ('<!doctype html><html lang="ru"><head><title>Ателье</title></head><body>'
            "<header><nav><ul>%s</ul></nav></header><main>%s</main><footer>%s</footer>"
            "</body></html>" % (nav, body, foot))


def crawl(routes, nav="", foot="<p>г. Казань, ул. Мира, 5</p>", probe=None, truncated=False):
    """Настоящий обход вымышленного сайта без сети."""
    def fetch(url, limit):
        body = routes.get(urlsplit(url).path or "/")
        return site_probe.Response(url, 200 if body else 404, [("content-type", "text/html; charset=utf-8")],
                                   page(body or "", nav, foot).encode(), truncated, [], 1)

    probe = probe or {"status": "ok", "url": "https://shop.ru/", "final_url": "https://shop.ru/",
                      "response": {"status": 200}, "sitemap": {"status": "no_data"}}
    return audit_crawl.crawl(probe, detail=True, order=company_extract.profile_order, capture="profile", fetch=fetch,
                             sleep=lambda *_: None)


def extract(routes, **kw):
    facts = company_extract.extract(crawl(routes, **kw)["captures"])["facts"]
    return {f: [(x["value"], x["status"], x["rule"]) for x in facts if x["field"] == f] for f in cd.REQUIRED}


# ---------------------------------------------------------------- правила извлечения

def test_page_that_was_not_downloaded_whole_is_marked_as_cut():
    """Последний ответ такой страницы мог прочитаться без своего «только постоянным клиентам»."""
    for truncated in (False, True):
        assert {c["cut"] for c in crawl(CARDS, truncated=truncated)["captures"]} == {truncated}


def test_service_cards_under_section_heading():
    got = extract(CARDS)
    assert got["services"] == [(v, "found", "service_cards") for v in ("Пошив штор", "Установка карнизов")]
    assert [v for v, _, _ in got["regions"]] == ["Казань"] and got["company"]


@pytest.mark.parametrize("head", ["Наши услуги", "Чем мы занимаемся", "Виды работ", "Направления деятельности"])
def test_section_headings(head):
    assert [v for v, _, _ in extract({"/": "<h1>Ателье</h1><h2>%s</h2><h3>Пошив штор</h3>" % head})["services"]] == [
        "Пошив штор"]


@pytest.mark.parametrize("head", [
    "Услуги партнеров", "Что мы предлагаем", "Мы предлагаем", "Наши услуги выбирают", "Услуги для кого",
    "Наши преимущества", "Какие услуги вам нужны?", "Услуги нужны срочно?"])
def test_other_sections_give_no_services(head):
    assert extract({"/": "<h1>Ателье</h1><h2>%s</h2><h3>Пошив штор</h3>" % head})["services"] == []


NAV = "".join('<li><a href="/%s/">%s</a></li>' % kv for kv in (
    ("shtory", "Пошив штор"), ("komanda", "Команда"), ("akcii", "Акции"), ("kontakty", "Контакты"),
    ("kak", "Как мы шьем")))
MENU = {"/": "<h1>Ателье</h1><p>%s</p>" % ABOUT, "/shtory/": "<h1>Пошив штор</h1>",
        "/komanda/": "<h1>Наша команда</h1>", "/akcii/": "<h1>Акции</h1>",
        "/kontakty/": "<h1>Контакты</h1>", "/kak/": "<h1>Как мы шьем</h1>"}


def test_menu_pages_are_only_suggested_and_only_without_other_signs():
    assert extract(MENU, nav=NAV)["services"] == [("Пошив штор", "suggested", "menu_page")]
    both = {**MENU, "/": CARDS["/"], "/shtory/": "<h1>Чистка ковров</h1>"}
    assert {r for _, _, r in extract(both, nav=NAV)["services"]} == {"service_cards"}


def test_cards_end_at_service_heading_of_the_same_level():
    """Конструкторы ставят всем блокам один уровень: после «Этапы работы» идут не услуги."""
    for stop in ("Наша команда", "Этапы работы", "Отзывы клиентов", "Оставьте заявку", "Почему мы", "Полезные статьи"):
        body = "<h1>Ателье</h1><h2>Наши услуги</h2><h3>Пошив штор</h3><h3>%s</h3><h3>Раскрой кожи</h3>" % stop
        assert [v for v, _, _ in extract({"/": body})["services"]] == ["Пошив штор"], stop


def test_call_among_cards_is_skipped_and_section_goes_on():
    body = "<h1>Ателье</h1><h2>Наши услуги</h2><h3>Пошив штор</h3><h3>Бесплатный замер</h3><h3>Чистка ковров</h3>"
    assert [v for v, _, _ in extract({"/": body})["services"]] == ["Пошив штор", "Чистка ковров"]


REAL = ["Аудит договоров", "Защита персональных данных", "Регистрация фирм", "Тендерное сопровождение",
        "Сопровождение тендеров", "Размещение в СМИ", "Фото на документы", "Возврат налогов", "Гарантийный ремонт",
        "Поиск сотрудников", "Запись песен", "Обмен валюты", "Получение лицензии", "Команда аниматоров",
        "Перевод документов", "Корзина цветов", "Фотографии на документы", "Блог под ключ",
        "Соглашение о разделе имущества", "Заявка на кредит", "Антикоррупционный аудит", "Работа со СМИ",
        "Персонал на мероприятие", "Врачи на дом", "Фото для каталога", "Фото и видеосъемка", "Фото-видео услуги",
        "Видео на заказ", "Корпоративное видео", "Магазины под ключ", "Банковская гарантия", "Домашний персонал",
        "Поиск клиентов", "Профессиональная уборка",
        "Врач-терапевт", "Врач-стоматолог", "Задать вопрос юристу"]


@pytest.mark.parametrize("name", REAL)
def test_service_with_office_word_inside_stays_a_service(name):
    """Служебное слово внутри названия ничего не значит: ни услуга, ни следующие за ней не пропадают."""
    body = "<h1>Бюро</h1><h2>Наши услуги</h2><h3>%s</h3><h3>Пошив штор</h3>" % name
    assert [v for v, _, _ in extract({"/": body})["services"]] == [name, "Пошив штор"]
    nav = '<li><a href="/x/">%s</a></li>' % name
    routes = {"/": "<h1>Бюро</h1>", "/x/": "<h1>%s</h1>" % name}
    assert [v for v, _, _ in extract(routes, nav=nav)["services"]] == [name]


@pytest.mark.parametrize("name", [
    "Фото наших работ", "Галерея работ", "Команда клиники", "Врачи и специалисты", "Онлайн-запись", "Заявка на расчет",
    "Условия оплаты", "Возврат товара", "Публичная оферта", "Пользовательское соглашение", "Калькулятор стоимости",
    "Полезная информация", "Основные преимущества", "Основные этапы работы", "Часто задаваемые вопросы",
    "Ответы на вопросы", "Остались вопросы", "Заказать обратный звонок", "Мастера салона",
    "Политика конфиденциальности", "Фото до и после", "Подарочные сертификаты", "Дипломы и сертификаты",
    "Банковские реквизиты", "Статьи и обзоры", "Открытые вакансии", "Калькулятор ремонта", "Рассрочка без процентов",
    "Рассрочка на 12 месяцев", "Гарантия на работы", "Наши магазины в Москве", "Ведущие специалисты",
    "Врачи-стоматологи", "Команда врачей", "Команда юристов", "Наша дружная команда", "Мастера нашего салона",
    "Квалифицированный персонал", "Стать партнером", "Расписание врачей", "Расписание приема", "Запись на прием",
    "Блог о ремонте", "Условия сотрудничества", "История компании", "Главный врач", "Задать вопрос"])
def test_office_heading_ends_the_section(name):
    """И из меню такая страница услугой не предлагается."""
    body = "<h1>Салон</h1><h2>Наши услуги</h2><h3>Маникюр</h3><h3>%s</h3><h3>Анна Петрова</h3>" % name
    assert [v for v, _, _ in extract({"/": body})["services"]] == ["Маникюр"]
    routes = {"/": "<h1>Салон</h1>", "/x/": "<h1>%s</h1>" % name}
    assert not extract(routes, nav='<li><a href="/x/">%s</a></li>' % name).get("services")


@pytest.mark.parametrize("name", ["Противодействие коррупции", "Раскрытие информации", "Обработка персональных данных",
                                  "Cookies", "Режим работы", "Тендеры", "Мы в СМИ", "Рассрочка", "Казань", "Наши цены",
                                  "Франшиза", "Калькулятор", "Оптовикам", "Наши специалисты", "Обмен и возврат",
                                  "Условия работы", "Бренды", "Договор", "Фотографии"])
def test_menu_service_pages_are_not_suggested(name):
    nav = '<li><a href="/x/">%s</a></li>' % name
    assert extract({"/": "<h1>Ателье</h1>", "/x/": "<h1>%s</h1>" % name}, nav=nav)["services"] == []


def test_menu_suggestion_needs_top_level_page_linked_from_menu():
    nav = '<li><a href="/shtory/len/">Шторы из льна</a></li>'
    routes = {"/": '<h1>Ателье</h1><p><a href="/chehly/">Чехлы</a></p>', "/chehly/": "<h1>Чехлы для мебели</h1>",
              "/shtory/len/": "<h1>Шторы из льна</h1>"}
    pages = [c["path"] for c in crawl(routes, nav=nav)["captures"]]
    assert {"/chehly/", "/shtory/len/"} <= set(pages)  # страницы прочитаны, но это не пункты меню верхнего уровня
    assert extract(routes, nav=nav)["services"] == []


def test_menu_suggestions_have_a_limit():
    names = ["Пошив штор", "Чистка ковров", "Ремонт мебели", "Глажка белья", "Вышивка гербов", "Печать ткани",
             "Монтаж карнизов", "Окраска кожи", "Перетяжка диванов", "Доставка подушек", "Прокат скатертей",
             "Замер окон"]
    nav = "".join('<li><a href="/p%d/">%s</a></li>' % kv for kv in enumerate(names))
    routes = {"/": "<h1>Ателье</h1>", **{"/p%d/" % i: "<h1>%s</h1>" % n for i, n in enumerate(names)}}
    assert len(extract(routes, nav=nav)["services"]) == company_extract.MAX_MENU_SERVICES


def test_cards_skip_side_headings_and_other_pages():
    side = "<h1>Ателье</h1><h2>Наши услуги</h2><h3>Пошив штор</h3><h3>Контакты</h3>"
    assert [v for v, _, _ in extract({"/": side})["services"]] == ["Пошив штор"]
    nav = '<li><a href="/blog/">Блог</a></li>'
    other = {"/": "<h1>Ателье</h1>", "/blog/": "<h1>Блог</h1><h2>Наши услуги</h2><h3>Обзор тканей</h3>"}
    assert extract(other, nav=nav)["services"] == []


def test_marked_city_becomes_region_once():
    assert [v for v, _, _ in extract(CARDS, foot="<p>г. Киров, город Киров</p>")["regions"]] == ["Киров"]


@pytest.mark.parametrize("text,cities", [
    ("г. Киров, ул. Мира, 3", ["Киров"]), ("Работаем в г. Кирове", ["Киров"]), ("город Орел", ["Орел"]),
    ("г.Клин", ["Клин"]), ("В 2010 г. Владимир открыл цех", []), ("г. Владимир Петров", []), ("Владимир", []),
    ("Пригород Клин", []), ("г. Орёл", ["Орел"]), ("г. Королёв", ["Королев"]), ("Г. Киров", ["Киров"]),
    ("г. Киров Кировская область", ["Киров"]), ("2010-2015 г.г. Владимир", []), ("город Октябрьский район", []),
    ("г. Владимир Петровский", []),
])
def test_marked_city(text, cities):
    assert company_extract.city_marked(text) == cities


# ---------------------------------------------------------------- путь нового клиента

class SiteTools(FakeTools):
    """Обход и извлечение настоящие, подменена только сеть."""

    routes = CARDS

    def crawl(self, result, profile=False):
        out = super().crawl(result)
        return {**out, "captures": crawl(self.routes)["captures"]} if profile else out


def step_of(db, cid):
    client = db.get(Client, cid)
    return next(s for s in client_progress.build(db, client)["steps"] if s["key"] == "company")


def cid_uuid(db):
    return db.scalar(select(Site.client_id))


def test_new_client_with_site_reaches_confirm_without_typing(web, gw, db, tools, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    site = SiteTools()
    app.dependency_overrides[svc.get_tools] = lambda: site
    sign_in(web)
    save_site(web)
    cid = cid_uuid(db)
    assert cps.draft_state(db, cid) == {"state": "ready", "missing": []}
    step = step_of(db, cid)
    assert (step["code"], step["who"], step["state"]) == ("draft_ready", "client", "blocked")
    stage = client_analysis.stages(db, [cid])[cid]["company"]
    assert (stage["state"], stage["reason"]) == ("action", "company_draft_ready")
    assert brief_data(db) == {}  # до нажатия человека анкета пуста
    v = get(web)["version"]
    assert confirm(web, v, v, seen=MAIN).status_code == 200  # одна кнопка, правок нет
    data = brief_data(db)
    assert "Пошив штор" in data["services"] and "Казань" in data["regions"] and data["company"]
    assert step_of(db, cid)["code"] == "not_approved"  # разрешение передать текст автору остается отдельным


def test_staff_project_draft_waits_for_staff(owner, db):  # noqa: F811
    cid = cid_uuid(db)
    db.scalar(select(AppUser)).platform_role = "admin"
    db.commit()
    assert (step_of(db, cid)["code"], step_of(db, cid)["who"]) == ("draft_ready", "team")
    db.delete(db.scalar(select(CompanyProfileDraft)))
    run = db.scalar(select(CompanyProfileRun))
    run.status, run.started_at = "running", now()
    db.commit()
    assert (step_of(db, cid)["code"], step_of(db, cid)["who"]) == ("draft_pending", "system")  # собирает сервер


def test_typed_region_sent_with_confirm_reaches_brief(owner, db):  # noqa: F811
    """Напечатанное без «Добавить» кабинет шлет операцией вместе с подтверждением (№1778)."""
    drop_field(db, "regions")
    v = get(owner)["version"]
    assert confirm(owner, v, v, seen=MAIN, ops=[
        {"op": "add", "field": "regions", "item_id": "n1", "value": "Тверь"}]).status_code == 200
    assert "Тверь" in brief_data(db)["regions"]


# ---------------------------------------------------------------- состояния черновика

def drop_field(db, field):
    row = db.scalar(select(CompanyProfileDraft))
    row.data = {**row.data, "fields": {**row.data["fields"], field: []}}
    db.commit()


def test_gaps_name_missing_fields(owner, db):  # noqa: F811
    cid = cid_uuid(db)
    drop_field(db, "regions")
    assert cps.draft_state(db, cid) == {"state": "gaps", "missing": ["regions"]}
    step = step_of(db, cid)
    assert step["code"] == "draft_gaps" and "не нашлось: регионы." in step["text"]


def test_draft_of_previous_site_does_not_count(owner, db):  # noqa: F811
    cid = cid_uuid(db)
    db.scalar(select(CompanyProfileDraft)).host = "old.example"
    db.commit()
    assert cps.draft_state(db, cid) == {"state": "none", "missing": list(cd.REQUIRED)}
    assert step_of(db, cid)["code"] == "none"
    db.scalar(select(CompanyProfileRun)).host = "old.example"  # и запуск прежнего адреса тоже: новый сайт изучат сами
    db.commit()
    assert cps.draft_state(db, cid)["state"] == "pending"


def test_states_without_draft(owner, db, monkeypatch):  # noqa: F811
    cid = cid_uuid(db)
    db.delete(db.scalar(select(CompanyProfileDraft)))
    run = db.scalar(select(CompanyProfileRun))
    codes, stages = {}, {}
    for status in ("queued", "running", "unavailable", "failed", "done"):
        run.status, run.started_at, run.finished_at = status, now(), now()
        db.commit()
        codes[status] = (cps.draft_state(db, cid)["state"], step_of(db, cid)["code"], step_of(db, cid)["who"])
        stages[status] = [client_analysis.stages(db, [cid])[cid]["company"][k] for k in ("state", "reason")]
    assert stages["running"] == ["running", "company_draft_pending"] and stages["done"] == ["action", "brief_empty"]
    assert stages["unavailable"] == ["action", "company_draft_unread"]
    pending = ("pending", "draft_pending", "system")
    assert codes == {"queued": pending, "running": pending,
                     "unavailable": ("unread", "draft_unread", "client"), "failed": ("none", "none", "client"),
                     "done": ("none", "none", "client")}
    old = CompanyProfileRun(client_id=cid, site_id=run.site_id, host=run.host, trigger=run.trigger,
                            status="unavailable", started_at=now() - timedelta(days=2),
                            finished_at=now() - timedelta(days=2))
    db.add(old)
    db.commit()
    assert cps.draft_state(db, cid)["state"] == "none"  # считается последний запуск, а не прежняя неудача
    db.delete(old)
    run.status, run.started_at = "running", now() - timedelta(hours=1)  # запуск оборван: «собираем» было бы неправдой
    db.commit()
    assert cps.draft_state(db, cid)["state"] == "none"
    db.delete(run)
    db.commit()
    assert cps.draft_state(db, cid)["state"] == "pending"  # досылка возьмет сама
    for flag in ("ECHO_SITE_AUTO_PLAN", "ECHO_SITE_PLAN_SWEEP"):
        monkeypatch.setenv(flag, "off")
        assert cps.draft_state(db, cid)["state"] == "none"
        monkeypatch.setenv(flag, "on")
    plan = db.scalar(select(SitePlan))
    good, plan.result = plan.result, {"status": "no_data", "site_url": plan.site_url, "reason": "Сайт недоступен"}
    db.commit()
    assert not svc.waiting(db, cid, db.scalar(select(Site)))
    assert cps.draft_state(db, cid)["state"] == "unread"  # сайт не открылся, изучение за ним еще не пойдет
    plan.site_url = "https://old.example"
    plan.result = {**plan.result, "site_url": plan.site_url}
    db.commit()
    assert cps.draft_state(db, cid)["state"] == "pending"  # не открылся прежний адрес, а новый проверят
    plan.result, plan.site_url = good, db.scalar(select(Site)).url
    db.commit()
    monkeypatch.setattr(cps.work_access, "enforcing", lambda: True)  # тариф не оплачен: проверка сайта не разрешена
    assert cps.draft_state(db, cid)["state"] == "none"
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "off")
    assert cps.draft_state(db, cid) is None


def test_stopped_project_is_not_promised_reading(owner, db):  # noqa: F811
    """Проект остановлен до первого изучения сайта: досылка его не возьмет, «собираем» было бы неправдой."""
    cid = cid_uuid(db)
    db.delete(db.scalar(select(CompanyProfileDraft)))
    db.delete(db.scalar(select(CompanyProfileRun)))
    db.commit()
    assert cps.draft_state(db, cid)["state"] == "pending"
    db.get(Client, cid).site_off_at = now()
    db.commit()
    assert cps.draft_state(db, cid)["state"] == "none"


def test_cabinet_knows_single_value_fields():
    web = (Path(__file__).resolve().parents[2] / "web/src/companyForm.ts").read_text(encoding="utf-8")
    listed = re.search(r"SINGLE_FIELDS: readonly string\[\] = \[([^\]]*)\]", web).group(1)
    assert set(re.findall(r'"(\w+)"', listed)) == cd.SINGLE_FIELDS


def test_typed_description_replaces_the_one_from_site(owner, db):  # noqa: F811
    """Описание с сайта уже в черновике: второе сервер не принимает, замену по id принимает (№1778)."""
    state = get(owner)
    item = next(f for f in state["fields"] if f["id"] == "company")["items"][0]["id"]
    v = state["version"]
    add = [{"op": "add", "field": "company", "item_id": "n1", "value": "Шьем шторы"}]
    assert confirm(owner, v, v, seen=MAIN, ops=add).status_code == 422
    swap = [{"op": "set_text", "field": "company", "item_id": item, "value": "Шьем шторы"}]
    assert confirm(owner, v, v, seen=MAIN, ops=swap).status_code == 200
    assert "Шьем шторы" in brief_data(db)["company"]


def test_overview_next_step_and_gaps(owner, db, monkeypatch):  # noqa: F811
    cid = cid_uuid(db)
    user = db.scalar(select(AppUser))
    user.platform_role = "admin"
    db.commit()
    monkeypatch.setattr(so.pc, "states", lambda _db, ids, *_: dict.fromkeys(ids, "connected"))
    monkeypatch.setattr(so.stage_mod, "next_action", lambda *_: {"code": "none", "who": "system"})

    def row():
        return next(r for r in owner.get("/api/projects/overview").json()["sites"] if r["id"] == str(cid))

    assert (row()["group"], row()["next"]["code"], row()["next"]["who"]) == ("act", "confirm_company", "me")
    drop_field(db, "services")
    assert row()["next"]["code"] == "complete_company"  # одним нажатием не обойтись: поле надо дописать
    db.delete(db.scalar(select(CompanyProfileDraft)))
    run = db.scalar(select(CompanyProfileRun))
    run.status, run.started_at = "running", now()
    db.commit()
    assert (row()["group"], row()["next"]["code"]) == ("run", "wait_company") and row()["gaps"] == []
    run.status, run.reason = "unavailable", "probe_failed"
    db.commit()
    assert row()["next"]["code"] == "fill_company"
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "off")
    assert row()["next"]["code"] == "fill_company"


def test_waiting_for_site_is_not_a_gap():
    """Сервер еще изучает сайт, а следующий шаг про другое: в «делах сотрудника» анкеты нет, готовый черновик есть."""
    facts = {"hold": None, "has_site": True, "access": "ok", "reviewer": "me",
             "counts": {"articles": {"in_review": 0}}}
    assert so._gaps({**facts, "brief": "wait_company"}, "ask_access") == []
    assert so._gaps({**facts, "brief": "confirm_company"}, "ask_access") == [{"code": "confirm_company", "who": "me"}]


def test_overview_queries_do_not_grow_with_drafts(owner, db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    user = db.scalar(select(AppUser))

    def add(n, tag):
        for i in range(n):
            cid = make(db, url="https://%s%d.example.test" % (tag, i))
            join(db, user.id, cid)
        db.commit()

    def queries():
        seen = []
        hook = lambda *a: seen.append(a[2])  # noqa: E731
        event.listen(db.get_bind(), "before_cursor_execute", hook)
        try:
            assert so.build(db, user)
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", hook)
        return len(seen)

    add(2, "a")
    few = queries()
    add(10, "b")
    assert queries() == few


def test_states_of_two_projects_do_not_mix(owner, db, monkeypatch):  # noqa: F811
    """Черновик и запуск соседа с тем же адресом сайта не попадают в чужой проект."""
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    cid, url = cid_uuid(db), db.scalar(select(Site.url))
    other = make(db, url=url)
    db.commit()
    states = cps.draft_states(db, list(db.scalars(select(Site))))
    assert states[cid]["state"] == "ready" and states[other] == {"state": "pending", "missing": list(cd.REQUIRED)}


# ---------------------------------------------------------------- новые правила для незаполненного черновика

def older(db, **draft):
    run = db.scalar(select(CompanyProfileRun).order_by(CompanyProfileRun.started_at.desc()))
    run.extractor_version = company_extract.EXTRACTOR_VERSION - 1
    for k, v in draft.items():
        setattr(db.scalar(select(CompanyProfileDraft)), k, v)
    db.commit()


def test_new_rules_rerun_incomplete_draft_once(owner, db, tools):  # noqa: F811
    cid, site = cid_uuid(db), db.scalar(select(Site))
    assert not cps.needs_run(db, cid, site)
    older(db)
    assert not cps.needs_run(db, cid, site)  # обязательное и факты есть: ради новой версии сайт не беспокоим
    drop_field(db, "regions")
    assert cps.needs_run(db, cid, site)
    expire(db)
    svc.sweep_once(tools=tools, runner=svc.InlineRunner())
    db.expire_all()
    assert tools.profile_calls == 2 and cps.draft_state(db, cid)["state"] == "ready"
    tools.facts = [f for f in FACTS if f["field"] != "regions"]
    drop_field(db, "regions")
    assert not cps.needs_run(db, cid, site)  # эти правила уже пробовали
    older(db, host="old.example")
    assert not cps.needs_run(db, cid, site)  # черновик не этого запуска: по нему не судим


def test_draft_without_own_facts_is_read_again_before_it_is_confirmed(owner, db, tools):  # noqa: F811
    """Человек подтверждает один раз: примеры работ и вопросы должны ждать его в черновике, а не прийти после."""
    cid, site = cid_uuid(db), db.scalar(select(Site))
    older(db)
    assert not cps.needs_run(db, cid, site)  # опыт есть
    drop_field(db, "experience")
    drop_field(db, "facts")
    assert cps.needs_run(db, cid, site) and cps.draft_state(db, cid)["state"] == "ready"
    expire(db)
    svc.sweep_once(tools=tools, runner=svc.InlineRunner())
    db.expire_all()
    assert tools.profile_calls == 2 and not cps.needs_run(db, cid, site)
    assert db.scalar(select(CompanyProfileDraft)).data["fields"]["experience"]


def test_automatic_rerun_does_not_wipe_what_was_read(owner, db, tools):  # noqa: F811
    """Повтор сервера прочитал меньше (заглушка вместо сайта): собранное остается. Кнопка человека заменяет."""
    cid = cid_uuid(db)
    older(db)
    drop_field(db, "regions")
    tools.facts = [f for f in FACTS if f["field"] == "company"]
    expire(db)
    svc.sweep_once(tools=tools, runner=svc.InlineRunner())
    db.expire_all()
    assert tools.profile_calls == 2 and cps.draft_state(db, cid) == {"state": "gaps", "missing": ["regions"]}
    expire(db)
    assert owner.post("/api/company-profile/refresh", headers=H).status_code in (200, 202)
    db.expire_all()
    assert cps.draft_state(db, cid)["missing"] == ["services", "regions"]


def test_new_rules_do_not_touch_confirmed_draft(owner, db):  # noqa: F811
    older(db, confirmed_at=now())
    drop_field(db, "regions")
    assert not cps.needs_run(db, cid_uuid(db), db.scalar(select(Site)))


def test_confirmed_client_without_own_facts_is_read_again_once(owner, db, tools):  # noqa: F811
    """Статьям нужны сведения компании: у подтвержденного без них новые правила читают сайт еще раз."""
    cid, site = cid_uuid(db), db.scalar(select(Site))
    older(db, confirmed_at=now())
    db.merge(Brief(client_id=cid, data={"services": "Кухни", "facts": " "}))
    db.commit()
    assert cps.needs_run(db, cid, site)
    db.execute(update(Brief).values(data={"experience": "Работаем с 2011 года"}))
    db.commit()
    db.expire_all()
    assert not cps.needs_run(db, cid, site)
    db.execute(update(Brief).values(data={}))
    db.scalar(select(CompanyProfileRun)).extractor_version = company_extract.EXTRACTOR_VERSION
    db.commit()
    db.expire_all()
    assert not cps.needs_run(db, cid, site)


def test_accepted_offers_beyond_the_limit_are_not_offered_for_removal(owner, db, tools):  # noqa: F811
    """Правило берет восемь вопросов: принятый девятый стоит на странице по-прежнему."""
    def answers(numbers, days=0):
        ask = "<h2>Успеете ли вы за %d дней?</h2><p>Мы успеем за %d дней.</p>"
        body = "<html><body><h1>Вопросы</h1>%s</body></html>" % "".join(ask % (n, n + days) for n in numbers)
        pages = [page_capture.capture("https://shop.ru/faq/", 200, body)]
        return [f for f in company_extract.extract(pages)["facts"] if f["rule"] == "faq_answer"]

    def offers():
        got = owner.get("/api/company-profile/changes", headers=H).json()["changes"]
        return [c for c in got if c["field"] == "facts"]

    row = db.scalar(select(CompanyProfileDraft))
    row.data = {**row.data, "fields": {**row.data["fields"], "experience": [], "facts": []}}
    older(db, confirmed_at=now())
    db.merge(Brief(client_id=cid_uuid(db), data={"services": "Кухни"}))
    db.commit()
    other = [f for f in tools.facts if f["field"] not in ("experience", "facts")]
    tools.paths, tools.facts = ["/", "/faq/"], other + answers(range(21, 29))
    refresh(owner, db)
    got = offers()
    assert [c["action"] for c in got] == ["add"] * company_extract.MAX_PAIRS
    done = owner.post("/api/company-profile/changes/decide", headers=H, json={
        "version": get(owner)["version"], "ids": [c["id"] for c in got], "accept": True})
    assert done.status_code == 200 and "21 дней" in brief_data(db)["facts"]
    tools.facts = other + answers(range(20, 29))  # вопрос добавили сверху, прежние на месте
    refresh(owner, db)
    assert [(c["action"], "20 дней" in c["new_text"]) for c in offers()] == [("add", True)]
    tools.facts = other + answers([21], days=9)  # список короче предела: ответ сменился, остальных на странице нет
    refresh(owner, db)
    left = sorted(c["action"] for c in offers() if "20 дней" not in (c["new_text"] or ""))
    assert left == ["remove"] * 7 + ["replace"]


# ---------------------------------------------------------------- сводка сервера

def company_line(db):
    lines = [ln for ln in numbers_summary.render(numbers_summary.collect(db), now()) if ln.startswith("  company: ")]
    assert len(lines) == 1 and re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]{0,300}", lines[0])
    return lines[0]


def test_numbers_line_names_the_cause(owner, db):  # noqa: F811
    rules = company_extract.EXTRACTOR_VERSION
    assert company_line(db) == ("  company: draft=ready missing=- run=done/- pages=%s facts=10-99 rules=%d opened=no "
                                "confirmed=no site=-" % (company_line(db).split("pages=")[1].split()[0], rules))
    drop_field(db, "regions")
    plan = db.scalar(select(SitePlan))
    plan.result = {"status": "no_data", "site_url": plan.site_url, "reason": "Сайт не ответил вовремя"}
    db.commit()
    line = company_line(db)
    assert "draft=gaps missing=regions " in line and line.endswith(" site=timeout")
    plan.result = {**plan.result, "reason": "https://shop.ru тайна"}
    db.commit()
    assert company_line(db).endswith(" site=other")
    plan.site_url = "https://old.example"  # проверяли прежний адрес: о нынешнем это ничего не говорит
    db.scalar(select(CompanyProfileDraft)).confirmed_at = now()
    db.commit()
    assert company_line(db).endswith(" confirmed=yes site=-")
    db.scalar(select(CompanyProfileDraft)).host = "old.example"
    db.commit()
    assert "draft=none missing=company,services,regions " in company_line(db) and "confirmed=no" in company_line(db)


def test_numbers_line_without_profile_and_does_not_reveal_payment(owner, db, monkeypatch):  # noqa: F811
    cid = cid_uuid(db)
    db.delete(db.scalar(select(CompanyProfileDraft)))
    db.delete(db.scalar(select(CompanyProfileRun)))
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert cps.draft_state(db, cid)["state"] == "none"  # не оплачено: сотруднику правда
    analysis = [ln for ln in numbers_summary.render(numbers_summary.collect(db), now()) if "company=" in ln]
    assert analysis and "running" in analysis[0] and "company_draft_pending" in analysis[0]
    assert "draft=pending " in company_line(db)  # публичный журнал не различает оплату (Issue 1380)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "off")
    assert company_line(db) == ("  company: draft=- missing=- run=not_started/- pages=- facts=- rules=0 opened=no "
                                "confirmed=no site=-")
    db.delete(db.get(Site, db.scalar(select(Site.id))))
    db.commit()
    assert "draft=- " in company_line(db)


def test_site_fail_codes_match_probe_texts():
    source = "".join(open(m.__file__, encoding="utf-8").read() for m in (site_probe, audit_crawl))
    source += open(svc.__file__, encoding="utf-8").read()
    assert [s for s, _ in numbers_summary.SITE_FAIL if s not in source] == []


def test_old_brief_still_wins(owner, db):  # noqa: F811
    cid = cid_uuid(db)
    db.add(Brief(client_id=cid, data=dict.fromkeys(cd.REQUIRED, "Окна")))
    db.commit()
    assert step_of(db, cid)["code"] == "not_approved"
