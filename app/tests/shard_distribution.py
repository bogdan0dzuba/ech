"""Детерминированная раскладка файлов серверных тестов."""
import json
import math
import re
from pathlib import Path
from statistics import median

# Полная проверка миграций вместо обычного применения, замер #931.
MIGRATION_SECONDS = 9.0
WORKERS_PER_PART = 4
WEIGHTS = Path(__file__).with_name("shard_weights.json")


def load_weights(path=WEIGHTS):
    data = json.loads(path.read_text(encoding="utf-8"))
    seconds = data["seconds"]
    if not isinstance(seconds, dict) or any(
        not isinstance(f, str) or type(s) not in (int, float)
        or not math.isfinite(s) or s < 0 for f, s in seconds.items()
    ):
        raise ValueError("Некорректные веса файлов")
    bounds = data.get("lower_bounds_seconds", {})
    if not isinstance(bounds, dict) or any(
        not isinstance(f, str) or type(s) not in (int, float)
        or not math.isfinite(s) or s < 0 for f, s in bounds.items()
    ):
        raise ValueError("Некорректные нижние границы времени")
    return seconds, bounds


def test_counts(root, folder):
    """Файл -> число функций тестов в тексте. Нужно только файлам без веса: точное число дал бы сбор, а он долгий."""
    start = re.compile(r"^\s*(?:async )?def test_", re.M)
    return {p.relative_to(root).as_posix(): max(1, len(start.findall(p.read_text(encoding="utf-8"))))
            for p in sorted((Path(root) / folder).rglob("test_*.py"))}


test_counts.__test__ = False  # имя похоже на тест, а pytest собирает и импортированное


def shard_files(counts, n, seconds=None):
    """Сначала самые долгие файлы, затем часть с наименьшей нагрузкой."""
    if type(n) is not int or n < 1:
        raise ValueError("Число частей должно быть положительным")
    bounds = {}
    if seconds is None:
        seconds, bounds = load_weights()
    # Начальные журналы содержат только 15 самых долгих фаз. До полного
    # замера используем их как нижнюю границу и оценку 0,08 с на тест (#931).
    estimates = dict(seconds)
    for f, count in counts.items():
        if f in bounds and f not in estimates:
            estimates[f] = max(bounds[f], count * 0.08)
    rates = [estimates[f] / count for f, count in counts.items()
             if f in estimates and estimates[f] > 0 and count > 0]
    rate = median(rates) if rates else 0.08
    weights = {f: estimates.get(f, count * rate) for f, count in counts.items()}
    # Веса файлов измерены в секундах процессов, миграции идут до pytest.
    load = [MIGRATION_SECONDS * WORKERS_PER_PART if j == 0 and n > 1 else 0.0 for j in range(n)]
    owner = {}
    for f in sorted(counts, key=lambda f: (-weights[f], f)):
        i = min(range(n), key=lambda j: (load[j], j))
        owner[f] = i + 1
        load[i] += weights[f]
    return owner
