"""Расчет стоимости RouterAI по заданным ставкам без сетевых запросов."""

import argparse
import json
from decimal import Decimal, InvalidOperation


def nonnegative(value: str) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Нужно конечное неотрицательное число") from exc
    if not number.is_finite() or number < 0:
        raise ValueError("Нужно конечное неотрицательное число")
    return number


def estimate(articles: int, input_rate: Decimal, output_rate: Decimal,
             author: tuple[int, int], editor: tuple[int, int],
             revision: tuple[int, int], revision_share: Decimal) -> dict[str, Decimal]:
    """Доля доработок означает один цикл доработки с повторной проверкой."""
    if articles < 1 or any(n < 0 for pair in (author, editor, revision) for n in pair):
        raise ValueError("Число статей положительно, число токенов неотрицательно")
    if any(not x.is_finite() or x < 0 for x in (input_rate, output_rate, revision_share)):
        raise ValueError("Ставки и доля должны быть конечными и неотрицательными")
    if revision_share > 1:
        raise ValueError("Доля доработок не больше 1")

    def cost(tokens: tuple[int, int]) -> Decimal:
        return (tokens[0] * input_rate + tokens[1] * output_rate) / 1_000_000

    author_cost = articles * cost(author)
    editor_cost = articles * cost(editor)
    revision_cost = articles * revision_share * cost(revision)
    recheck_cost = articles * revision_share * cost(editor)
    return {"author": author_cost, "editor": editor_cost, "revision": revision_cost,
            "recheck": recheck_cost, "total": author_cost + editor_cost + revision_cost + recheck_cost}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--articles", type=int, required=True)
    parser.add_argument("--input-rate", required=True, help="Ставка за миллион входных токенов")
    parser.add_argument("--output-rate", required=True, help="Ставка за миллион выходных токенов")
    for stage in ("author", "editor", "revision"):
        parser.add_argument("--" + stage, type=int, nargs=2, required=True,
                            metavar=("INPUT", "OUTPUT"), help="Токены на один вызов")
    parser.add_argument("--revision-share", required=True, help="Доля статей с одной доработкой, от 0 до 1")
    args = parser.parse_args()
    try:
        result = estimate(args.articles, nonnegative(args.input_rate), nonnegative(args.output_rate),
                          tuple(args.author), tuple(args.editor), tuple(args.revision),
                          nonnegative(args.revision_share))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps({key: str(value) for key, value in result.items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
