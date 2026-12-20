#!/usr/bin/env python3
"""Локальная сводка снимков PR. Справка и формат входа находятся в pr_review_summary.md."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import review_gate as gate

SHA = re.compile(r"[0-9a-fA-F]{40}\Z")
# GitHub засчитывает обязательную проверку при этих итогах (success, neutral, skipped); остальное пробел
PASSING = frozenset(("success", "neutral", "skipped"))
RUNNING = frozenset(("queued", "in_progress", "pending", "waiting", "requested"))


def valid_sha(value):
    return isinstance(value, str) and bool(SHA.fullmatch(value))


class SnapshotApi:
    """Только точные ответы из снимка для запросов сравнений действующих ворот."""
    def __init__(self, repo, reads):
        self.repo = repo
        self.reads = reads

    def _read(self, path, params=None, key=None):
        matches = [r for r in self.reads if isinstance(r, dict) and r.get("path") == path
                   and r.get("params") == params and r.get("key") == key and "value" in r]
        if len(matches) != 1:
            raise gate.ApiError("нет единственного локального ответа: " + path)
        return matches[0]["value"]

    def get(self, path, params=None):
        return self._read(path, params)

    def pages(self, path, params=None, key=None):
        value = self._read(path, params, key)
        if not isinstance(value, list):
            raise gate.ApiError("локальный ответ не список: " + path)
        return value


def summarize(item):
    """Возвращает только диагностические сведения по одному снимку."""
    missing = []
    pr = item.get("pr")
    if not isinstance(pr, dict):
        error = item.get("error")
        return ["нет данных PR" + (": " + error if isinstance(error, str) and error else "")]
    head_data = pr.get("head")
    head = head_data.get("sha") if isinstance(head_data, dict) else None
    if not valid_sha(head):
        return ["нет полного SHA head"]
    head = head.lower()
    current = item.get("current_head_sha")
    if not valid_sha(current):
        missing.append("неизвестен текущий head")
    elif current.lower() != head:
        missing.append("снимок устарел: текущий head " + current.lower())
    base = pr.get("base")
    if not isinstance(base, dict) or base.get("ref") != "main":
        missing.append("база не main или неизвестна: проверить вручную")
    if pr.get("state") != "open":
        missing.append("PR не подтвержден как открытый")
    if pr.get("draft") is not False:
        missing.append("черновик или неизвестен признак черновика")
    if pr.get("mergeable") is False:
        missing.append("конфликт с базой: GitHub не сольет, нужно слияние main")
    elif pr.get("mergeable") is not True:
        missing.append("неизвестно, нет ли конфликта с базой (GitHub еще считает): сверить вручную")
    base_sha = item.get("current_base_sha")
    merge_base = item.get("merge_base_sha")
    if not valid_sha(base_sha) or not valid_sha(merge_base):
        missing.append("нет данных о свежести ветки")
    elif base_sha.lower() != merge_base.lower():
        missing.append("ветка отстает от базы или разошлась")

    files, commits, comments = (item.get(k) for k in ("files", "commits", "comments"))
    if not all(isinstance(v, list) and all(isinstance(x, dict) for x in v)
               for v in (files, commits, comments)):
        missing.append("неполные данные файлов, коммитов или комментариев")
    elif not commits or not all(valid_sha(c.get("sha")) for c in commits):
        missing.append("неполные SHA коммитов")
    elif not any(c["sha"].lower() == head for c in commits):
        missing.append("нет коммита head в списке коммитов")
    else:
        try:
            for field, values in (("commits", commits), ("comments", comments)):
                if not isinstance(pr.get(field), int) or pr[field] != len(values):
                    missing.append("список %s не подтвержден как полный" % field)
            api = SnapshotApi(item.get("repo", ""), item.get("api_reads", []))
            result = gate.Gate(api, pr, files, commits, comments).evaluate()
            if "changed_files" not in pr:
                missing.append("неизвестно ожидаемое число файлов")
            elif len(files) != pr["changed_files"]:
                missing.append("список файлов неполон")
            if result.state != "success":
                missing.append("ворота: " + result.title)
            for line in result.lines:
                if (line.startswith("роль «") and "APPROVED" not in line and result.state != "success"):
                    missing.append(line)
                if ("не засчитан" in line or "не засчитаны" in line or "не принят" in line):
                    missing.append("вручную: " + line)
        except (gate.ApiError, KeyError, TypeError, ValueError, AttributeError) as exc:
            missing.append("расчет ворот неизвестен: " + str(exc))

    required = item.get("required_checks")
    checks = item.get("checks")
    if not isinstance(required, list) or not required or not all(isinstance(n, str) and n for n in required):
        missing.append("нет списка обязательных проверок")
    elif not isinstance(checks, list) or not all(isinstance(c, dict) for c in checks):
        missing.append("нет данных проверок")
    else:
        for name in dict.fromkeys(required):
            found = [c for c in checks if c.get("name") == name and valid_sha(c.get("sha"))
                     and c["sha"].lower() == head]
            states = [c.get("state") if isinstance(c.get("state"), str) else "неизвестно" for c in found]
            if not found:
                missing.append("проверка %s: нет на head" % name)
            elif any(s not in PASSING for s in states):
                bad = ", ".join(sorted(set(s for s in states if s not in PASSING)))
                missing.append("проверка %s: %s%s" % (name, bad, "" if len(found) == 1 else
                                                     " (%d с этим именем, сверить вручную)" % len(found)))
        # необязательные проверки слияние не держат, но красная, например «Проверка документов», требует внимания
        other = {}
        for c in checks:
            name = c.get("name")
            if (isinstance(name, str) and name not in required and valid_sha(c.get("sha"))
                    and c["sha"].lower() == head):
                state = c.get("state") if isinstance(c.get("state"), str) else "неизвестно"
                if state not in PASSING:
                    other.setdefault(name, set()).add(state)
        running = sorted(n for n, bad in other.items() if bad <= RUNNING)
        for name, bad in sorted(other.items()):
            if name not in running:
                missing.append("необязательная проверка %s: %s" % (name, ", ".join(sorted(bad))))
        if running:
            missing.append("необязательные проверки еще идут: %d" % len(running))
    errors = item.get("errors")
    if errors is not None:
        if not isinstance(errors, list):
            missing.append("снимок: неизвестный формат ошибок")
        else:
            missing.extend("снимок: %s" % e for e in errors)
    return missing


def render(data):
    if not isinstance(data, dict) or not isinstance(data.get("pull_requests"), list):
        raise ValueError("ожидается объект с массивом pull_requests")
    repo = data.get("repo")
    if not isinstance(repo, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError("нужен repo в формате владелец/репозиторий")
    groups = {}
    for item in data["pull_requests"]:
        if not isinstance(item, dict) or not isinstance(item.get("number"), int) or isinstance(item["number"], bool) or item["number"] < 1:
            raise ValueError("нужен положительный номер каждого PR")
        groups.setdefault(item["number"], []).append(item)
    lines = ["Сводка %s. Только диагностика; разрешение на слияние не выдается." % repo]
    if not groups:
        lines.append("Снимков нет.")
    for number, items in sorted(groups.items()):
        if len(items) != 1:
            lines.append("#%s: дубли снимков, выбрать актуальный вручную" % number)
            continue
        item = dict(items[0], repo=repo)
        pr = item.get("pr") or {}
        head_data = pr.get("head") if isinstance(pr, dict) else None
        head = head_data.get("sha") if isinstance(head_data, dict) else None
        lines.append("#%s head %s" % (number, head if valid_sha(head) else "неизвестен"))
        issues = [" ".join(str(issue).split()) for issue in summarize(item)]  # перевод строки не рисует ложный блок
        lines.extend("  - " + issue for issue in issues)
        if not issues:
            lines.append("  - По снимку пробелов не найдено; сверить живое состояние и ручные условия.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="локальный JSON со снимками PR")
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.snapshot.read_text(encoding="utf-8"))
        print(render(data))
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError) as exc:
        print("Ошибка снимка: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
