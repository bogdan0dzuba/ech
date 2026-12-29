#!/usr/bin/env python3
"""Снимок открытых PR для pr_review_summary.py. Только чтение GitHub через `gh api -X GET`. Справка: pr_review_summary.md."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path

import review_gate as gate

DEFAULT_REPO = "bogdan0dzuba/ech"


class ReadOnlyApi:
    """Чтение GitHub только методом GET. Записывающих методов нет: снимок не меняет PR, статусы и проверки."""

    def __init__(self, repo, runner=None):
        self.repo = repo
        self.runner = runner or self._gh

    @staticmethod
    def _gh(args):
        done = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise gate.ApiError("gh api: код %d: %s" % (done.returncode, (done.stderr or "").strip()[:200]))
        return done.stdout

    def get(self, path, params=None):
        args = ["gh", "api", "-X", "GET", "-H", "Accept: application/vnd.github+json", path.lstrip("/")]
        for name, value in (params or {}).items():
            args += ["-f", "%s=%s" % (name, value)]
        raw = self.runner(args)
        try:
            return json.loads(raw) if raw.strip() else None
        except ValueError:
            raise gate.ApiError("ответ не JSON: " + path) from None

    def pages(self, path, params=None, key=None):
        out = []
        for page in range(1, gate.MAX_PAGES + 1):
            data = self.get(path, {**(params or {}), "per_page": 100, "page": page})
            chunk = data[key] if key else data
            if not isinstance(chunk, list):
                raise gate.ApiError("ответ не список: " + path)
            out.extend(chunk)
            if len(chunk) < 100:
                return out
        raise gate.ApiError("%s: больше %d страниц" % (path, gate.MAX_PAGES))


class RecordingApi:
    """Передает запросы ворот в ReadOnlyApi и запоминает ответы в формате api_reads снимка."""

    def __init__(self, api):
        self.api, self.repo, self.reads = api, api.repo, []

    def get(self, path, params=None):
        value = self.api.get(path, params)
        self.reads.append({"path": path, "params": params, "key": None, "value": value})
        return value

    def pages(self, path, params=None, key=None):
        value = self.api.pages(path, params, key)
        self.reads.append({"path": path, "params": params, "key": key, "value": value})
        return value


def required_checks(api, base):
    """Имена обязательных проверок из действующих правил ветки базы; None, если правила не прочитаны."""
    try:
        rules = api.get("/repos/%s/rules/branches/%s" % (api.repo, urllib.parse.quote(base, safe="")))
    except gate.ApiError:
        return None
    names = [c.get("context") for r in rules or [] if isinstance(r, dict) and r.get("type") == "required_status_checks"
             for c in (r.get("parameters") or {}).get("required_status_checks", []) if isinstance(c, dict)]
    return [n for n in dict.fromkeys(names) if isinstance(n, str) and n] or None


def head_checks(api, sha):
    """Задания CI (последняя попытка каждого) и статусы коммита (последний по каждому имени) на SHA."""
    runs = api.pages("/repos/%s/commits/%s/check-runs" % (api.repo, sha), {"filter": "latest"}, key="check_runs")
    out = [{"name": r.get("name"), "id": r.get("id"), "sha": (r.get("head_sha") or "").lower(),
            "state": r.get("conclusion") if r.get("status") == "completed" else r.get("status"),
            "source": "check_run", "app": (r.get("app") or {}).get("slug")} for r in runs]
    combined = api.get("/repos/%s/commits/%s/status" % (api.repo, sha), {"per_page": 100})
    out += [{"name": s.get("context"), "sha": sha, "state": s.get("state"), "source": "status"}
            for s in (combined or {}).get("statuses", [])]
    return out


def snapshot_pr(api, number):
    """Снимок одного PR. Сбой чтения оставляет поле пустым: сводка назовет его неполными данными."""
    item = {"number": number}
    try:
        pr = api.get("/repos/%s/pulls/%d" % (api.repo, number))
    except gate.ApiError as exc:
        item["error"] = str(exc)
        return item
    item["pr"] = pr
    head = (pr.get("head") or {}).get("sha", "")
    base = (pr.get("base") or {}).get("ref", "")
    for field, path in (("files", "/pulls/%d/files"), ("commits", "/pulls/%d/commits"), ("comments", "/issues/%d/comments")):
        try:
            item[field] = api.pages(("/repos/%s" + path) % (api.repo, number))
        except gate.ApiError as exc:
            item.setdefault("errors", []).append(str(exc))
    if all(k in item for k in ("files", "commits", "comments")) and pr.get("head"):
        recorder = RecordingApi(api)
        try:  # ответы сравнений для переносов вердиктов и миграций; итог расчета не сохраняется, его делает сводка
            gate.Gate(recorder, pr, item["files"], item["commits"], item["comments"]).evaluate()
        except (gate.ApiError, KeyError, TypeError, ValueError, AttributeError) as exc:
            item.setdefault("errors", []).append("предрасчет ворот: %s" % exc)
        item["api_reads"] = recorder.reads
    try:
        if base:
            base_sha = api.get("/repos/%s/branches/%s" % (api.repo, urllib.parse.quote(base, safe="")))["commit"]["sha"]
            item["current_base_sha"] = base_sha
            cmp = api.get("/repos/%s/compare/%s...%s" % (api.repo, base_sha, head), {"per_page": 1})
            item["merge_base_sha"] = cmp["merge_base_commit"]["sha"]
    except (gate.ApiError, KeyError, TypeError) as exc:
        item.setdefault("errors", []).append("свежесть ветки: %s" % exc)
    checks = required_checks(api, base) if base else None
    if checks:
        item["required_checks"] = checks
    try:
        if head:
            item["checks"] = head_checks(api, head)
    except (gate.ApiError, KeyError, TypeError) as exc:
        item.setdefault("errors", []).append("проверки: %s" % exc)
    try:  # последним: head, прочитанный после всех данных, показывает, не сменился ли PR во время снимка
        again = api.get("/repos/%s/pulls/%d" % (api.repo, number))
        item["current_head_sha"] = again["head"]["sha"]
        # первое чтение PR часто дает mergeable null (GitHub считает конфликт в фоне); берем повторное на том же head
        if pr.get("mergeable") is None and again["head"]["sha"] == head:
            for field in ("mergeable", "mergeable_state"):
                if field in again:
                    pr[field] = again[field]
    except (gate.ApiError, KeyError, TypeError) as exc:
        item.setdefault("errors", []).append("текущий head: %s" % exc)
    return item


def open_numbers(api, base="main"):
    return [p["number"] for p in api.pages("/repos/%s/pulls" % api.repo, {"state": "open", "base": base})
            if isinstance(p, dict) and isinstance(p.get("number"), int)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("numbers", nargs="*", type=int, help="номера PR; без номеров все открытые PR в main")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO)
    parser.add_argument("-o", "--output", type=Path, help="файл снимка; без него печать в stdout")
    args = parser.parse_args(argv)
    api = ReadOnlyApi(args.repo)
    try:
        numbers = args.numbers or open_numbers(api)
    except gate.ApiError as exc:
        print("Ошибка чтения списка PR: %s" % exc, file=sys.stderr)
        return 2
    data = {"repo": args.repo, "pull_requests": [snapshot_pr(api, n) for n in dict.fromkeys(numbers)]}
    text = json.dumps(data, ensure_ascii=False)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
