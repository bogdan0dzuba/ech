"""Внутренний допуск автора к текущему согласованному плану (Issue #1111).

Проверять непосредственно перед захватом и перед приемом результата. Сам по себе
снимок файлов в Git не подтверждает действующий допуск. Функция не выдает бриф
и не создает разрешений на публикацию. Вызывающий обязан считать ошибку базы
отказом и не сохранять результат проверки как долговременное разрешение.
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import brief, generation_input, service_hold
from echo_api.models import Client


def check(db: Session, slug: str, plan_sha: str, topic_keys: list[str]) -> str:
    """Код допуска: ok, invalid, no_client, service_hold, no_brief, no_plan, stale_plan, no_topic или ymyl_bad.

    Только точное имя клиента и полный хеш плана. Темы задаются ключами стратегии (`key`), а не slug строки plan.tsv.
    Тема без отметки ymyl проходит со значением «нет» (решение 1226), ymyl_bad только при недопустимом значении.
    no_plan объединяет отказы generation_input.prepare: тариф или оплата, план не согласован или устарел, тем нет,
    имя клиента не назначено, клиент из публичного репозитория, срок тарифа. Ошибки базы передаются вызывающему.
    """
    db.flush()
    db.expire_all()  # без этого повторная проверка в той же сессии вернет ранее прочитанный бриф или клиента
    if (not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug)
            or not isinstance(plan_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_sha)
            or not isinstance(topic_keys, list) or not topic_keys
            or any(not isinstance(k, str) or not k for k in topic_keys)
            or len(set(topic_keys)) != len(topic_keys)):
        return "invalid"
    client_id = db.scalar(select(Client.id).where(Client.slug == slug))
    if client_id is None:
        return "no_client"
    if service_hold.service_hold(db, client_id) is not None:
        return "service_hold"
    state = brief.public_state(db, client_id)
    if not state["approved"] or state["missing"] or state["findings"]:
        return "no_brief"
    client = db.get(Client, client_id)
    try:
        prep = generation_input.prepare(db, client)
    except generation_input.GenerationError:
        return "no_plan"
    if prep["plan"]["plan_sha"] != plan_sha or prep["plan"]["brief_sha"] != state["full_sha"]:
        return "stale_plan"
    if not set(topic_keys) <= {row["key"] for row in prep["rows"]}:
        return "no_topic"
    try:
        generation_input.check_ymyl(prep["rows"], generation_input.stored_ymyl(prep))
    except generation_input.GenerationError:
        return "ymyl_bad"
    return "ok"
