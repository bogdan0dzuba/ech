#!/usr/bin/env python3
"""Секреты только в защищенных окружениях (Issue #617, решение 137, docs/DEPLOY-SECURITY.md).

Проверяет .github/workflows/*.yml без сети:
1. задание, которое ссылается на любой секрет, кроме GITHUB_TOKEN, объявляет окружение из PROTECTED
   (имя строкой, без выражений) и не выключает развертывание (`deployment: false` обходит правило допуска);
2. такое задание выполняется только на main (`if:` содержит github.ref == 'refs/heads/main');
3. секреты не передаются на уровне всего workflow (`env:` верхнего уровня) и не наследуются (`secrets: inherit`);
4. нет запуска `pull_request_target` (код PR с секретами основной ветки).
Запуск: python3 -I scripts/check_workflow_secrets.py [каталог workflow]. Код 0: нарушений нет, 1: есть.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

PROTECTED = {"production", "sysupdate", "beget", "generation"}
MAIN_ONLY = re.compile(r"github\.ref\s*==\s*'refs/heads/main'")
EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
SECRET_REF = re.compile(r"\bsecrets\s*(?:\.\s*([A-Za-z_][A-Za-z0-9_]*)|\[)")
ALLOWED_SECRETS = {"GITHUB_TOKEN"}


def _triggers(doc: dict) -> set[str]:
    # PyYAML читает ключ `on` как True
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return {str(x) for x in on}
    if isinstance(on, dict):
        return {str(k) for k in on}
    return set()


def _secret_names(obj) -> set[str]:
    # секреты доступны только внутри выражений ${{ ... }}; текст скрипта вроде check_workflow_secrets.py не в счет
    text = yaml.safe_dump(obj, allow_unicode=True, sort_keys=True, width=10**9)
    names = set()
    for expr in EXPR.findall(text):
        for m in SECRET_REF.finditer(expr):
            names.add(m.group(1) or "[выражение]")
    return names - ALLOWED_SECRETS


def check_workflow(path: Path) -> list[str]:
    errors: list[str] = []
    name = path.name
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        return [f"{name}: не разбирается как YAML: {str(e).splitlines()[0] if str(e) else e}"]
    if not isinstance(doc, dict):
        return [f"{name}: не похож на workflow"]
    if "pull_request_target" in _triggers(doc):
        errors.append(f"{name}: запуск pull_request_target запрещен")
    top_env = doc.get("env")
    if top_env and _secret_names(top_env):
        errors.append(f"{name}: секреты в env верхнего уровня получают все задания; перенесите в шаг задания с окружением")
    jobs = doc.get("jobs") or {}
    if not isinstance(jobs, dict):
        return errors + [f"{name}: jobs не словарь"]
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            continue
        where = f"{name}: задание {job_id}"
        if job.get("secrets") == "inherit":
            errors.append(f"{where}: secrets: inherit запрещен")
        used = _secret_names({k: v for k, v in job.items() if k != "if"})
        env = job.get("environment")
        env_name = env.get("name") if isinstance(env, dict) else env
        if isinstance(env, dict) and env.get("deployment") is False:
            errors.append(f"{where}: deployment: false у окружения запрещен (правило допуска не сработает)")
        if not used and env_name is None:
            continue
        if used and env_name is None:
            errors.append(f"{where}: секреты {', '.join(sorted(used))} без окружения; нужно environment из {sorted(PROTECTED)}")
            continue
        if not isinstance(env_name, str) or "${{" in env_name or env_name not in PROTECTED:
            if used:
                errors.append(f"{where}: окружение {env_name!r} не из {sorted(PROTECTED)}")
            continue
        cond = job.get("if")
        if not isinstance(cond, str) or not MAIN_ONLY.search(cond):
            errors.append(f"{where}: окружение {env_name} без условия if: github.ref == 'refs/heads/main'")
    return errors


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(".github/workflows")
    files = sorted(list(root.glob("*.yml")) + list(root.glob("*.yaml")))
    if not files:
        print(f"нет workflow в {root}", file=sys.stderr)
        return 1
    errors = [e for f in files for e in check_workflow(f)]
    for e in errors:
        print(e)
    if not errors:
        print(f"проверено workflow: {len(files)}, секреты только в окружениях {sorted(PROTECTED)} и только на main")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
