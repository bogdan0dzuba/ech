"""Сценарный расчет очереди статей. Никаких внешних вызовов."""

import argparse
import json
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Scenario:
    clients: int
    articles: int
    batch: int
    days: int
    hours_between_runs: int
    topic_runs: int
    manual_runs: int | None
    owner_actions: int | None
    owner_hours_low: float | None
    owner_hours_high: float | None
    runs_per_client: int
    required_runs: int
    scheduled_slots: int
    spare_slots: int
    slots_needed_days: int
    subscription_capacity: int | None
    effective_slots: int | None
    shortfall: int | None


def calculate(clients: int, articles: int = 30, batch: int = 3,
              days: int = 30, hours_between_runs: int = 1,
              topic_runs: int = 2, subscription_runs: int | None = None) -> Scenario:
    """Один запуск дает одно действие, пакет автора и проверка имеют одинаковый размер."""
    if min(clients, articles, batch, days, hours_between_runs) < 1:
        raise ValueError("Число клиентов, статей, размер пакета, дни и интервал должны быть положительными")
    if batch > 3 or hours_between_runs > 24 * days or topic_runs < 0:
        raise ValueError("Пакет до 3, интервал не больше периода, число запусков тем неотрицательно")
    if subscription_runs is not None and subscription_runs < 0:
        raise ValueError("Емкость подписки не может быть отрицательной")
    batches = (articles + batch - 1) // batch
    per_client = 2 * batches + topic_runs
    required = clients * per_client
    slots = (24 * days) // hours_between_runs
    # Историческая оценка аудита для тарифа 30 статей, не замер подписки.
    if articles == 30:
        manual, actions = 22 * clients, 3 * clients
        low, high = 2.5 * clients / 10, 3.5 * clients / 10
    else:
        manual, actions, low, high = None, None, None, None
    return Scenario(clients, articles, batch, days, hours_between_runs, topic_runs,
                    manual, actions, low, high, per_client, required, slots,
                    slots - required, (required * hours_between_runs + 23) // 24,
                    subscription_runs,
                    min(slots, subscription_runs) if subscription_runs is not None else None,
                    max(0, required - min(slots, subscription_runs))
                    if subscription_runs is not None else None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, nargs="+", default=[10, 50, 100])
    parser.add_argument("--articles", type=int, default=30)
    parser.add_argument("--batch", type=int, default=3)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--hours-between-runs", type=int, default=1)
    parser.add_argument("--topic-runs", type=int, default=2)
    parser.add_argument("--subscription-runs", type=int, default=None,
                        help="Условная доступная емкость в запусках за период после разработки")
    args = parser.parse_args()
    try:
        rows = [asdict(calculate(c, args.articles, args.batch, args.days,
                                args.hours_between_runs, args.topic_runs,
                                args.subscription_runs)) for c in args.clients]
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
