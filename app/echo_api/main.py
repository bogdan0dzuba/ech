import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect

from echo_api import (
    access_routes,
    account_routes,
    account_switch_routes,
    admin_ai_insights_routes,
    admin_ai_panel_routes,
    admin_ai_probe_routes,
    admin_audit_routes,
    admin_baseline_routes,
    admin_index_gate_routes,
    admin_leads_routes,
    admin_publication_routes,
    admin_repo_routes,
    admin_routes,
    admin_site_links_routes,
    admin_strategy_routes,
    admin_tilda_routes,
    admin_wm_details_routes,
    ai_bots_routes,
    ai_panel_routes,
    api_errors,
    api_routes,
    article_card_routes,
    article_contribution_routes,
    article_opportunities_routes,
    article_reading_routes,
    article_results_routes,
    articles_routes,
    audit_cabinet_routes,
    audit_routes,
    auth_routes,
    author_admission,
    blog_routes,
    blog_sweep,
    client_analysis_routes,
    client_invite_routes,
    clients_routes,
    company_profile_routes,
    crypto,
    deletion_routes,
    domain_move_routes,
    echo_results_routes,
    email_routes,
    finance_routes,
    github_app_routes,
    google_routes,
    lead_goals_routes,
    manual_routes,
    mfa_routes,
    monthly_report_routes,
    notify_routes,
    own_sites,
    package_routes,
    page_edit,
    page_edit_routes,
    page_watch_routes,
    project_handoff_routes,
    projects_routes,
    proposal_routes,
    publish_connection_routes,
    publisher_guard_routes,
    publishing_routes,
    repo_routes,
    sales_routes,
    service_activation_routes,
    site_edit_routes,
    site_health_routes,
    site_off_routes,
    site_pages_routes,
    site_plan_routes,
    site_plan_service,
    site_setup,
    site_setup_routes,
    strategy_routes,
    support_routes,
    team_routes,
    tg_routes,
    traffic_sources_routes,
    vk_routes,
    webmaster_routes,
    weekly_report_routes,
    wp_routes,
)
from echo_api.auth_service import load_sessions
from echo_api.body_limit import BodyLimit
from echo_api.config import get_settings
from echo_api.crypto import KeyUnavailable
from echo_api.finance import cost_routes, credit_routes, org_routes
from echo_api.finance import ledger_routes as finance_ledger_routes
from echo_api.finance import models as finance_models  # noqa: F401  (регистрирует схему finance)
from echo_api.finance import payment_routes as finance_payment_routes
from echo_api.notify import webhook as notify_webhook
from echo_api.source_limit import RateLimit

get_settings()  # неверная настройка (например, версия согласия) останавливает запуск, а не каждый вход
@asynccontextmanager
async def lifespan(_app):
    """При запуске набор живых сессий ограничителя заполняется из базы (Issue #715), иначе после каждого выката люди с
    сессией считались бы анонимными. Сбой базы не останавливает службу: сессии вернутся по первому запросу каждой."""
    try:
        loaded = await run_in_threadpool(load_sessions)
        logging.getLogger("echo_api").info("сессий в наборе ограничителя: %d", loaded)
    except Exception:
        logging.getLogger("echo_api").warning("набор сессий ограничителя не загружен (база недоступна?)")
    # досылка первой диагностики сайта, если автозапуск при сохранении не прошел (решение 958)
    site_plan_service.start_sweeper(get_settings())
    # наблюдение настройки сайта под ключ (Issue #1207): проходы по расписанию из базы
    site_setup.start_sweeper()
    # проверка записи домена блога без кнопки (Issue #499)
    blog_sweep.start_sweeper()
    # правка вышедших страниц (Issue #1359): слияние согласованного и проверка живой страницы
    page_edit.start_sweeper()
    yield


