"""Вебмастер в кабинете: добавить сайт клиента и подтвердить права (Issue #113). Клиент из сессии, токен из connection.

Ошибки одной формы {"error": код} (main.py). Токены и тела ответов Яндекса в ответы и журналы не попадают.
"""
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import connections, crypto, first_collect, site_health
from echo_api import webmaster as wm
from echo_api import webmaster_sitemap as sm
from echo_api import yandex_oauth as y
from echo_api.access_providers import check_write, unproven
from echo_api.api_routes import Current, _site, current, owner
from echo_api.database import get_db
from echo_api.gateway import YandexGateway, get_gateway
from echo_api.models import Site
from echo_api.webmaster_collect import MIN_WAIT
from echo_api.yandex_api import VERIFY_METHODS, ApiError, YandexApi, get_api

router = APIRouter(prefix="/api/site/webmaster")

# отказ чтения сайта -> код сбоя источников, как RIGHTS_REFUSAL сборщика (webmaster_collect);
# остальные ошибки отказом не считаются
_READ_REFUSED = {"forbidden": "forbidden", "host_not_found": "not_found"}
# сайт отвечает, а чисел у Яндекса еще нет (№1206, замечание 50): это не отказ, первый сбор ставится и здесь
_READ_PENDING = frozenset({"not_loaded", "not_indexed"})

# код ошибки Яндекса клиента -> (HTTP-статус, код ответа кабинета)
_ERRORS = {
    "forbidden": (403, "webmaster_forbidden"),  # нет права (webmaster:verify?); код Яндекса не проверен
    "hosts_limit": (409, "hosts_limit"),
    "host_not_found": (409, "host_not_found"),  # сайт убран из Вебмастера: добавить заново
    "no_verification_record": (409, "verification_not_ready"),
    "rate_limited": (429, "yandex_rate_limited"),
    "bad_url": (422, "bad_url"),
    "bad_host_id": (422, "bad_host_id"),
    "bad_method": (422, "bad_method"),
}


def _fail(e: ApiError, db: Session, conn, used: bytes, gateway: YandexGateway):
    """Ошибка Яндекса в ответ кабинета.

    Отвергнутый токен (решение 45): одно обновление, если в строке все еще этот токен. Отказ в обновлении переводит
    подключение в «нужно действие» (это делает connections.refresh). Обновилось или токен уже сменил другой процесс:
    просим повторить (запись в Вебмастер повторно сама не отправляется). Подтвердившийся отказ API со свежим токеном
    ставит ежедневная проверка (token_health), с той же защитой от массового сбоя.
    """
    if e.code == "token_rejected":
        try:
            connections.refresh(db, conn, gateway, lambda c, r=used: c.access_token_enc == r)
        except crypto.KeyUnavailable:
            raise
        except y.OAuthRejected:
            raise HTTPException(409, "reconnect_needed") from None
        except (connections.TemporaryError, y.OAuthError, crypto.CryptoError):
            pass  # временный сбой или «Отключить» посреди вызова: статус не меняем
        _alive(db, conn)
        raise HTTPException(503, "yandex_unavailable", headers={"Retry-After": "15"}) from None
    if e.code in _ERRORS:
        status, code = _ERRORS[e.code]
        if status == 429:
            _hold(db, conn.client_id, e)
        headers = {"Retry-After": str(e.retry_after or 60)} if status == 429 else None
        raise HTTPException(status, code, headers=headers) from None
    if e.code == "bad_response":  # формат ответа Яндекса не тот, что в документации: видно в журнале, без значений
        logging.getLogger("echo_api").warning("Вебмастер: ответ Яндекса не разобран")
        raise HTTPException(503, "yandex_bad_reply") from None
    raise HTTPException(503, "yandex_unavailable") from None


