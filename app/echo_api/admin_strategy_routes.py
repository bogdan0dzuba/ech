"""Стратегия продвижения в админке (Issue #452, docs/STRATEGY.md): набор тем сайта клиента, потолок статей в месяц и
решение человека по темам «нужна проверка» (Issue #624), вход треда набора тем (Issue #516) и вход генерации (#514).
Раздел «clients». Журнал платформы: strategy.topics_import, strategy.month, strategy.topic_review,
strategy.topic_unreview, strategy.topic_ymyl, strategy.topics_input_export, strategy.generation_export; только id, число
тем, хеш и решение, без текста тем.
Шаги подготовки (PR #833, strategy_steps): `steps` в ответе экрана, расчет на сервере, без записи.
Популярные запросы Яндекс Вебмастера клиента (Issue #679) там же, только чтение (GET webmaster-queries).

Набор тем в админке загружает только админ (второй путь: доставка из ech-content,
решение 828): клиент не может положить в свой план непроверенный текст. Набор проверяется целиком
(strategy.validate_topic_set), неверное поле отклоняет весь набор с кодом, номером темы и полем.
"""
import hashlib
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access, strategy_steps
from echo_api import brief as brief_mod
from echo_api import generation_input as gen
from echo_api import site_baseline as sb
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api import topics_input as tin
from echo_api import webmaster_queries as wq
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section, require_super_fresh
from echo_api.database import get_db
from echo_api.models import Client
from echo_api.service_package import month_cap_view

