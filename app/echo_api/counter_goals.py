"""Цели-заявки в счетчике Метрики клиента: создаем сами (Issue #2233, docs/SITE-SETUP.md, раздел 4). Раньше клиенту без
целей кабинет отвечал «создайте цель в Метрике».

Вызывает сбор Метрики (`metrika_collect._auto_goals`), когда цели выбирает сервер. `ensure` получает прочитанный список
целей счетчика и, если заявок по нему не посчитать, создает недостающие из GOALS. Берет их потом `lead_goals.pick`.

Правила:
- Пишем только с согласием на действие counter_goals, правом metrika:write и в счетчик этого сайта
  (`site_setup.setting_block`). Иначе ничего не меняем: чего не хватает, скажет карточка «Настройка сайта».
- Только добавляем: чужие цели не меняем и не удаляем. Есть хоть одна однозначная цель: заявки уже считаются, новых не
  заводим, чтобы числа клиента не сменили смысл.
- Строка журнала `site_setup_op` фиксируется до записи, на каждую цель своя. Исход неизвестен: решает следующее чтение.
- Создали, а цель потом удалили: это выбор человека, второй раз не создаем. Отказ повторяем через RETRY.
Звонок не создаем: эту цель Метрика заводит сама, когда к ней приходят данные о звонках.
В журнал службы идут только коды."""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from echo_api import connections, lead_goals, site_setup
from echo_api.collect_budget import Budget
from echo_api.models import SiteSetupOp, now
from echo_api.yandex_api import ApiError, host_of

ACTION = "counter_goals"  # site_setup.GOALS: взять оттуда нельзя, он сам загружает сбор Метрики
FORM, MESSENGER = "form", "messenger"
GOALS = {FORM: {"name": "Отправка формы (Echo AI)", "type": "form",
                "conditions": [{"type": "form", "url": "all_forms"}]},
         MESSENGER: {"name": "Переход в мессенджер (Echo AI)", "type": "messenger",
                     "conditions": [{"type": "messenger", "url": "all_messengers"}]}}
RETRY = timedelta(days=7)
CERTAIN = ("forbidden", "rejected", "rate_limited", "token_rejected", "not_found")  # цель точно не создана


def _same_action(kind: str) -> tuple[str, ...]:
    """Типы целей, которые засчитывают то же действие, что и наша цель kind."""
    return next(types for types in lead_goals.LEAD_ACTIONS if kind in types)


def _has(goals: list[dict], kind: str) -> bool:
    """Есть ли в счетчике цель на это действие; выключенная тоже: выключил ее человек."""
    return any(g.get("type") in _same_action(kind) for g in goals)


def _settle(factory, client_id, subject: str, goals: list[dict]) -> bool:
    """Запись, исход которой не узнали: решает список целей. True: рано судить, в списке цель могла еще не появиться."""
    wait = False
    with factory() as db:
        for op in db.scalars(select(SiteSetupOp).where(
                SiteSetupOp.client_id == client_id, SiteSetupOp.action == ACTION,
                SiteSetupOp.status.in_(site_setup.OPEN))).all():
            mine = op.resource == subject
            if mine and _has(goals, op.after.get("type", "")):
                site_setup._finish_op(db, op.id, site_setup.OPEN, "done")
            elif mine and op.created_at > now() - site_setup.RECONCILE_AFTER:
                wait = True
            else:
                site_setup._finish_op(db, op.id, site_setup.OPEN, "failed", error="not_applied")
    return wait


def _missing(factory, client_id, subject: str, goals: list[dict]) -> list[str]:
    """Каких целей не хватает. Пусто и тогда, когда заявки уже считаются целями, которые завели не мы."""
    with factory() as db:
        ours = {op.after.get("type") for op in db.scalars(select(SiteSetupOp).where(
            SiteSetupOp.client_id == client_id, SiteSetupOp.action == ACTION, SiteSetupOp.resource == subject,
            SiteSetupOp.status == "done")).all()}
    if not ours and lead_goals.pick(goals)[0]:
        return []
    return [kind for kind in GOALS if kind not in ours and not _has(goals, kind)]


def _open(factory, client_id, subject: str, kind: str):
    """(номер строки журнала, None) или (None, почему не пишем). Согласие, право, остановка клиента и выбор человека
    перечитываются здесь, прямо перед записью."""
    with factory() as db:
        block = site_setup.setting_block(db, client_id, subject, ACTION)
        if block is not None:
            return None, "no_" + block
        setup, conn = site_setup.setup_of(db, client_id), connections.get(db, client_id)
        if setup is None or setup.consent_at is None or conn is None:
            return None, "no_consent"
        if not lead_goals.open_to_auto(site_setup.site_of(db, client_id)):
            return None, "by_human"
        last = next((op for op in db.scalars(select(SiteSetupOp).where(
            SiteSetupOp.site_id == setup.site_id, SiteSetupOp.action == ACTION, SiteSetupOp.resource == subject)
            .order_by(SiteSetupOp.created_at.desc())) if op.after.get("type") == kind), None)
        if (last is not None and last.status == "failed" and last.error != "rate_limited"
                and not last.after.get(site_setup.RENEWED) and last.created_at > now() - RETRY
                and last.created_at >= setup.consent_at):
            return None, "waiting"
        site_setup._lock_people(db, client_id, setup.consent_by)
        op = SiteSetupOp(client_id=client_id, site_id=setup.site_id, host=setup.host, action=ACTION, status="sent",
                         resource=subject, before={}, after={"type": kind}, actor_user_id=setup.consent_by,
                         actor_role="client")
        db.add(op)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return None, "waiting"
        return op.id, None


def _create(factory, client_id, api, token: str, counter: int, kind: str) -> str:
    op_id, why = _open(factory, client_id, str(counter), kind)
    if op_id is None:
        return why
    try:
        goal = api.metrika_create_goal(token, counter, GOALS[kind])
    except ApiError as e:
        with factory() as db:
            site_setup._finish_op(db, op_id, site_setup.OPEN, "failed" if e.code in CERTAIN else "unknown",
                                  error=e.code)
        return "failed_" + e.code
    with factory() as db:
        site_setup._finish_op(db, op_id, site_setup.OPEN, "done", after={"type": kind, "goal": str(goal)})
    return "created"


def _host(factory, client_id) -> str | None:
    with factory() as db:
        setup = site_setup.setup_of(db, client_id)
        return setup.host if setup is not None else None


def ensure(factory, client_id, api, token: str, counter: int, goals: list[dict], budget: Budget | None) -> list[str]:
    """Итоги словами, по одному на цель; пусто: создавать нечего. Сбой создания сбор чисел не останавливает."""
    subject = str(counter)
    if _settle(factory, client_id, subject, goals):
        return ["waiting"]
    missing = _missing(factory, client_id, subject, goals)
    if not missing:
        return []
    with factory() as db:
        block = site_setup.setting_block(db, client_id, subject, ACTION)
    if block is not None:
        return ["no_" + block]
    if budget is not None:
        budget.check()
    if host_of(api.metrika_counter(token, counter)["site"]) != _host(factory, client_id):
        return ["other_address"]
    out = []
    for kind in missing:
        if budget is not None:
            budget.check()
        out.append(_create(factory, client_id, api, token, counter, kind))
        if out[-1].startswith("failed_") and out[-1] != "failed_rejected":
            break  # отказ не в самой цели: вторая получила бы тот же
    return out
