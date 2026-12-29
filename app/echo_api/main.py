import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect

from echo_api import (
    admin_routes,
    api_errors,
    api_routes,
    author_admission,
    blog_sweep,
    crypto,
    db_probe,
    dzen_sweep,
    own_sites,
    page_edit,
    page_improve,
    page_merge,
    site_plan_service,
    site_setup,
)
from echo_api.auth_service import load_sessions
from echo_api.body_limit import BodyLimit
from echo_api.config import get_settings
from echo_api.crypto import KeyUnavailable
from echo_api.database import TIMED_OUT
from echo_api.finance import models as finance_models  # noqa: F401  (регистрирует схему finance)
from echo_api.routers import routers
from echo_api.source_limit import RateLimit

get_settings()  # неверная настройка (например, версия согласия) останавливает запуск, а не каждый вход
SESSIONS_RETRY_FIRST = 5   # секунд до первого повтора загрузки набора сессий, дальше пауза удваивается
SESSIONS_RETRY_MAX = 60


async def _load_known_sessions() -> bool:
    try:
        loaded = await run_in_threadpool(load_sessions)
    except Exception:
        logging.getLogger("echo_api").warning("набор сессий ограничителя не загружен (база недоступна?)")
        return False
    logging.getLogger("echo_api").info("сессий в наборе ограничителя: %d", loaded)
    return True


async def _retry_known_sessions() -> None:
    delay = SESSIONS_RETRY_FIRST
    while True:
        await asyncio.sleep(delay)
        if await _load_known_sessions():
            return
        delay = min(delay * 2, SESSIONS_RETRY_MAX)


@asynccontextmanager
async def lifespan(_app):
    """При запуске набор живых сессий ограничителя заполняется из базы (Issue #715), иначе после каждого выката люди с
    сессией считались бы анонимными. Сбой базы не останавливает службу: загрузка повторяется в фоне (Issue #775)."""
    retry = None if await _load_known_sessions() else asyncio.create_task(_retry_known_sessions())
    # досылка первой диагностики сайта, если автозапуск при сохранении не прошел (решение 958)
    site_plan_service.start_sweeper(get_settings())
    # наблюдение настройки сайта под ключ (Issue #1207): проходы по расписанию из базы
    site_setup.start_sweeper()
    # проверка записи домена блога без кнопки (Issue #499)
    blog_sweep.start_sweeper()
    # подключения Дзена (Issue #1928): метатег, готовность и сбои ленты
    dzen_sweep.start_sweeper()
    # правка вышедших страниц (Issue #1359): слияние согласованного и проверка живой страницы
    page_edit.start_sweeper()
    # улучшение страниц без человека (Issue #1605): что и когда править, вернуть ли прежнее
    page_improve.start_sweeper()
    # объединение слабых страниц (этап 3): очередь пачек
    page_merge.start_sweeper()
    try:
        yield
    finally:
        if retry is not None:
            retry.cancel()
            with suppress(asyncio.CancelledError):
                await retry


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


def _route(request: Request) -> str:
    return getattr(request.scope.get("route"), "path", None) or "(маршрут не определен)"


_errors = api_errors.ErrorMeter()
# одни и те же правила CORS у слоя SplitCORS и у ответа 500
_CABINET_ORIGIN = get_settings().app_origin
_PUBLIC_ORIGINS = list(get_settings().audit_origins)


@app.exception_handler(ClientDisconnect)
async def client_gone(request: Request, exc: ClientDisconnect):
    """Тело запроса оборвано (это может сделать любой, и без входа): не сбой сервиса, команду не зовем."""
    return Response(status_code=400)


@app.exception_handler(DBAPIError)
async def database_error(request: Request, exc: DBAPIError):
    """База оборвала команду по сроку (statement_timeout): помогает повтор, поэтому 503, а не 500.
    Команда узнает так же, как о 500: обрыв значит медленный запрос. Прочие ошибки базы идут в unhandled."""
    if getattr(exc.orig, "sqlstate", None) != TIMED_OUT:
        raise exc
    kind, route = type(exc.orig).__name__, _route(request)
    logging.getLogger("echo_api").warning("%s на %s %s: %s", kind, request.method, route, exc.statement)
    _errors.note(request.method, route, kind)
    return JSONResponse({"error": "database_timeout"}, status_code=503)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    """Все, что не поймали выше: ответ 500 и оповещение команде (Issue #628). Starlette после ответа пробрасывает
    исключение дальше, поэтому подробности остаются в журнале службы, как раньше."""
    # ошибку базы после начала ответа Starlette заменяет своим RuntimeError: команде нужна настоящая
    cause = exc.__cause__ if isinstance(exc.__cause__, DBAPIError) else exc
    _errors.note(request.method, _route(request), type(cause).__name__)
    # Этот ответ шлет внешний слой Starlette, снаружи SplitCORS: без своей обертки он уйдет без заголовков CORS, браузер
    # скроет его, и кабинет скажет «Нет связи с сервером» (Issue #1385).
    answer = JSONResponse({"error": "internal_error"}, status_code=500)
    return SplitCORS(answer, cabinet_origin=_CABINET_ORIGIN, public_origins=_PUBLIC_ORIGINS)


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
app.add_middleware(SplitCORS, cabinet_origin=_CABINET_ORIGIN, public_origins=_PUBLIC_ORIGINS)
# все маршруты пакета: новый модуль с router подключается сам (routers.py)
for router in routers():
    app.include_router(router)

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
    """`status` это жизнь процесса и от базы не зависит: по нему и по версии судят проверки снаружи и откат. Связь с базой
    отдельно в `db` (Issue #2047): ее ждет переключение релиза и проверяет сторож."""
    return {"status": "ok", "version": os.getenv("ECHO_VERSION", "development"), "db": db_probe.probe.state()}
