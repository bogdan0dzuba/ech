"""Изоляция проектов одного аккаунта и чужих аккаунтов (Issue #436, решение 107): чужой проект недоступен ни в одном
маршруте кабинета. Три проекта: два у Ивана (P1, P2), один у Петра (P3). В каждом свои данные с меткой."""
import hashlib
import uuid
from datetime import UTC, datetime

import pytest
from helpers import ORIGIN, sign_in
from notify_support import make_chat, make_published, web_user
from sqlalchemy import select

from echo_api import api_routes, projects
from echo_api.admin_routes import api_routes as walk_routes
from echo_api.database import Base
from echo_api.main import app
from echo_api.models import (
    AppUser,
    Article,
    Client,
    ClientBlog,
    DeletionRequest,
    Membership,
    NotifyChat,
    SitePlan,
    SiteProbe,
    now,
)
from echo_api.publishing import content as c

H = {"Origin": ORIGIN}
NOT_FOUND = (404, {"error": "project_not_found"})
MERGE = "a" * 40


def at(project_id):
    return {**H, projects.HEADER: str(project_id)}


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def deps(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from deps(d)


# --- структура: каждый маршрут кабинета выбирает проект в одном месте ------------------------------------------

# Маршруты /api/*, которые проект не выбирают, и почему. Новый маршрут вне списка без current или account падает.
NO_PROJECT = {
    "/api/account/totp": "второй фактор админа: свойство человека, не проекта (решение 82)",
    "/api/account/totp/setup": "то же",
    "/api/account/totp/confirm": "то же",
    "/api/account/totp/verify": "то же",
    "/api/account/totp/disable": "то же",
    "/api/account/totp/recovery": "то же",
    "/api/support/start": "режим «поддержка»: проект выбирает админ в теле запроса, право раздела «Клиенты»",
    "/api/support/end": "то же",
    "/api/public/echo-ai-connect.zip": "архив плагина WordPress: один для всех, данных проекта нет (Issue 1207)",
    "/api/connections/wordpress/callback": (
        "возврат со страницы «Разрешить» WordPress: проект берется из подписанного state, выданного при старте "
        "(привязан к проекту и сессии, одноразовый), а не из заголовка (решения 107, 125)"
    ),
    "/api/author/admission": (
        "машинный маршрут исполнителя статей: сессии человека нет, вход по токену GitHub OIDC одной работы "
        "ech-content, клиент это slug в теле, ответ только код и число (решение 1248)"
    ),
}


def cabinet_routes():
    for path, methods, dependant in walk_routes(app):
        if path.startswith("/api/") and not path.startswith("/api/admin"):
            yield path, methods, set(deps(dependant))


def test_every_cabinet_route_resolves_the_project_in_one_place():
    seen = 0
    for path, methods, calls in cabinet_routes():
        seen += 1
        if api_routes.current in calls or api_routes.account in calls:
            assert path not in NO_PROJECT, path + ": маршрут выбирает проект, строка в NO_PROJECT лишняя"
            continue
        assert path in NO_PROJECT, "%s %s не выбирает проект через current или account (решение 107)" % (methods, path)
    assert seen > 50


def test_routes_with_project_in_body_or_path_are_only_the_projects_ones():
    """Идентификатор проекта принимают только маршруты /api/projects: остальные берут его из членства человека."""
    for path, _, calls in cabinet_routes():
        if path.startswith("/api/projects"):
            continue
        assert "project" not in path and "client" not in path.replace("clients", ""), path


# --- данные трех проектов --------------------------------------------------------------------------------------

class World:
    pass


def audit_report(db, host):
    import test_audit_cabinet as cabinet

    return cabinet.report(db, host)


def seed(db, client, mark, user_id):
    """Строки проекта во всех таблицах, которые кабинет читает по client_id. Каждая несет метку проекта."""
    cid = client.id
    art = c.import_article(db, cid, c.ImportedArticle(
        slug="s-" + mark.lower(), title="Статья " + mark, html="<p>Текст %s</p>" % mark, meta_description="",
        content_sha256=sha("a" + mark), merge_sha=MERGE), now=datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    published = make_published(db, client, "Вышла " + mark, datetime(2026, 12, 11, 9, 0, tzinfo=UTC),
                               url="https://%s.example/post" % mark.lower())
    chat = make_chat(db, client, tg_chat_id=abs(hash(mark)) % 10**9, title="Чат " + mark, chat_type="group")
    db.add(ClientBlog(client_id=cid, host="blog.%s.example" % mark.lower(), verify_token="t" * 16))
    db.add(DeletionRequest(client_id=cid, client_ref=str(cid), requested_by=user_id, status="new"))
    db.add(SiteProbe(client_id=cid, host="%s.example" % mark.lower(), result={"status": "ok", "engine": mark}))
    db.add(SitePlan(client_id=cid, host="%s.example" % mark.lower(), site_url="https://%s.example" % mark.lower(),
                    finished_at=now(), result={"items": [], "note": mark}))
    report, _ = audit_report(db, "%s.example" % mark.lower())  # настоящий отчет аудита, привязанный к проекту
    report.client_id, report.claimed_at = cid, now()
    db.commit()
    return {"article": str(art.article_id), "published": str(published.id), "chat": str(chat.id),
            "report": str(report.id), "mark": mark, "client": str(cid)}


@pytest.fixture
def world(web, gw, db):
    sign_in(web)
    p1 = web.get("/api/me").json()["client"]["id"]
    r = web.post("/api/projects", json={"name": "Проект P2", "site_url": "p2.example"}, headers=H)
    assert r.status_code == 201
    p2 = r.json()["id"]
    web.put("/api/projects/current", json={"id": p1}, headers=H)
    petr = web_user(gw, "2002", "petr")
    p3 = petr.get("/api/me").json()["client"]["id"]
    for pid, session, text in ((p1, web, "MARK-P1"), (p2, web, "MARK-P2"), (p3, petr, "MARK-P3")):
        site = session.put("/api/site", json={"url": text.lower() + ".example", "engine": "wordpress"},
                           headers=at(pid))
        assert site.status_code == 200, site.text
        r = session.put("/api/brief", json={"data": {"company": text + " компания", "topic": text + " тема"}},
                        headers=at(pid))
        assert r.status_code == 200, r.text
    w = World()
    w.web, w.petr = web, petr
    w.ids = {"P1": p1, "P2": p2, "P3": p3}
    w.owner = {"P1": web, "P2": web, "P3": petr}
    uid = {"web": db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan")),
           "petr": db.scalar(select(AppUser.id).where(AppUser.yandex_login == "petr"))}
    w.data = {name: seed(db, db.get(Client, uuid.UUID(pid)), "MARK-" + name,
                         uid["petr"] if name == "P3" else uid["web"]) for name, pid in w.ids.items()}
    return w


LISTS = ("/api/me", "/api/site/probe", "/api/brief", "/api/brief/public", "/api/me/deletion-request",
         "/api/connections/wordpress", "/api/articles", "/api/publishing", "/api/published", "/api/blog",
         "/api/site/health", "/api/site/plan", "/api/notify/telegram", "/api/audit/reports")


def read_all(session, headers):
    out = {}
    for path in LISTS:
        r = session.get(path, headers=headers)
        assert r.status_code == 200, (path, r.status_code, r.text[:300])
        out[path] = r.text
    return out


@pytest.mark.parametrize("viewer", ["P1", "P2", "P3"])
def test_lists_of_a_project_never_contain_another_projects_data(world, viewer):
    session, own = world.owner[viewer], world.data[viewer]
    texts = read_all(session, at(world.ids[viewer]))
    # свое видно: метка проекта есть в брифе, списке статей и вышедших
    assert own["mark"] in texts["/api/brief"] and own["mark"] in texts["/api/articles"]
    assert own["mark"] in texts["/api/published"]
    # /api/me по замыслу показывает проекты самого человека (название и адрес сайта): ее проверяет следующий тест
    blob = "\n".join(t for path, t in texts.items() if path != "/api/me")
    for other_name, other in world.data.items():
        if other_name == viewer:
            continue
        for needle in (other["mark"], other["mark"].lower(), other["article"], other["published"], other["chat"],
                       other["report"], other["client"]):
            assert needle not in blob, (viewer, other_name, needle)


@pytest.mark.parametrize("viewer", ["P1", "P2", "P3"])
def test_me_lists_only_projects_of_the_person(world, viewer):
    me = world.owner[viewer].get("/api/me", headers=at(world.ids[viewer])).json()
    expected = {"P1": {"P1", "P2"}, "P2": {"P1", "P2"}, "P3": {"P3"}}[viewer]
    assert {p["id"] for p in me["projects"]} == {world.ids[n] for n in expected}
    assert (viewer == "P3") == ("MARK-P3".lower() in str(me).lower())
    if viewer == "P3":
        assert "mark-p1" not in str(me).lower() and "mark-p2" not in str(me).lower()


DETAIL = (
    ("GET", "/api/articles/{article}", None),
    ("GET", "/api/articles/{article}/manual", None),
    ("GET", "/api/audit/reports/{report}", None),
    ("GET", "/api/audit/reports/{report}/pdf", None),
    ("POST", "/api/articles/{article}/decision", {"decision": "approve", "content_sha256": "0" * 64}),
    ("POST", "/api/articles/{article}/manual/site/take", {}),
    ("POST", "/api/articles/{article}/manual/site/release", {}),
    ("POST", "/api/articles/{article}/manual/site/text", {}),
    ("POST", "/api/articles/{article}/manual/site/published", {"url": "https://evil.example/"}),
    ("PATCH", "/api/notify/telegram/chats/{chat}", {"frequency": "daily2"}),
    ("DELETE", "/api/notify/telegram/chats/{chat}", None),
)
PAIRS = [(v, o) for v in ("P1", "P2", "P3") for o in ("P1", "P2", "P3") if v != o]
FOREIGN = [("P1", "P3"), ("P2", "P3"), ("P3", "P1"), ("P3", "P2")]  # проект чужого человека


def snapshot(db):
    db.expire_all()
    return (
        sorted((str(a.id), a.status, a.approved_sha256) for a in db.scalars(select(Article))),
        sorted((str(ch.id), ch.status, ch.frequency, ch.client_id) for ch in db.scalars(select(NotifyChat))),
    )


@pytest.mark.parametrize("viewer,other", PAIRS)
def test_object_of_another_project_is_indistinguishable_from_a_missing_one(world, db, viewer, other):
    """Статья, отчет и чат другого проекта (в том числе второго проекта того же человека) отвечают как несуществующие:
    тот же код и тело, и ничего не меняется в базе. Это же при заголовке своего проекта и при чужом id в пути."""
    session = world.owner[viewer]
    missing = {"article": str(uuid.uuid4()), "report": str(uuid.uuid4()), "chat": str(uuid.uuid4())}
    before = snapshot(db)
    for method, template, body in DETAIL:
        foreign_path = template.format(**world.data[other])
        missing_path = template.format(**missing)
        got = session.request(method, foreign_path, json=body, headers=at(world.ids[viewer]))
        ref = session.request(method, missing_path, json=body, headers=at(world.ids[viewer]))
        assert (got.status_code, got.text) == (ref.status_code, ref.text), (method, template, got.status_code)
        assert got.status_code in (404, 422), (method, template, got.status_code)
        for mark in world.data[other]["mark"], world.data[other]["article"]:
            assert mark not in got.text
    assert snapshot(db) == before


@pytest.mark.parametrize("viewer,other", FOREIGN)
def test_foreign_project_header_is_404_before_any_handler_runs(world, db, viewer, other):
    """Любой маршрут кабинета с id проекта другого человека в заголовке: 404 project_not_found, тело и права не
    смотрятся, в базе ничего не меняется."""
    session = world.owner[viewer]
    before = snapshot(db)
    n = 0
    for path, methods, calls in cabinet_routes():
        if api_routes.current not in calls:
            continue
        data = world.data[other]
        concrete = (path.replace("{article_id}", data["article"]).replace("{channel}", "site")
                    .replace("{report_id}", data["report"]).replace("{chat_id}", data["chat"]))
        for method in sorted(methods - {"HEAD", "OPTIONS"}):
            body = None if method in ("GET", "DELETE") else {}
            r = session.request(method, concrete, json=body, headers=at(world.ids[other]))
            n += 1
            assert (r.status_code, r.json()) == NOT_FOUND, (method, path)
    assert n > 40
    assert snapshot(db) == before


def test_cookie_never_opens_a_foreign_project(world):
    """Cookie с id чужого проекта: человек остается в своем (устаревшее значение молча заменяется самым старым)."""
    web = world.web
    for foreign in (world.ids["P3"], world.data["P3"]["article"]):
        web.cookies.set(projects.COOKIE, foreign, path="/")
        me = web.get("/api/me").json()
        assert me["client"]["id"] == world.ids["P1"]
        assert "MARK-P3" not in web.get("/api/articles").text
    petr = world.petr
    petr.cookies.set(projects.COOKIE, world.ids["P1"], path="/")
    assert petr.get("/api/me").json()["client"]["id"] == world.ids["P3"]
    assert "MARK-P1" not in petr.get("/api/articles").text


def test_losing_membership_closes_the_project_at_once(world, db):
    """Человека убрали из проекта: тот же заголовок и cookie сразу дают 404 и откат на самый старый из оставшихся."""
    web = world.web
    assert web.get("/api/brief", headers=at(world.ids["P2"])).status_code == 200
    web.put("/api/projects/current", json={"id": world.ids["P2"]}, headers=H)
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.execute(Membership.__table__.delete().where(Membership.user_id == uid,
                                                   Membership.client_id == uuid.UUID(world.ids["P2"])))
    db.commit()
    r = web.get("/api/brief", headers=at(world.ids["P2"]))
    assert (r.status_code, r.json()) == NOT_FOUND
    assert web.get("/api/me").json()["client"]["id"] == world.ids["P1"]
    assert "MARK-P2" not in web.get("/api/brief").text


def test_two_tabs_do_not_cross_write(world, db):
    """Вкладка A (P1) и вкладка B (P2) пишут в свои проекты, даже если cookie указывает на третий вариант."""
    web = world.web
    web.put("/api/projects/current", json={"id": world.ids["P2"]}, headers=H)  # cookie: P2
    for tab, name in (("P1", "из вкладки A"), ("P2", "из вкладки B")):
        r = web.put("/api/brief", json={"data": {"company": name}}, headers=at(world.ids[tab]))
        assert r.status_code == 200
    assert "из вкладки A" in web.get("/api/brief", headers=at(world.ids["P1"])).text
    assert "из вкладки B" in web.get("/api/brief", headers=at(world.ids["P2"])).text
    assert "из вкладки" not in world.petr.get("/api/brief", headers=at(world.ids["P3"])).text


# --- каждая таблица с client_id учтена -------------------------------------------------------------------------

# Таблица с client_id -> как проект отделен. Новая таблица с client_id без строки здесь роняет тест: ее маршрут или
# фоновая задача обязаны фильтровать по клиенту, а вид отделения записывается явно (решение 107, как MERGE_RULES).
ROUTE = "кабинет: маршруты берут client_id из current (проверено в этом файле и по маршрутам)"
ADMIN = "админка: список по всем клиентам, раздел и право проверяет require_section"
WORKER = "фоновая задача (публикатор, сводки, проверки): работает по строкам, клиент в самой строке"
ISOLATION = {
    "membership": "связь человека и проекта: единственный источник членства для current",
    "site": ROUTE, "site_metric": ROUTE + " (health)", "site_baseline": ADMIN, "site_baseline_item": ADMIN,
    "wp_credential": ROUTE, "client_blog": ROUTE, "brief": ROUTE, "brief_export": ADMIN, "article": ROUTE,
    "article_variant": ROUTE + " (карточка статьи)",
    "article_media": ROUTE + " (файл картинки статьи по client_id из current, Issue #806); запись: " + WORKER,
    "publication": ROUTE + " (вышедшие, ручная публикация)",
    "article_result": ROUTE + " (результаты вышедшей статьи, Issue #453); запись: " + WORKER,
    "article_search_day": WORKER + " (сборщик Вебмастера, Issue #608); кабинет видит только итог в article_result",
    "yandex_qa_day": WORKER + " (сборщик Вебмастера, Issue #608); кабинет не читает",
    "yandex_qa_run": WORKER + " (сборщик Вебмастера, Issue #2069); порог общий, чисел клиента нет",
    # калитка индексации (Issue #609): только админка и суточный расчет, кабинету клиента не отдается
    "page_watch": ROUTE + " (site/page-watch); запись: " + WORKER,
    "page_watch_page": ROUTE + " (site/page-watch); запись: " + WORKER,
    "page_watch_day": ROUTE + " (site/page-watch); запись: " + WORKER,
    "search_problem": ROUTE + " (site/page-watch, поле problems); запись и сообщение команде: " + WORKER,
    "page_check": WORKER + " (своя проверка страниц, Issue #1768); кабинет видит только причины в search_problem",
    "page_trial": ROUTE + " (site/page-watch/trial); итог: " + WORKER,
    "page_task": ROUTE + " (site/page-watch/tasks)",
    "page_edit_setting": ROUTE + " (site/page-edit)", "page_edit": ROUTE + " (site/page-edit)",
    "page_improve": ROUTE + " (site/page-improve); запись: " + WORKER,
    "page_lift": ROUTE + " (site/page-lift); запись: " + WORKER,
    "page_merge_batch": ROUTE + " (site/page-merge)", "page_merge_item": ROUTE + " (site/page-merge)",
    "index_gate": ADMIN + "; расчет: " + WORKER,
    "notify_chat": ROUTE, "notify_message": WORKER, "notify_report_message": WORKER, "notify_link_code": ROUTE,
    "sales_event": ADMIN + " (переговоры, связь с проектом не дает членства)",
    "audit_report": ROUTE + " (отчеты проекта по client_id)", "deletion_request": ROUTE, "audit_log": ADMIN,
    "support_session": ADMIN, "connection": ROUTE, "site_probe": ROUTE, "site_plan": ROUTE,
    # стратегия (Issue #452): кабинет по client_id из current и составной ключ (сайт, клиент); набор тем грузит админка
    "strategy": ROUTE, "strategy_topic_veto": ROUTE, "strategy_topic_set": ROUTE + " (чтение); загрузка: " + ADMIN,
    # решения Echo AI по темам и индекс страниц сайта (Issue #624): кабинет читает через стратегию по current
    "strategy_topic_review": ROUTE + " (чтение через стратегию); решение: " + ADMIN,
    "strategy_topic_ymyl": ROUTE + " (чтение через стратегию); ymyl: " + ADMIN,
    # «О компании» (решение 935): кабинет по client_id из current (company_profile_routes), запуск и факты пишет
    # фоновая задача плана оптимизации (после П1-П2); админка читает по клиенту
    "company_profile_run": ROUTE + " (состояние изучения); запись: " + WORKER,
    "company_profile_fact": WORKER + " (источник элемента отдается только своему клиенту, выборка по client_id)",
    "company_profile_draft": ROUTE, "company_profile_change": ROUTE, "company_profile_confirm": ROUTE + " (журнал)",
    # комментарий к теме и замена темы из резерва (миграция 0097): кабинет по client_id из current, владелец проекта
    "strategy_topic_note": ROUTE + " (чтение через стратегию, админка читает через шаги)",
    "strategy_topic_pin": ROUTE,
    "site_index": WORKER + " (дочитывание после плана оптимизации), в кабинете через стратегию",
    "site_index_page": WORKER + " (дочитывание после плана оптимизации), в кабинете через стратегию",
    # пакет услуги (Issue #601): кабинет читает по client_id из current, назначает админ (раздел finance)
    "access_invite": ROUTE + " (владелец вкладки, домен и хеш приглашения)",
    "access_invite_provider": ROUTE + " (составной внешний ключ по приглашению и проекту)",
    "service_activation": ADMIN + " (проект, сайт, адрес и пакет проверяются при каждой отправке)",
    "service_package": ROUTE + " (чтение); назначение: " + ADMIN,
    # история тарифа (решение 945): только админка, раздел finance, по client_id из пути; кабинету не отдается
    "service_package_event": ADMIN,
    "wm_sync": WORKER + " (сборщик Вебмастера), в кабинете только через health",
    # популярные запросы Вебмастера (Issue #679): пишет сборщик, читают админка и сборка стратегии по client_id
    # подробности Вебмастера (Issue #973): пишет сборщик, читает админка по client_id из пути
    "wm_snapshot": WORKER + " (сборщик Вебмастера); чтение: " + ADMIN + " (webmaster-details)",
    "search_split": WORKER + " (сборщики Google и Вебмастера); чтение: аналитика и месячный отчет по client_id",
    "wm_query": WORKER + " (сборщик Вебмастера); чтение: " + ADMIN + ", стратегия по client_id",
    # история чисел по дням (Issue #602): пишет site_health.record из сборщиков, кабинет читает ряд по client_id
    "site_metric_history": ROUTE + " (health/history); запись: " + WORKER,
    # визиты и заявки по источнику визита (Issue #613): пишет сборщик Метрики, кабинет читает по client_id из current
    "site_traffic_day": ROUTE + " (traffic-sources); запись: " + WORKER,
    "site_traffic_state": ROUTE + " (traffic-sources); запись: " + WORKER,
    # замеры скорости по страницам (Issue #38, решение 1016): пишет и чистит pagespeed_collect по client_id, читателей
    # в кабинете пока нет (экран П7)
    "site_speed_run": WORKER + " (сбор скорости PageSpeed)",
    # страницы сайта по данным Метрики (решение 872): пишет сборщик Метрики, кабинет читает по client_id из current
    "site_page_window": ROUTE + " (site/pages); запись: " + WORKER,
    "site_page_day": ROUTE + " (site/pages, свои даты); запись: " + WORKER,
    # недельный отчет клиенту (Issue #719): кабинет читает по client_id из current, запись только сборка отчета
    "weekly_report_part": ROUTE + " (reports/weekly); запись: " + WORKER,
    "monthly_report_part": ROUTE + " (reports/monthly); запись: " + WORKER,
    "weekly_signal": ROUTE + " (reports/weekly, сигналы); запись: " + WORKER,
    # снимки вклада статей (Issue #604): пишет задание article_contribution, кабинет читает по client_id из current
    "article_window": ROUTE + " (articles-contribution); запись: " + WORKER,
    "article_window_page": ROUTE + " (articles-contribution); запись: " + WORKER,
    # чтение статей читателями (Issue #858): пишет задание article_reading, кабинет читает по client_id из current
    "article_reading_week": ROUTE + " (articles/{id}/reading, articles-reading); запись: " + WORKER,
    "article_reading_page": ROUTE + " (articles/{id}/reading, articles-reading); запись: " + WORKER,
    # отклик на посты в соцсетях (Issue #1131): пишет задание post_results, кабинет читает по client_id из current
    "social_post_stat": ROUTE + " (site/post-results); запись: " + WORKER,
    # вклад статей по дням (остаток Issue 865): пишет article_days в том же задании, кабинет читает по client_id
    "article_day": ROUTE + " (articles-contribution, свои даты); запись: " + WORKER,
    "article_day_page": ROUTE + " (articles-contribution, свои даты); запись: " + WORKER,
    # контрольные вопросы к нейросетям (Issue #658): кабинет читает утвержденную панель по client_id из current, правит
    # админка, замеры пишет служба замеров (#661)
    "ai_panel": ROUTE + " (чтение утвержденной); правка: " + ADMIN,
    "ai_panel_question": ROUTE + " (чтение, предложение замены); правка: " + ADMIN,
    "ai_brand_alias": ADMIN + "; " + WORKER,
    "ai_probe_run": WORKER + " (служба замеров), в кабинете через панель по client_id",
    "ai_probe_answer": WORKER + " (служба замеров), в кабинете через замер по client_id",
    "ai_probe_spend": WORKER + " (служба замеров), в кабинете не показывается",
    # роботы нейросетей на блоге (Issue #611): пишет служба echo-ai-bots по имени блога, кабинет читает по client_id
    "ai_bot_visit": WORKER + " (служба echo-ai-bots); чтение: " + ROUTE,
    "indexnow_submission": WORKER + " (уведомитель IndexNow после прохода публикатора), в кабинете не показывается",
    "site_edit_setting": ROUTE + " (безопасная правка)", "site_edit": ROUTE + " (безопасная правка)",
    "site_edit_event": ROUTE + " (журнал безопасной правки)",
    "site_setup": ROUTE + " (настройка сайта, Issue 1207); запись: " + WORKER,
    "site_setup_op": ROUTE + " (журнал настройки сайта); запись: " + WORKER,
    "google_site": ROUTE + " (добавление сайта в Search Console, Issue 357); запись: " + WORKER,
    # репозиторий сайта (решение 131): формат подтверждает админка, токен читает публикатор; кабинет этапом 3 (ROUTE)
    "repo_access": ADMIN + "; " + WORKER,
    # решения по файлам блога echo-ai.tech (решение 895, часть 5а): пишет сверка выкладки (echo-ctl), решает админка
    "repo_blob_approval": WORKER + " (сверка выкладки блога echo-ai.tech, echo-ctl site-blog-decide)",
    # бот и канал Telegram клиента (Issue #109): кабинет по client_id из current, токен читает публикатор
    "channel_autopost": ROUTE + " (переключатель анонсов канала); чтение: " + WORKER,
    "post_call": ROUTE + " (призыв в посте соцсети); чтение: " + WORKER,
    "call_template": ROUTE + " (подписи под именем, /api/signatures)",
    "dzen_setup": ROUTE + " (шаги подключения Дзена); чтение: " + WORKER,
    "dzen_repo_feed": ROUTE + " (разрешение на ленту Дзена в репозитории); запись: " + WORKER,
    "draft_version": ROUTE + " (версии черновика поста)",
    "draft_picture": ROUTE + " (картинки поста по описанию клиента)",
    "picture_template": ROUTE + " (описания картинок)",
    "picture_prompt": ROUTE + " (промпт картинки публикации)",
    "vk_channel": ROUTE + " (подключение ВКонтакте); чтение ключа: " + WORKER,
    "threads_channel": ROUTE + " (подключение Threads); чтение токена: " + WORKER,
    "tg_channel": ROUTE + " (подключение Telegram); чтение токена: " + WORKER,
}


def test_strategy_follows_selected_project(world):
    """Стратегия собирается и читается для проекта вкладки: версия P1 не видна в P2 того же аккаунта."""
    web, ids = world.web, world.ids
    r = web.post("/api/strategy", headers=at(ids["P1"]))
    assert r.status_code == 201, r.text
    assert r.json()["site"] == "https://mark-p1.example"
    p2 = web.get("/api/strategy", headers=at(ids["P2"])).json()
    assert p2["site"] == "https://mark-p2.example" and p2["strategy"] is None and p2["versions"] == []
    assert web.get("/api/strategy", headers=at(ids["P1"])).json()["strategy"]["version"] == 1


def test_every_table_with_client_id_is_classified():
    tables = {t.name for t in Base.metadata.tables.values() if "client_id" in t.c and t.schema in (None, "public")}
    assert tables - set(ISOLATION) == set(), "таблица с client_id без записи об изоляции: добавить в ISOLATION"
    assert set(ISOLATION) - tables == set(), "в ISOLATION есть таблица без client_id"
    # человек не принадлежит проекту: связь только membership
    assert "client_id" not in Base.metadata.tables["app_user"].c


def test_client_tables_never_gain_a_project_pointer_on_the_user():
    """Выбор проекта не хранится на человеке и сессии: у них нет связи с client, поэтому слияние аккаунтов и удаление
    клиента не задевают выбор (решение 107: заголовок и cookie, миграции нет)."""
    for name in ("app_user", "user_session"):
        assert not [fk for fk in Base.metadata.tables[name].foreign_keys if fk.column.table.name == "client"], name
