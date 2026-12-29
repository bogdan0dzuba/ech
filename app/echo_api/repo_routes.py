"""Доступ к репозиторию сайта в кабинете (канал «репозиторий сайта», решение 131, docs/SITE-REPO.md, разделы 2 и 9):
/api/repo-access.

Клиент берется из сессии (api_routes.current), менять доступ может только владелец клиента; режим «поддержка» только
читает. Токен приходит в теле запроса, проверяется чтением на api.github.com и сохраняется зашифрованным; в ответы,
журналы и сообщения об ошибках он не попадает (ответы GitHub в причины не копируются). Ответы не кэшируются.
Формат статьи (каталог, адрес, поля): сервер сам предлагает его по репозиторию (`POST /format/detect`, договор
`.echo-ai.json` или распознавание генератора), владелец клиента подтверждает предложение высокой уверенности
(`POST /format/confirm`), остальное подтверждает админ Echo AI (решение 895 (4), docs/SITE-REPO-ISOLATION.md, раздел 6).
"""
from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import repo_access as ra
from echo_api import repo_notice, repo_reach, repo_suggest, service_hold, shown_version
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.models import Site
from echo_api.publishing.live import place_conflict
from echo_api.publishing.repo_format import FormatError
from echo_api.route_tools import reply

router = APIRouter(prefix="/api/repo-access")


def _error(code: str, status: int = 422) -> JSONResponse:
    extra = {"Retry-After": str(ra.CHECK_INTERVAL)} if code in ("rate_limited", "busy") else None
    return reply({"error": code}, status, extra)


def _view(db: Session, client_id) -> dict:
    return ra.view(ra.get(db, client_id), ra.state(db, client_id), ra.consent_version(db, client_id))


class AccessBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: StrictStr = Field(max_length=300)
    # repr=False: тело запроса с токеном не печатается в отладочных выводах pydantic
    token: StrictStr = Field(max_length=300, repr=False)
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