app = FastAPI(title="Echo AI", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
# Машинные маршруты: вход по токену в заголовке Authorization, cookie они не читают, поэтому подделывать нечего и Origin
# кабинета у них не требуется. Только точная пара (метод, путь).
_MACHINE = frozenset({("POST", author_admission.PATH)})


@app.middleware("http")
async def guard(request: Request, call_next):
    """CSRF: изменяющие запросы только с Origin кабинета. Ответы входа и API не кэшируются."""
    path = request.url.path
    if (request.method in _UNSAFE and path.startswith(("/api/", "/auth/"))
            and (request.method, path) not in _MACHINE):
        if request.headers.get("origin") != get_settings().app_origin:
            return JSONResponse({"error": "forbidden_origin"}, status_code=403)
    if path.startswith("/access-link") and request.method in _UNSAFE:
        if request.headers.get("origin") != get_settings().api_origin:
            return JSONResponse({"error": "forbidden_origin"}, status_code=403)
    response = await call_next(request)
    if path.startswith(("/api/", "/auth/", "/access-link")):
        response.headers["Cache-Control"] = "no-store"
    served = getattr(request.state, "echo_served", None)  # клиент запроса из api_routes.current (A10-01, #623)
    if served is not None:
        response.headers[api_routes.CLIENT_HEADER] = served[0]
        response.headers[api_routes.SUPPORT_HEADER] = "1" if served[1] else "0"
    return response


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    """Ошибки одной формы {"error": код}: ее читает кабинет (web/src/api/client.ts)."""
    return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(KeyUnavailable)
async def storage_unavailable(request: Request, exc: KeyUnavailable):
    """Ключа шифрования токенов нет или он неверный: это сбой сервера, а не вина клиента."""
    return JSONResponse({"error": "storage_unavailable"}, status_code=503)


_errors = api_errors.ErrorMeter()


@app.exception_handler(ClientDisconnect)
async def client_gone(request: Request, exc: ClientDisconnect):
    """Тело запроса оборвано (это может сделать любой, и без входа): не сбой сервиса, команду не зовем."""
    return Response(status_code=400)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    """Все, что не поймали выше: ответ 500 и оповещение команде (Issue #628). Starlette после ответа пробрасывает
    исключение дальше, поэтому подробности остаются в журнале службы, как раньше."""
    route = getattr(request.scope.get("route"), "path", None) or "(маршрут не определен)"
    _errors.note(request.method, route, type(exc).__name__)
    return JSONResponse({"error": "internal_error"}, status_code=500)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    return JSONResponse({"error": "invalid_request"}, status_code=422)  # без разбора полей и значений


class SplitCORS:
    """CORS по пути: кабинет (/api, /auth) отвечает только своему адресу и с cookie; открытый /public/ (аудит с
    лендинга, решение 59) только страницам лендинга и без cookie. Один слой на оба случая нельзя: предзапрос с адреса
    лендинга к /public/ иначе получил бы отказ слоя кабинета."""

    def __init__(self, app, cabinet_origin: str, public_origins: list[str]):
        self.cabinet = CORSMiddleware(
            app, allow_origins=[cabinet_origin], allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            # заголовки: проект вкладки (решение 107) и аккаунт вкладки (смена аккаунта, docs/ACCOUNT-SWITCH.md)
            allow_headers=["Content-Type", "X-Echo-Project", "X-Echo-Account"],
            expose_headers=["X-Echo-Client", "X-Echo-Support"])  # клиент ответа: кабинет сверяет с вкладкой (#623)
        self.public = CORSMiddleware(app, allow_origins=public_origins, allow_credentials=False,
                                     allow_methods=["GET", "POST"], allow_headers=["Content-Type"],
                                     expose_headers=["Retry-After", "Content-Disposition"])

    async def __call__(self, scope, receive, send):
        is_public = scope["type"] == "http" and scope["path"].startswith("/public/")
        await (self.public if is_public else self.cabinet)(scope, receive, send)


# Предел размера тела (A2-02): внутри CORS, чтобы ответ 413 получал заголовки CORS; снаружи охраны Origin.
app.add_middleware(BodyLimit)
# Ограничитель запросов по адресу (Issue #715): снаружи предела тела (отказ раньше чтения тела), внутри CORS
# (429 с заголовками).
app.add_middleware(RateLimit)
# CORS добавляется последним, поэтому стоит снаружи и отвечает на предзапросы до проверки Origin.
app.add_middleware(
    SplitCORS, cabinet_origin=get_settings().app_origin, public_origins=list(get_settings().audit_origins)
)
app.include_router(access_routes.router)
app.include_router(auth_routes.router)
app.include_router(email_routes.router)
app.include_router(account_routes.router)  # пароль, отвязка способов входа, сеансы (Issue #889)
app.include_router(account_switch_routes.router)  # смена аккаунта в браузере (docs/ACCOUNT-SWITCH.md)
app.include_router(api_routes.router)
app.include_router(projects_routes.router)  # проекты человека: список, создание, переключение (Issue #436)
app.include_router(deletion_routes.router)  # заявка на удаление данных, клиент (Issue #195)
app.include_router(wp_routes.router)  # доступ к сайту на WordPress (решение 76)
app.include_router(publish_connection_routes.router)  # единый статус подключения публикации
app.include_router(repo_routes.router)  # доступ к репозиторию сайта (решение 131, этап 3)
app.include_router(github_app_routes.router)  # тот же доступ через GitHub App Echo AI (этап 5, Issue #757)
app.include_router(vk_routes.router)  # сообщество ВКонтакте клиента (Issue #1131)
app.include_router(tg_routes.router)  # бот и канал Telegram клиента (Issue #109)
app.include_router(google_routes.router)  # Search Console и GA4 клиента (Issue #332)
app.include_router(articles_routes.router)
app.include_router(publishing_routes.router)
app.include_router(site_off_routes.router)  # отключение сайта владельцем проекта (решение 917)
app.include_router(manual_routes.router)  # ручная публикация и вышедшие материалы (Issue #317)
app.include_router(article_results_routes.router)  # результаты по вышедшим статьям (Issue #453)
app.include_router(article_card_routes.router)  # карточка статьи для раздела «Статьи» (Issue #865)
app.include_router(webmaster_routes.router)
app.include_router(blog_routes.router)  # /api/blog: блог клиента на поддомене (Issue #323)
app.include_router(site_health_routes.router)
app.include_router(article_contribution_routes.router)  # /api/site/articles-contribution: вклад статей (Issue #604)
app.include_router(article_reading_routes.router)  # /api/site/articles-reading: чтение статей читателями (Issue #858)
app.include_router(article_reading_routes.by_article)  # /api/articles/{id}/reading: чтение для карточки статьи
app.include_router(echo_results_routes.router)  # /api/home/results: результаты Echo AI для Главной (Issue #865)
app.include_router(lead_goals_routes.router)  # /api/site/lead-goals: цели Метрики как заявки (Issue #603)
app.include_router(monthly_report_routes.router)  # /api/reports/monthly: месячный отчет клиенту (Issue #1315)
app.include_router(weekly_report_routes.router)  # /api/reports/weekly: недельный отчет клиенту (Issue #719)
app.include_router(traffic_sources_routes.router)  # /api/site/traffic-sources: заявки по источнику (Issue #613)
app.include_router(site_pages_routes.router)  # /api/site/pages: страницы сайта по Метрике (решение 872)
app.include_router(company_profile_routes.router)  # /api/company-profile: «О компании» с автозаполнением (решение 935)
app.include_router(company_profile_routes.admin_router)  # /api/admin/clients/{id}/company-profile (раздел 6.6)
app.include_router(site_plan_routes.router)  # /api/site/plan: план оптимизации сайта клиента (Issue #364)
app.include_router(ai_bots_routes.router)  # /api/ai-bots: роботы нейросетей на блоге клиента (Issue #611)
app.include_router(ai_panel_routes.router)  # /api/ai-panel: панель контрольных вопросов к нейросетям (Issue #658)
app.include_router(strategy_routes.router)  # /api/strategy: стратегия продвижения сайта (Issue #452)
app.include_router(site_setup_routes.router)  # /api/site/setup: настройка сайта под ключ (Issue #1207)
app.include_router(site_edit_routes.router)  # /api/site/edit: безопасная правка сайта клиента (Issue #365)
app.include_router(notify_routes.router)
app.include_router(notify_routes.mail_router)
app.include_router(notify_webhook.router)  # POST /tg/notify вне /api/: Origin кабинета не проверяется
app.include_router(mfa_routes.router)  # второй фактор админа (Issue #64), вне /api/admin
app.include_router(admin_routes.router)
app.include_router(support_routes.router)
app.include_router(team_routes.router)
app.include_router(clients_routes.router)
app.include_router(client_invite_routes.router)  # приглашения клиентов из раздела «Клиенты» (миграция 0083)
app.include_router(deletion_routes.admin_router)  # заявки на удаление данных, админ (Issue #195)
app.include_router(finance_routes.router)
app.include_router(cost_routes.router)
app.include_router(credit_routes.router)
app.include_router(org_routes.router)
app.include_router(sales_routes.router)
app.include_router(domain_move_routes.router)
app.include_router(project_handoff_routes.router)
app.include_router(proposal_routes.router)
app.include_router(finance_payment_routes.router)  # статусы и оплаты клиентов (Issue #93)
app.include_router(finance_ledger_routes.router)  # ДДС, приходы по клиентам, операции, статьи (Issue #69)
app.include_router(audit_cabinet_routes.router)  # /api/audit: отчеты аудита клиента (Issue #203)
app.include_router(audit_routes.router)  # /public/audit без входа: лимиты и CORS лендинга
app.include_router(admin_audit_routes.router)
app.include_router(admin_leads_routes.router)  # заявки бесплатного аудита (Issue #202)
app.include_router(admin_baseline_routes.router)  # исходный срез показателей сайта (Issue #377)
app.include_router(article_opportunities_routes.router)  # правила улучшения статей, примеры (Issue #859)
app.include_router(admin_repo_routes.router)  # формат статьи канала «репозиторий сайта» (решение 131)
app.include_router(admin_tilda_routes.router)  # подключение Тильды у клиента (Issue #807)
app.include_router(admin_index_gate_routes.router)  # калитка выпуска по индексации (Issue #609)
app.include_router(admin_wm_details_routes.router)  # подробности Вебмастера: проблемы, события, ссылки (Issue #973)
app.include_router(admin_site_links_routes.router)  # входящие ссылки сайта и страницы для ссылок на статью (Issue #971)
app.include_router(admin_strategy_routes.router)  # набор тем стратегии и потолок статей в месяц (Issue #452)
app.include_router(admin_ai_panel_routes.router)  # панель контрольных вопросов к нейросетям (Issue #658)
app.include_router(admin_ai_insights_routes.router)  # выводы из замеров нейросетей, только чтение (Issue #972)
app.include_router(service_activation_routes.router)
app.include_router(package_routes.admin_router)  # тарифы и пакет услуги, админ (Issue #601)
app.include_router(package_routes.client_router)  # пакет услуги в кабинете клиента, чтение (Issue #601)
app.include_router(admin_ai_probe_routes.router)  # лимиты расходов на замеры нейросетей, только суперадмин (Issue #661)
app.include_router(publisher_guard_routes.router)  # запрет публикатора после восстановления (Issue #373)
app.include_router(admin_publication_routes.router)  # «Ждет решения»: unknown, failed, правки клиента (Issue #621)
app.include_router(author_admission.router)  # /api/author/admission: допуск автора по токену GitHub (Issue #1111)
app.include_router(page_edit_routes.router)  # правка вышедших страниц через репозиторий сайта (Issue #1359)
app.include_router(page_watch_routes.router)  # проверка страниц сайта в поиске (решение 1344)
app.include_router(client_analysis_routes.router)  # этапы анализа бизнеса и сайта в кабинете (решение 958)

# проба, план и аудит пускаются на собственный адрес сервера только с именами echo-ai.tech и подтвержденных блогов
# (решение 102, Issue #438): список блогов берется из базы
own_sites.install()

_unguarded = admin_routes.guarded(app)
if _unguarded:  # маршрут админки без require_admin не запускается (docs/ADMIN.md, раздел 2)
    raise RuntimeError("маршруты /api/admin без require_admin и без раздела или require_super: %s" % _unguarded)


def _check_token_key():
    """Без ключа служба стартует (вход работает), но токены аналитики не сохранятся: сбой должен быть виден сразу."""
    try:
        crypto.encrypt("x", "start-check", "yandex", "access")
    except crypto.CryptoError as e:
        logging.getLogger("echo_api").error("Шифрование токенов недоступно: %s", e)
    try:
        crypto._previous_key()
    except crypto.CryptoError as e:
        logging.getLogger("echo_api").error("Прежний ключ шифрования задан неверно: %s", e)


_check_token_key()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": os.getenv("ECHO_VERSION", "development")}