def _hold(db: Session, client_id, e: ApiError) -> None:
    """429 на кнопке: тот же срок ожидания, что ставит сборщик (`webmaster_collect`), чтобы и он клиента не трогал."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is not None and site.webmaster_host_id:
        sm.ensure(db, client_id, site_health.norm_subject(site.webmaster_host_id))
    sm.hold(db, client_id, max(MIN_WAIT, e.retry_after or 0), datetime.now(UTC))


def _alive(db: Session, conn):
    """«Отключить» могли нажать, пока шел вызов Яндекса: следующий вызов и ответ по отозванному токену не идут."""
    db.refresh(conn)
    if conn.status == "revoked":
        raise HTTPException(409, "not_connected")


def _site_or_409(db: Session, cur: Current) -> Site:
    site = _site(db, cur.client.id)
    if site is None:
        raise HTTPException(409, "no_site")
    return site


def _token(db: Session, cur: Current, gateway: YandexGateway):
    """(подключение, действующий access-токен, его шифртекст). Те же правила и ошибки, что у поиска счетчиков."""
    conn = connections.get(db, cur.client.id)
    if conn is None or conn.status == "revoked":
        raise HTTPException(409, "not_connected")
    try:
        token, used = connections.access(db, conn, gateway)
        return conn, token, used
    except connections.TemporaryError:
        raise HTTPException(503, "yandex_unavailable") from None
    except crypto.KeyUnavailable:
        raise
    except (y.OAuthError, crypto.CryptoError):
        raise HTTPException(409, "reconnect_needed") from None


def _slot(db: Session, site: Site):
    if not wm.allow_call(db, site):  # слот занимает только запрос, дошедший до Яндекса
        raise HTTPException(429, "webmaster_rate_limited", headers={"Retry-After": str(wm.WEBMASTER_INTERVAL)})


def _save(db: Session, site: Site, url: str, expected_host: str | None, host_id: str, result: dict | None):
    if not wm.store(db, site, url, expected_host, host_id, result):
        raise HTTPException(409, "site_changed")  # адрес или сайт Вебмастера сменили, пока шел вызов
    return wm.view(site)


@router.get("")
def get_state(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Что мы знаем о подтверждении (из базы, Яндекс не вызывается). state=None: данных нет, проверки не было."""
    site = _site(db, cur.client.id)
    doubt = unproven(db, connections.get(db, cur.client.id), site)
    state = wm.view(site)
    if cur.outsider:
        state["instructions"] = None  # код подтверждения видит только тот, кто ведет сайт
    return {**state, **({"unproven": True} if doubt else {})}


@router.post("/add")
def add_site(
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: YandexGateway = Depends(get_gateway),
    api: YandexApi = Depends(get_api),
    collector=Depends(first_collect.get_runner),
    collect_deps=Depends(first_collect.get_deps),
):
    """Добавить сайт клиента в его Вебмастер (повтор безопасен: «уже добавлен» не ошибка) и получить код. Сайт уже
    подтвержден в аккаунте клиента: ставится первый сбор чисел Вебмастера (first_collect; права сборщик читает сам)."""
    site = _site_or_409(db, cur)
    url, before = site.url, site.webmaster_host_id
    conn, token, used = _token(db, cur, gateway)
    if not check_write(conn):
        raise HTTPException(403, "write_consent_required")
    _slot(db, site)
    try:
        host_id = api.webmaster_add_host(token, url)["host_id"]
    except ApiError as e:
        _fail(e, db, conn, used, gateway)
    _alive(db, conn)
    _save(db, site, url, before, host_id, None)  # сайт добавлен: запоминаем сразу, даже если чтение кода не удастся
    try:
        result = api.webmaster_verification(token, host_id)
    except ApiError as e:
        _fail(e, db, conn, used, gateway)
    _alive(db, conn)
    view = _save(db, site, url, host_id, host_id, result)
    if result["state"] == "VERIFIED":
        first_collect.safely(cur.client.id, ("webmaster",), collector, collect_deps)
    return view


@router.post("/check")
def check(
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: YandexGateway = Depends(get_gateway),
    api: YandexApi = Depends(get_api),
    collector=Depends(first_collect.get_runner),
    collect_deps=Depends(first_collect.get_deps),
):
    """Прочитать у Яндекса состояние подтверждения (для сайта, выбранного или добавленного ранее). Права подтверждены, а
    сводка прочитана или ее у Яндекса еще нет: ставится первый сбор чисел Вебмастера (first_collect), без ожидания
    суточного сбора. Сбор того же сайта только что был или ждет: повторно не ставится (first_collect.tried, waiting)."""
    site = _site_or_409(db, cur)
    if not site.webmaster_host_id:
        raise HTTPException(409, "no_host")
    if not wm.host_matches(site):
        raise HTTPException(409, "host_mismatch")
    url, host_id = site.url, site.webmaster_host_id
    conn, token, used = _token(db, cur, gateway)
    _slot(db, site)
    try:
        result = api.webmaster_verification(token, host_id)
    except ApiError as e:
        _fail(e, db, conn, used, gateway)
    _alive(db, conn)
    view = _save(db, site, url, host_id, host_id, result)
    # Кнопка делает два первых чтения сборщика (права по списку сайтов, затем сводка сайта, решение 132) и запоминает
    # отказ так же, как сборщик (Issue #758), иначе плашка в кабинете пропала бы до суточного сбора. Поиск и диагностику
    # читает сборщик: после удачного чтения сразу первым сбором (first_collect, решение 840), дальше суточный сбор.
    view["read"] = _read_site(db, site, api, token, host_id) if result["state"] == "VERIFIED" else None
    ran = {"ok": first_collect.tried, "pending": first_collect.waiting}.get(view["read"])
    if ran is not None and not ran(db, cur.client.id):
        first_collect.safely(cur.client.id, ("webmaster",), collector, collect_deps)
    return view