@router.get("")
def get_access(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return reply(_view(db, cur.client.id))


@router.put("")
def put_access(body: AccessBody, tasks: BackgroundTasks, cur: Current = Depends(owner), db: Session = Depends(get_db),
               checker: ra.Checker = Depends(ra.get_checker), post: repo_notice.Post = Depends(repo_notice.get_post)):
    """Проверить доступ чтением и сохранить. Непроверенный доступ не сохраняется, прежний остается как был. О новом
    доступе узнают владельцы проекта и команда (решение __PR__)."""
    # одобренная или просроченная заявка на удаление, закрытый клиент (#627)
    if service_hold.is_held(db, cur.client.id, service_hold.FULL):
        db.rollback()
        return _error("service_hold", 409)
    place = db.scalar(select(Site.blog_place).where(Site.client_id == cur.client.id))
    if place_conflict(place, "repo"):  # ответ «На поддомене» или «Блога пока нет» (решение 768): сначала поменять ответ
        db.rollback()
        return _error("place_blog", 409)
    try:
        ra.connect(db, checker, cur.client.id, cur.user.id, body.repo, body.token, consent=body.consent,
                   consent_version=body.consent_version)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    answer = reply(_view(db, cur.client.id))
    repo_notice.tell(db, post, tasks, cur.client.id, repo_notice.CONNECTED)
    return answer


@router.post("/check")
def check_access(cur: Current = Depends(owner), db: Session = Depends(get_db),
                 checker: ra.Checker = Depends(ra.get_checker)):
    """Проверить сохраненный доступ заново. Временный сбой GitHub: статус не меняется, в ответе поле problem."""
    if service_hold.is_held(db, cur.client.id, service_hold.FULL):  # репозиторий такого клиента уже не читаем (#764)
        db.rollback()
        return _error("service_hold", 409)
    try:
        _, transient = ra.recheck(db, checker, cur.client.id, cur.user.id)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    body = _view(db, cur.client.id)
    if transient is not None:
        body["problem"] = transient
    return reply(body)


class ConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


@router.post("/consent")
def post_consent(body: ConsentBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Подтвердить новый текст согласия для сохраненного доступа без нового ключа (текст обновился после сохранения)."""
    if not body.consent:
        return _error("consent_required")
    try:
        ra.reconfirm_consent(db, cur.client.id, cur.user.id, body.consent_version)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    return reply(_view(db, cur.client.id))


class AutoMergeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    consent_version: StrictStr | None = Field(default=None, max_length=32)


@router.put("/auto-merge")
def put_auto_merge(body: AutoMergeBody, tasks: BackgroundTasks, cur: Current = Depends(owner),
                   db: Session = Depends(get_db), post: repo_notice.Post = Depends(repo_notice.get_post)):
    """Согласие «сливать статьи автоматически» (Issue #755): включение с версией текста из кабинета, выключение
    одним запросом. Под остановкой обслуживания включить нельзя, выключить можно всегда. О включении узнают владельцы
    проекта и команда (решение __PR__)."""
    if body.enabled and service_hold.is_held(db, cur.client.id, service_hold.FULL):
        db.rollback()
        return _error("service_hold", 409)
    was = ra.auto_merge_on(ra.get(db, cur.client.id))
    try:
        ra.set_auto_merge(db, cur.client.id, cur.user.id, body.enabled, body.consent_version)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    answer = reply(_view(db, cur.client.id))
    if body.enabled and not was:
        repo_notice.tell(db, post, tasks, cur.client.id, repo_notice.AUTO_MERGE)
    return answer


@router.post("/format/detect")
def detect_format(cur: Current = Depends(owner), db: Session = Depends(get_db),
                  detector: repo_suggest.Detector = Depends(repo_suggest.get_detector)):
    """Изучить репозиторий и предложить формат (только чтение, пределы проверки доступа). Вызывает кабинет сам, пока
    формата нет: после подключения, один раз при открытии экрана, после «Проверить доступ» и по кнопке «Изучить
    репозиторий заново» (решение 1018 (1)). Подтвержденный формат не меняется:
    409 format_confirmed."""
    row = ra.get(db, cur.client.id)
    if row is not None and row.status != "revoked" and row.format_confirmed_at is not None and row.format:
        db.rollback()
        return _error("format_confirmed", 409)
    try:
        body = repo_suggest.suggest_format(db, detector, cur.client.id)
    except ra.ConnectError as e:
        db.rollback()
        return _error(e.code, e.status)
    if ra.store_proposal(db, cur.client.id, cur.user.id, body, "client") is None:
        return _error("repo_changed", 409)  # репозиторий сменили, пока читали: предложение отброшено
    return reply(_view(db, cur.client.id))


class ConfirmFormatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal: StrictStr = Field(min_length=1, max_length=64)  # отпечаток предложения, которое видел клиент


@router.post("/format/confirm")
def confirm_format(body: ConfirmFormatBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Подтвердить предложенный формат (только высокая уверенность; иначе 409 team_review: проверяет команда)."""
    if service_hold.is_held(db, cur.client.id, service_hold.FULL):
        db.rollback()
        return _error("service_hold", 409)
    try:
        ra.confirm_proposal(db, cur.client.id, cur.user.id, body.proposal)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    except FormatError as e:
        db.rollback()
        return reply({"error": "format", "code": e.code}, 422)
    repo_reach.check_later(cur.client.id)
    return reply(_view(db, cur.client.id))


@router.delete("")
def delete_access(cur: Current = Depends(owner), db: Session = Depends(get_db),
                  checker: ra.Checker = Depends(ra.get_checker), expected: shown_version.Expected = None):
    """Отключить: стереть токен у нас (всегда), затем попытаться отозвать его в GitHub. Отзыв не ограничивается
    частотой проверок: отключение не должно ждать. expected: версия доступа с экрана, он уже другой:
    409 connection_changed."""
    try:
        result = ra.disconnect(db, checker, cur.client.id, cur.user.id, expected)
    except ra.ConnectError as e:  # owner_only: проект передали, пока запрос ждал
        return _error(e.code, e.status)
    if not result["disconnected"]:
        return _error("not_connected", 409)
    extra = {k: result[k] for k in ("method", "app_page") if k in result}  # приложение: удаляет клиент в GitHub
    return reply({"remote_revoked": result["remote_revoked"], **extra})
