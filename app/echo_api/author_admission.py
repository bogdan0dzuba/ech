"""Допуск исполнителя авторских статей: `POST /api/author/admission` (Issue #1111, #625).

Исполнитель работает в GitHub Actions закрытого репозитория ech-content и видит только файлы Git: по ним не видно, что
клиент на паузе, оплата кончилась, бриф изменен или план заменен. Поэтому перед каждым платным вызовом модели он
спрашивает сервер. Вход по токену GitHub OIDC (echo_api.github_oidc), секретов сервера в ech-content нет.

Как им пользуется исполнитель: docs/CONTENT-GENERATION.md, раздел 2д.

- Порядок: предел тела, токен, разбор тела, база. Без годного токена ответ один и тот же (401 без причины).
- Правила допуска не свои: для статей `content_admission.check` (и `generation_input.prepare` под ним), для набора тем
  `topics_input.preview`, для места в месяце `publishing.importer.month_left`.
- Ответ только `code` и `month_left`: без имен, текста и тарифа.
- Только чтение, и держит это база: транзакция READ ONLY, она же REPEATABLE READ (все проверки видят один снимок).
- Ответ не разрешение впрок: он верен на момент запроса, места в месяце не занимает и на публикацию прав не дает.
- Сбой базы: 503, а не `ok`. В журнал идут только код и начало id проекта.
"""
import logging
import threading
import time
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import brief, content_admission, generation_input, github_oidc, strategy, topics_input
from echo_api import strategy_service as svc
from echo_api.database import get_db
from echo_api.models import Client, Strategy
from echo_api.publishing import importer

PATH = "/api/author/admission"
MAX_BODY = 4096
MAX_TOPICS = 3  # статей за одно задание автора (docs/CONTENT-GENERATION.md, раздел 2)
LOG_EVERY = 60  # секунд между строками журнала об одной причине отказа токену: поток чужих запросов журнал не забивает

log = logging.getLogger("echo_api.author_admission")
router = APIRouter()


def _unique(items: list[str]) -> list[str]:
    if len(set(items)) != len(items):
        raise ValueError("повтор темы")
    return items


ClientSlug = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
TopicSlug = Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=generation_input.MAX_SLUG)]
Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ArticlesRequest(_Strict):
    kind: Literal["articles"]
    client: ClientSlug
    brief_sha: Sha
    plan_sha: Sha
    topics: Annotated[list[TopicSlug], Field(min_length=1, max_length=MAX_TOPICS), AfterValidator(_unique)]
    month: Annotated[str, Field(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")]


class TopicsRequest(_Strict):
    kind: Literal["topics"]
    client: ClientSlug
    brief_sha: Sha


_REQUEST = TypeAdapter(Annotated[ArticlesRequest | TopicsRequest, Field(discriminator="kind")])


def _topic_keys(db: Session, client: Client, slugs: list[str]) -> list[str]:
    """Ключи стратегии по slug строк plan.tsv. Нет такой строки: заведомо чужой ключ, дальше `check` ответит no_topic
    (или более ранней причиной).

    slug считается по списку тем и ключа не хранит: если клиент отклонил тему после выдачи plan.tsv, ее slug мог бы
    перейти к другой теме с похожим запросом, и допуск получила бы отклоненная. Поэтому slug годится, только если он
    ведет к той же теме и по полному согласованному плану, вместе с отклоненными."""
    try:
        prep = generation_input.prepare(db, client)
    except generation_input.GenerationError:
        return ["\0" + s for s in slugs]
    now = {r["slug"]: r["key"] for r in prep["rows"]}
    if prep["plan"]["excluded"]:
        result = db.execute(select(Strategy.result).where(
            Strategy.client_id == client.id, Strategy.site_id == svc.site_of(db, client.id).id,
            Strategy.version == prep["plan"]["version"])).scalar_one()
        result = svc._current(result)
        cards = strategy.cards_by_key(result["topics"])
        full = [cards[k] for k in result["month_plan"]["topics"] if k in cards]
        issued = {r["slug"]: r["key"] for r in generation_input.rows_of(db, client.id, full)[0]}
        now = {s: k for s, k in now.items() if issued.get(s) == k}
    return [now.get(s, "\0" + s) for s in slugs]


def _articles(db: Session, client: Client, req: ArticlesRequest) -> tuple[str, int | None]:
    code = content_admission.check(db, client.slug, req.plan_sha, _topic_keys(db, client, req.topics))
    if code != "ok":
        return code, None
    state = brief.public_state(db, client.id)
    if state["deletion_pending"]:
        return "deletion_pending", None
    if state["full_sha"] != req.brief_sha:
        return "stale_brief", None
    year, month = (int(x) for x in req.month.split("-"))
    left = importer.month_left(db, client.id, year, month, now=datetime.now(UTC))
    return ("ok" if left is None or left >= len(req.topics) else "capped"), left


def _topics(db: Session, client: Client, req: TopicsRequest) -> tuple[str, int | None]:
    view = topics_input.preview(db, client)
    if view["blocked"]:
        return view["blocked"]["code"], None
    return ("ok" if view["brief"]["full_sha"] == req.brief_sha else "stale_brief"), None


def decide(db: Session, req: ArticlesRequest | TopicsRequest) -> tuple[str, int | None, str]:
    """(код, сколько статей месяца еще примет импорт, признак проекта для журнала)."""
    db.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
    client = db.scalar(select(Client).where(Client.slug == req.client))
    if client is None:
        return "no_client", None, "-"
    tag = str(client.id)[:8]
    code, left = (_articles if isinstance(req, ArticlesRequest) else _topics)(db, client, req)
    return code, left, tag


_logged: dict[str, float] = {}
_logged_lock = threading.Lock()


def _log_token(code: str) -> None:
    now = time.monotonic()
    with _logged_lock:
        if now - _logged.get(code, -LOG_EVERY) < LOG_EVERY:
            return
        _logged[code] = now
    log.warning("author_admission token=%s", code)


async def _read(request: Request) -> bytes | None:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY:
        return None
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return None
    return body


def _refuse(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


@router.post(PATH)
async def admission(request: Request, body: bytes | None = Depends(_read), db: Session = Depends(get_db)):
    # тело читается до очереди к базе (решение 1462): недосланное тело без токена не занимает в ней место
    if body is None:
        return _refuse(413, "too_large")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    try:
        if scheme.lower() != "bearer" or not token:
            raise github_oidc.TokenError("missing")
        await run_in_threadpool(github_oidc.verifier.verify, token)
    except github_oidc.KeysUnavailable as exc:
        _log_token(exc.code)
        return _refuse(503, "unavailable")
    except github_oidc.TokenError as exc:
        _log_token(exc.code)
        return _refuse(401, "unauthorized")
    try:
        req = _REQUEST.validate_json(body)
    except ValidationError:
        return _refuse(422, "invalid_request")
    try:
        code, left, tag = await run_in_threadpool(decide, db, req)
    except SQLAlchemyError as exc:  # текст ошибки базы несет параметры запроса: в журнал только ее вид
        log.error("author_admission kind=%s db_error=%s", req.kind, type(exc).__name__)
        return _refuse(503, "unavailable")
    log.log(logging.INFO if code == "ok" else logging.WARNING, "author_admission kind=%s code=%s project=%s", req.kind,
            code, tag)
    return {"code": code, "month_left": left}
