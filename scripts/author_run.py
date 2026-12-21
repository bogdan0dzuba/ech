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
    if not budget:
        raise BudgetError("нет согласованного бюджета")
    budget.check_payload(payload)
    if admitted(slug, work) is not True:
        raise BudgetError("нет допуска")
    budget.check_plan([topic], REQUESTS_PER_ARTICLE)
    budget.verify_catalog(router.models(), price_unit)
    claim = claims.acquire(slug, work)
    try:
        if admitted(slug, work) is not True:
            raise BudgetError("допуск снят перед запросом")
    except Exception:
        # Запроса не было: захват снимается, после возврата допуска задание можно взять снова (#1111).
        claims.transition(claim, "released")
        raise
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
