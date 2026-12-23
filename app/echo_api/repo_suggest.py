"""Предложение формата статьи для админки (канал «репозиторий сайта», этап 4а, Issue #754; docs/SITE-REPO.md, раздел 3).

Сервер читает репозиторий сайта ключом клиента (только чтение, `publishing/repo_detect.py`) и предлагает формат;
сохраняет формат только админ прежним `PUT .../repo-access/format`. Здесь ничего не пишется ни в базу (кроме отметки
времени обращения, общей с проверками кабинета), ни в репозиторий клиента. Пределы те же, что у проверки доступа:
одно обращение к GitHub в CHECK_INTERVAL секунд на клиента и не больше MAX_PARALLEL одновременно на процесс.
"""
import logging

from sqlalchemy.orm import Session

from echo_api import crypto, github_app, repo_access, service_hold
from echo_api.database import session_factory
from echo_api.publishing import github_repo as gh
from echo_api.publishing import live_page
from echo_api.publishing.repo_detect import DetectError, Suggestion, suggest

log = logging.getLogger("echo_api.repo_suggest")
BUDGET = 60.0  # секунд на все чтения одного предложения (дерево, конфиг, образцы, workflow)
# отказ доступа: как у проверки в кабинете (422); сбой сети или предел GitHub: повторить позже (503)
LATER = frozenset({"network", "github_rate_limited", "unexpected"})


class Detector:
    """Тесты подменяют transport (поддельный GitHub) и live_check (поддельный сайт)."""

    def __init__(self, transport=None, live_check=None):
        self._transport = transport
        self._live_check = live_check or live_page.check

    def run(self, token: str, repo: str, site_url: str, github_done=lambda: None) -> Suggestion:
        client = gh.GitHubClient(token, repo, transport=self._transport, budget=BUDGET)
        try:
            return suggest(client, site_url, live_check=self._live_check, github_done=github_done)
        finally:
            client.close()


def get_detector() -> Detector:
    return Detector()


def suggest_format(db: Session, detector: Detector, client_id) -> dict:
    """Предложение для клиента. ConnectError: service_hold 409 (клиент закрыт или идет удаление: его репозиторий
    не читаем, как в кабинете), no_access 409, needs_action 409, consent_outdated 409 (доступ сохранен с прежним
    текстом согласия, клиент сохраняет его заново), no_site 422, rate_limited 429,
    reconnect_needed 409, busy 503, коды проверки доступа 422, сбой GitHub 503 (network, unexpected,
    github_rate_limited: предел GitHub, повторять позже, а не через 10 секунд). KeyUnavailable идет наружу."""
    if service_hold.is_held(db, client_id, service_hold.FULL):
        raise repo_access.ConnectError("service_hold", 409)
    row = repo_access.get(db, client_id)
    if row is None or row.status == "revoked":
        raise repo_access.ConnectError("no_access", 409)
    if row.status != "active":
        raise repo_access.ConnectError("needs_action", 409)  # сначала клиент сохраняет доступ заново
    if not repo_access.consent_valid(row, repo_access.consent_version(db, client_id)):
        # клиент согласился с прежним текстом: чтения настроек сборки и образцов страниц в нем могло не быть
        raise repo_access.ConnectError("consent_outdated", 409)
    site = repo_access.site_of(db, client_id)
    if site is None or not site.url:
        raise repo_access.ConnectError("no_site")
    if not repo_access.allow_call(db, client_id):
        raise repo_access.ConnectError("rate_limited", 429)
    row = repo_access.get(db, client_id)
    if row is None or row.status != "active" or not row.repo:  # отключили или сломали, пока шли к allow_call
        db.rollback()
        raise repo_access.ConnectError("no_access", 409)
    repo, site_url = row.repo, site.url
    try:
        token = repo_access.token_for(row, write=False)  # только чтение; ключ не покидает процесс
    except crypto.KeyUnavailable:
        db.rollback()
        raise
    except crypto.CryptoError:
        db.rollback()
        raise repo_access.ConnectError("reconnect_needed", 409) from None
    except github_app.AppError as e:  # установку удалили или GitHub не ответил: читать нечем
        db.rollback()
        raise repo_access.ConnectError(e.code, 409 if e.permanent else 503) from None
    db.rollback()  # на время обращения к GitHub транзакцию не держим
    if not repo_access._SLOTS.acquire(blocking=False):  # noqa: SLF001 - общий предел обращений к GitHub
        raise repo_access.ConnectError("busy", 503)
    held = [True]

    def release() -> None:  # один раз: после чтений GitHub (до проверки живого сайта) или по выходу
        if held[0]:
            held[0] = False
            repo_access._SLOTS.release()  # noqa: SLF001

    try:
        result = detector.run(token, repo, site_url, github_done=release)
    except DetectError as e:
        raise repo_access.ConnectError(e.code, 503 if e.code in LATER else 422) from None
    finally:
        release()
    body = result.to_json()
    body["repo"] = repo
    return body


def study(client_id, user_id, detector: Detector) -> None:
    """Изучить репозиторий сразу после подключения по ссылке клиента, уже после ответа ему: кабинет изучает сам, только
    когда экран открыт, а сотрудника здесь нет. Не вышло: изучит кабинет, когда его откроют. Не бросает."""
    with session_factory()() as db:
        try:
            row = repo_access.get(db, client_id)
            if row is None or row.format_confirmed_at is not None:
                return
            repo_access.store_proposal(db, client_id, user_id, suggest_format(db, detector, client_id), "system")
        except repo_access.ConnectError as e:
            db.rollback()
            log.info("формат статьи после подключения по ссылке не предложен (%s)", e.code)
        except Exception as e:  # noqa: BLE001 - ответ клиенту уже ушел, доступ сохранен; в тексте может быть адрес
            db.rollback()
            log.warning("формат статьи после подключения по ссылке: сбой %s", type(e).__name__)