def _read_site(db: Session, site: Site, api: YandexApi, token: str, host_id: str) -> str:
    """Два первых чтения сборщика: проверка прав по списку сайтов (`webmaster_collect.rights`) и сводка сайта
    (`webmaster_summary`, первое чтение источника indexing). Право hostinfo, в аккаунте клиента ничего не создается.
    ok: список подтверждает сайт и Яндекс отдал сводку (остальные источники, поиск и диагностику, читает только суточный
    сбор); refused: отказ (403, сайта нет в Вебмастере, список отрицает подтверждение), он записан в источники
    Вебмастера, и кабинет покажет «нет доступа к данным»; pending: права есть, а данных по сайту у Яндекса еще нет
    (`_READ_PENDING`), причину запишет первый сбор; unknown: Яндекс не ответил, формат не тот, лимит или
    отвергнутый токен (токен решает ежедневная проверка): ничего не пишем, прежнее состояние остается."""
    try:
        verified = api.webmaster_host_verified(token, host_id)
        if verified is None:
            return "unknown"
        if verified:
            api.webmaster_summary(token, host_id)
    except ApiError as e:
        if e.code in _READ_PENDING:
            return "pending"
        if e.code == "rate_limited":
            _hold(db, site.client_id, e)
        code = _READ_REFUSED.get(e.code)
        if code is None:
            return "unknown"
        _remember_refusal(db, site, host_id, code)
        return "refused"
    if not verified:
        _remember_refusal(db, site, host_id, "forbidden")
        return "refused"
    return "ok"


def _remember_refusal(db: Session, site: Site, host_id: str, code: str) -> None:
    """Отказ читать сайт запоминается кодом сбоя в трех источниках Вебмастера, как у сборщика (`_rights_refused`). Время
    записи берем после сохранения проверки (`wm_checked_at`): свежее побеждает, и отказ остается главнее кнопки."""
    started = datetime.now(UTC)
    for source in ("indexing", "search", "diagnostics"):
        site_health.record_error(db, site.client_id, source, host_id, code, started_at=started)
    db.commit()


class VerifyBody(BaseModel):
    method: str


@router.post("/verify")
def verify(
    body: VerifyBody,
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: YandexGateway = Depends(get_gateway),
    api: YandexApi = Depends(get_api),
    placer: wm.Placer | None = Depends(wm.get_placer),
    collector=Depends(first_collect.get_runner),
    collect_deps=Depends(first_collect.get_deps),
):
    """Запустить проверку выбранным способом. Код клиент уже разместил по инструкции (или его кладет `placer`).
    Яндекс ответил «подтверждено»: ставится первый сбор чисел Вебмастера (first_collect; права сборщик читает сам)."""
    if body.method not in VERIFY_METHODS:
        raise HTTPException(422, "bad_method")
    site = _site_or_409(db, cur)
    if not site.webmaster_host_id:
        raise HTTPException(409, "no_host")
    if not wm.host_matches(site):
        raise HTTPException(409, "host_mismatch")
    url, host_id = site.url, site.webmaster_host_id
    conn, token, used = _token(db, cur, gateway)
    if not check_write(conn):
        raise HTTPException(403, "write_consent_required")
    _slot(db, site)
    try:
        current_state = api.webmaster_verification(token, host_id)  # создает код, если его не было
        if current_state["state"] == "VERIFIED":
            result = current_state
        elif current_state["uin"] is None:
            raise HTTPException(409, "verification_not_ready")  # Яндекс не выдал код: проверять нечего
        else:
            _alive(db, conn)
            if placer is not None and body.method in placer.methods:
                if not placer.place(body.method, current_state["uin"], site):
                    raise HTTPException(409, "placement_failed")
            _alive(db, conn)
            try:
                result = api.webmaster_start_verification(token, host_id, body.method)
            except ApiError as e:
                if e.code != "already_in_progress":
                    raise
                _alive(db, conn)
                result = api.webmaster_verification(token, host_id)  # уже идет: показываем, что есть
    except ApiError as e:
        _fail(e, db, conn, used, gateway)
    _alive(db, conn)
    view = _save(db, site, url, host_id, host_id, result)
    if result["state"] == "VERIFIED":
        first_collect.safely(cur.client.id, ("webmaster",), collector, collect_deps)
    return view
