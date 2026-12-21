"""Одно задание без автоматического перехода на другой способ оплаты."""
from author_claim import work_digest
from router_budget import BudgetError, REQUESTS_PER_ARTICLE


def execute_one(*, claims, slug, identity, router, payload, price_unit, admitted, persist):
    """admitted сверяет задание с сервером, persist сохраняет и перечитывает результат.

    Бюджет выделяется из общего лимита до вызова. Внешний запуск не подключен.
    """
    work = work_digest(**identity)
    topic = identity["topic_ids"][0]
    budget = router.budget
    if not budget or payload.get("model") != budget.model or admitted(slug, work) is not True:
        raise BudgetError("нет допуска или согласованной модели")
    budget.check_plan([topic], REQUESTS_PER_ARTICLE)
    budget.verify_catalog(router.models(), price_unit)
    claim = claims.acquire(slug, work)
    if admitted(slug, work) is not True:
        raise BudgetError("допуск снят перед запросом")
    started = claims.transition(claim, "started")
    try:
        response = router.chat(payload, topic)
        if admitted(slug, work) is not True:
            raise BudgetError("допуск снят перед сохранением")
        result_sha = persist(slug, work, response, router.attempts)
    except Exception:
        claims.transition(started, "uncertain")
        raise
    return claims.transition(started, "complete", result_sha)