router = APIRouter(prefix="/api/admin/clients", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: StrictStr
    decision: StrictStr
    reason: StrictStr = ""


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: StrictStr


class YmylIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: StrictStr
    ymyl: StrictStr | None  # null снимает значение


class MonthIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month_articles: StrictInt | None = None
    reason: StrictStr | None = None


def _reply(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _client_id(db: Session, raw: str):
    try:
        cid = sb.parse_id(raw)
    except sb.BaselineError:
        return None
    return cid if db.scalar(select(Client.id).where(Client.id == cid)) is not None else None


def _view(db: Session, cid) -> dict:
    out = svc.topic_set_view(db, cid)
    # потолок из тарифа, исключение отдельным полем с причиной (PR #825, З3): стабильный ответ для экрана
    cap = month_cap_view(db, cid)
    out["month_articles"], out["month_articles_source"] = cap["value"], cap["source"]
    out["month_tariff"], out["month_override"] = cap["tariff"], cap["override"]
    out["brief_sha"] = svc.cloud_brief_sha(db, cid)
    out["review"] = svc.review_view(db, cid)
    out.update(strategy_steps.build(db, cid, out))  # шаги и темы плана для ymyl (PR #833)
    return out


def _key_ref(key: str) -> str:
    """Ключ темы в журнал платформы не пишется (это слова запроса): только короткий хеш, чтобы связать записи."""
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:16]


@router.get("/{client_id}/strategy-topics")
def topics_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    return _reply(_view(db, cid))


@router.get("/{client_id}/webmaster-queries")
def webmaster_queries_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Популярные запросы Яндекс Вебмастера клиента (Issue #679) на экране «Набор тем»: только просмотр сотрудником.
    Выгрузки файлом нет: вывод запросов наружу (ech-content, тред на подписке) ждет решения владельца и юриста."""
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    return _reply(wq.view(db, cid))


@router.post("/{client_id}/strategy-topics")
async def topics_import(client_id: str, request: Request, admin: Admin = Depends(require_clients),
                        db: Session = Depends(get_db)):
    raw = await request.body()
    if len(raw) > st.MAX_BYTES * 2:
        return _reply({"error": "too_large"}, 413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):  # глубокая вложенность [[[...]]]: 422, а не 500 (приемка PR 465, З2)
        return _reply({"error": "bad_body"}, 422)
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        ts = svc.import_topic_set(db, cid, admin.user, body)
        access.audit(db, admin.user, "strategy.topics_import", object_id=cid, topics=len(ts.topics), sha256=ts.sha256)
        db.commit()
    except svc.StrategyError as exc:
        db.rollback()
        return _reply({"error": exc.code, **{k: v for k, v in exc.extra.items() if v is not None}}, exc.status)
    return _reply(_view(db, cid), 201)


@router.put("/{client_id}/strategy-month")
def month_set(client_id: str, body: MonthIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    if "month_articles" not in body.model_fields_set:  # снятие только явным null, пустое тело не снимает
        return _reply({"error": "bad_body"}, 422)
    if body.month_articles is not None:
        # исключение сильнее тарифа, а тариф назначает раздел «finance» со свежим входом: так же и исключение
        # (приемка PR 827); снятие исключения (возврат к тарифу) остается за «clients»
        if admin.user.platform_role != "super_admin" and "finance" not in access.sections_of(db, admin.user):
            return _reply({"error": "section_closed"}, 403)
        if fresh_until(admin.session) is None:
            return _reply({"error": "reauth_required"}, 403)
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        svc.set_month(db, cid, body.month_articles, body.reason, admin.user)
        # причина в журнал платформы не пишется (свободный текст): она лежит у клиента и стирается с ним
        access.audit(db, admin.user, "strategy.month", object_id=cid, value=body.month_articles,
                     cleared=body.month_articles is None)
        db.commit()
    except svc.StrategyError as exc:
        db.rollback()
        return _reply({"error": exc.code}, exc.status)
    return _reply(_view(db, cid))


@router.post("/{client_id}/strategy-reviews")
def review_set(client_id: str, body: ReviewIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Решение человека по теме последней версии стратегии (docs/STRATEGY.md, раздел 6в): «new» вместо «нужна проверка»
    или «refuse» с причиной. Действует со следующей сборки стратегии (текущая версия помечается устаревшей)."""
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        svc.review(db, cid, admin.user, body.key, body.decision, body.reason)
        access.audit(db, admin.user, "strategy.topic_review", object_id=cid, decision=body.decision,
                     key=_key_ref(body.key))
        db.commit()
    except svc.StrategyError as exc:
        db.rollback()
        return _reply({"error": exc.code}, exc.status)
    return _reply(_view(db, cid))


@router.post("/{client_id}/strategy-reviews/remove")
def review_remove(client_id: str, body: KeyIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        svc.unreview(db, cid, body.key)
        access.audit(db, admin.user, "strategy.topic_unreview", object_id=cid, key=_key_ref(body.key))
        db.commit()
    except svc.StrategyError as exc:
        db.rollback()
        return _reply({"error": exc.code}, exc.status)
    return _reply(_view(db, cid))


@router.put("/{client_id}/strategy-ymyl")
def ymyl_set(client_id: str, body: YmylIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Тематика ymyl темы согласованного плана (PR #833): называет человек, сервер не угадывает (решения 119, 734).
    План месяца для генерации (approved_plan) несет ее в карточке темы; канал входа ech-content кладет plan.tsv, когда
    она названа у каждой темы. Значение (одно из пяти слов) в журнал платформы пишется, ключ темы только хешем."""
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    try:
        svc.set_ymyl(db, cid, admin.user, body.key, body.ymyl)
        access.audit(db, admin.user, "strategy.topic_ymyl", object_id=cid, ymyl=body.ymyl, key=_key_ref(body.key))
        db.commit()
    except svc.StrategyError as exc:
        db.rollback()
        return _reply({"error": exc.code}, exc.status)
    return _reply(_view(db, cid))


class GenerationIn(BaseModel):
    """ymyl по ключу темы (docs/STRATEGY.md, раздел 6б): сервер его не угадывает, называет человек."""
    model_config = ConfigDict(extra="forbid")
    ymyl: dict[StrictStr, StrictStr] = {}
    plan_sha: StrictStr  # из просмотра: другой согласованный план, чем видел админ, выгружать нельзя (409)


@router.get("/{client_id}/generation-input")
def generation_preview(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Что войдет в выгрузку для генерации (Issue #514): темы согласованного плана с slug, пропущенные с причиной,
    состояние облачного брифа. Только чтение: журнал выгрузки не пишется."""
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    return _reply(gen.preview(db, db.get(Client, cid)))


@router.post("/{client_id}/generation-input")
def generation_export(client_id: str, body: GenerationIn, admin: Admin = Depends(require_super_fresh),
                      db: Session = Depends(get_db)):
    """Архив `content/<slug>/` для закрытого репозитория содержимого: plan.tsv, site-pages.tsv, brief-public.md.
    Только владелец (super_admin) со свежим входом: в архиве облачный бриф, он уходит за пределы России (решение 87), и
    выгрузка пишется в тот же журнал, что `brief-public/export`. Отказ: {"error": код, "message": причина по-русски}."""
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    client = db.get(Client, cid)
    try:
        data, summary = gen.export(db, client, admin.user, body.ymyl, body.plan_sha)
        access.audit(db, admin.user, "brief.export", cid, sha=summary["brief_sha"], recipient=gen.RECIPIENT,
                     schema=brief_mod.EXPORT_SCHEMA_VERSION)
        access.audit(db, admin.user, "strategy.generation_export", cid, version=summary["version"],
                     plan_sha=summary["plan_sha"], topics=summary["topics"], skipped=summary["skipped"])
        db.commit()
    except gen.GenerationError as exc:
        db.rollback()
        return _reply({"error": exc.code, "message": exc.message,
                       **{k: v for k, v in exc.extra.items() if v is not None}}, exc.status)
    return Response(data, media_type="application/zip", headers={
        **NO_STORE, "Content-Disposition": 'attachment; filename="content-%s.zip"' % client.slug})


class TopicsInputIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brief_sha: StrictStr  # полный sha256 облачного брифа из просмотра: другой бриф не выгружается (409 brief_stale)


@router.get("/{client_id}/topics-input")
def topics_input_preview(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Что войдет во вход треда набора тем (Issue #516): состояние облачного брифа, число своих страниц, причина отказа.
    Только чтение, журнал не пишется."""
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    return _reply(tin.preview(db, db.get(Client, cid)))


@router.post("/{client_id}/topics-input")
def topics_input_export(client_id: str, body: TopicsInputIn, admin: Admin = Depends(require_super_fresh),
                        db: Session = Depends(get_db)):
    """Архив `content/<slug>/` для треда набора тем: brief-public.md и site-pages.tsv. Только владелец (super_admin) со
    свежим входом, как `brief-public/export` и `generation-input`: облачный бриф уходит за пределы России (решение 87),
    выгрузка пишется в журнал копий брифа. Отказ: {"error": код, "message": причина по-русски}."""
    cid = _client_id(db, client_id)
    if cid is None:
        return _reply({"error": "not_found"}, 404)
    client = db.get(Client, cid)
    try:
        data, summary = tin.export(db, client, admin.user, body.brief_sha)
        access.audit(db, admin.user, "brief.export", cid, sha=summary["brief_sha"], recipient=tin.RECIPIENT,
                     schema=brief_mod.EXPORT_SCHEMA_VERSION)
        access.audit(db, admin.user, "strategy.topics_input_export", cid, pages=summary["pages"])
        db.commit()
    except tin.TopicsInputError as exc:
        db.rollback()
        return _reply({"error": exc.code, "message": exc.message,
                       **{k: v for k, v in exc.extra.items() if v is not None}}, exc.status)
    return Response(data, media_type="application/zip", headers={
        **NO_STORE, "Content-Disposition": 'attachment; filename="topics-input-%s.zip"' % client.slug})
