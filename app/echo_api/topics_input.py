"""Вход треда, который готовит набор тем стратегии (Issue #516, решение 130; docs/CONTENT-GENERATION.md, раздел 2б).

До согласованного плана у клиента нет выгрузки для генерации (`generation_input` требует план), а набору тем нужны те же
облачный бриф и список своих страниц сайта. Эта выгрузка отдает их отдельно, до плана:
  brief-public.md  облачный бриф последней одобренной версии, побайтно (тот же brief.export_public, получатель
                   ech-content, путь content/<slug>/brief-public.md, решение 87): тред считает по нему brief_sha
                   набора
  site-pages.tsv   свои страницы сайта, тот же список и формат, что у выгрузки для генерации
                   (generation_input.site_pages)

Раскладка архива та же, что у выгрузки для генерации (`content/<slug>/`): файлы ложатся в ech-content теми же путями и
позже заменяются выгрузкой для генерации. Набор тем тред возвращает JSON-ом; загружает его админ на том же экране
(`POST .../strategy-topics`, проверка strategy.validate_topic_set), сервер сверяет brief_sha с текущим брифом.

Чего нет (AGENTS.md, решения 100 п. 7 и 110): чисел и запросов Search Console и GA4, запросов и чисел Яндекса (#679:
запросы двух наших сайтов идут каналом входа, queries_export.py, у внешних клиентов передача маскированного списка еще
не включена, #1773), контактов брифа (бриф только из белого списка полей).
Архив детерминирован: одни данные дают одни байты.
"""
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import client_slug, service_hold, work_access
from echo_api import generation_input as gen
from echo_api import strategy_service as svc
from echo_api.models import Brief, Client

RECIPIENT = gen.RECIPIENT  # ech-content: файлы ложатся туда же, куда шаг 3 цикла генерации

MESSAGES = {
    "no_site": "У клиента не сохранен сайт: набор тем не для чего готовить.",
    "public_client": "Для собственного клиента Echo AI вход пока не выгружается: его папка в публичном репозитории, "
                     "списка страниц там нет. До выравнивания (Issue #440) набор тем Echo AI готовится вручную.",
    "slug_random": "Читаемое имя клиента (папка в ech-content) из адреса сайта не назначить: адрес сайта без имени "
                   "или все варианты заняты: переименуйте клиента вручную в списке клиентов.",
    "work_unavailable": gen.MESSAGES["work_unavailable"],
    "service_hold": gen.MESSAGES["service_hold"],
    "no_brief": gen.MESSAGES["no_brief"],
    "brief_stale": "Облачный бриф изменился после просмотра: откройте выгрузку заново.",
    "incomplete": gen.MESSAGES["incomplete"],
    "pii_found": gen.MESSAGES["pii_found"],
    "not_approved_brief": gen.MESSAGES["not_approved_brief"],
    "deletion_pending": gen.MESSAGES["deletion_pending"],
}


class TopicsInputError(gen.GenerationError):
    @property
    def message(self) -> str:
        return MESSAGES.get(self.code, self.code)


def _check_client(db: Session, client: Client) -> None:
    """Отказы до брифа, в порядке: остановка обслуживания, нет сайта, клиент Echo AI, случайный slug."""
    reason = service_hold.service_hold(db, client.id)
    if reason is not None and not brief_mod.deletion_pending(db, client.id):
        # заявка на удаление отказывает на шаге брифа своим кодом deletion_pending (решение 79), как у генерации
        raise TopicsInputError("service_hold", hold=reason)
    if not work_access.allows(db, client.id, "topics"):
        raise TopicsInputError("work_unavailable")
    if svc.site_of(db, client.id) is None:
        raise TopicsInputError("no_site")
    if client.slug in brief_mod.PUBLIC_REPO_CLIENTS:
        raise TopicsInputError("public_client")
    # случайный slug выгрузка заменяет читаемым из адреса сайта (решение 825): отказ, только когда имя не назначить, а
    # ручное переименование возможно; случайный slug с привязками остается папкой клиента навсегда
    if client_slug.needs_manual(db, client):
        raise TopicsInputError("slug_random")


def _brief_block(state: dict, has_brief: bool) -> str | None:
    """Порядок как у просмотра выгрузки для генерации (generation_input.preview), плюс «брифа нет вовсе»."""
    if state["deletion_pending"]:
        return "deletion_pending"
    if not has_brief:
        return "no_brief"
    if state["missing"]:
        return "incomplete"
    if state["findings"]:
        return "pii_found"
    return None if state["approved"] else "not_approved_brief"


def preview(db: Session, client: Client) -> dict:
    """Что войдет в выгрузку: состояние брифа и число своих страниц. Журнал не пишется, текст брифа не отдается."""
    state = brief_mod.public_state(db, client.id)
    out = {"slug": client.slug, "slug_auto": None, "blocked": None, "pages": len(gen.site_pages(db, client.id)),
           "brief": {"ready": state["ready"], "approved": state["approved"], "full_sha": state["full_sha"],
                     "deletion_pending": state["deletion_pending"]}}
    out["slug_auto"] = client_slug.auto_candidate(db, client)  # имя, которое выгрузка назначит сама
    try:
        _check_client(db, client)
        code = _brief_block(state, db.get(Brief, client.id) is not None)
        if code:
            raise TopicsInputError(code)
    except TopicsInputError as exc:
        out["blocked"] = {"code": exc.code, "message": exc.message}
    return out


def export(db: Session, client: Client, admin_user, brief_sha) -> tuple[bytes, dict]:
    """Архив content/<slug>/ (brief-public.md, site-pages.tsv) и запись выгрузки брифа в журнал копий (решение 87).
    brief_sha это полный sha256 из просмотра: бриф, измененный после просмотра, не выгружается (409 brief_stale).
    Случайный slug сначала заменяется читаемым из адреса сайта (решение 825), отказ дальше откатывает и его.
    Коммит делает вызывающий. Возвращает (zip, сводка для журнала платформы)."""
    client_slug.auto_assign(db, client.id)
    _check_client(db, client)
    try:
        exported = brief_mod.export_public(db, client.id, brief_sha, admin_user.id, RECIPIENT)
    except brief_mod.BriefError as exc:
        raise TopicsInputError(gen.BRIEF_ERRORS.get(exc.code, exc.code)) from None
    pages = gen.site_pages(db, client.id)
    files = {"brief-public.md": exported["text"].encode("utf-8"),
             "site-pages.tsv": gen.site_pages_tsv(pages, brief_mod.client_words(db, client.id)).encode("utf-8")}
    summary = {"brief_sha": exported["full_sha"], "pages": len(pages)}
    return gen.archive(client.slug, files), summary
