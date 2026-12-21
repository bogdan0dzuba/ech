"""Внутренний допуск автора к текущему согласованному плану (Issue #1111).

Проверять непосредственно перед захватом и перед приемом результата. Сам по себе
снимок файлов в Git не подтверждает действующий допуск. Функция не выдает бриф
и не создает разрешений на публикацию. Вызывающий обязан считать ошибку базы
отказом и не сохранять результат проверки как долговременное разрешение.
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import service_hold, strategy_service
from echo_api.models import Client


def check(db: Session, slug: str, plan_sha: str) -> str:
    """Код допуска: ok, invalid, no_client, service_hold, no_plan или stale_plan.

    Только точное имя клиента и полный хеш плана. Ошибки базы передаются вызывающему.
    """
    if (not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug)
            or not isinstance(plan_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_sha)):
        return "invalid"
    client_id = db.scalar(select(Client.id).where(Client.slug == slug))
    if client_id is None:
        return "no_client"
    if service_hold.service_hold(db, client_id) is not None:
        return "service_hold"
    plan = strategy_service.approved_plan(db, client_id)
    if plan["status"] != "ok":
        return "no_plan"
    if plan["plan_sha"] != plan_sha:
        return "stale_plan"
    return "ok"
