#!/usr/bin/env python3
"""Секреты только в защищенных окружениях (Issue #617, решение 143, docs/DEPLOY-SECURITY.md).

Проверяет .github/workflows/*.yml без сети:
1. задание, которое ссылается на любой секрет, кроме GITHUB_TOKEN, объявляет окружение из PROTECTED
   (имя строкой, без выражений) и не выключает развертывание (`deployment: false` обходит правило допуска);
2. такое задание выполняется только на main (`if:` содержит github.ref == 'refs/heads/main');
3. секреты не передаются на уровне всего workflow (`env:` верхнего уровня) и не наследуются (`secrets: inherit`);
4. нет запуска `pull_request_target` (код PR с секретами основной ветки);
5. в workflow с запуском `workflow_run` (решение 932 (2)): для этого события GITHUB_REF всегда main, даже у исходного CI
   из форка с веткой main, поэтому условие п. 2 и правило окружения его не различают. Задание с секретами или окружением
   либо само проверяет событие (`workflow_run.event == 'push'`, `head_branch == 'main'`,
   `head_repository.full_name == github.repository`), либо запускается только ручным событием
   (`github.event_name == 'workflow_dispatch'` без `||`), либо зависит (`needs`, цепочкой) от такого задания и не
   снимает зависимость функциями `always()`, `failure()`, `cancelled()`. С такой функцией зависимость засчитывается, только
   если условие без `||` и отрицаний скобок само требует успеха такого задания: `needs.<задание>.result == 'success'`
   (решение 1001: выкат не ждет успеха всей цепочки, например сбоя чтения блога);
6. сторонний код в `uses` закреплен: действие только из ACTION_OWNERS и по полному SHA коммита (40 знаков), а не по метке
   вроде v4, которую владелец действия или взломщик может переставить на другой код. Из своего разрешены только workflow
   (`./.github/workflows/...`): их проверяет этот же скрипт, а составное действие `./...` могло бы вызвать чужое.
7. образ с зеркала Docker Hub (`mirror.gcr.io/...`) и образы `services` и `container` названы с меткой и дайджестом
   (`имя:метка@sha256:...`), у одной метки во всех workflow один дайджест (#749). Обновляет `scripts/update_deps.py images`.
Без аргумента п. 6 проверяется и у шаблонов workflow закрытых репозиториев (TEMPLATES, #617).
Запуск: python3 -I scripts/check_workflow_secrets.py [каталог workflow]. Код 0: нарушений нет, 1: есть.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

PROTECTED = {"production", "sysupdate", "beget", "generation"}
MAIN_ONLY = re.compile(r"(?<![!\w.])github\.ref\s*==\s*'refs/heads/main'")
EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
# выражения GitHub к регистру нечувствительны; любое упоминание контекста secrets (toJSON(secrets), secrets[...]) считается
SECRET_REF = re.compile(r"(?<![\w.])secrets\b(?:\s*\.\s*([A-Za-z_][A-Za-z0-9_]*))?", re.IGNORECASE)
ALLOWED_SECRETS = {"GITHUB_TOKEN"}
# решение 932 (2): условие события workflow_run, без которого задание с секретами не запускается
WR_CONDS = (
    re.compile(r"github\.event\.workflow_run\.event\s*==\s*'push'"),
    re.compile(r"github\.event\.workflow_run\.head_branch\s*==\s*'main'"),
    re.compile(r"github\.event\.workflow_run\.head_repository\.full_name\s*==\s*github\.repository"),
)
DISPATCH_ONLY = re.compile(r"(?<![!\w.])github\.event_name\s*==\s*'workflow_dispatch'")
STATUS_FN = re.compile(r"\b(always|failure|cancelled)\s*\(", re.IGNORECASE)
NEED_OK = re.compile(r"(?<![!\w.])needs\s*\.\s*([A-Za-z_][\w-]*)\s*\.\s*result\s*==\s*'success'", re.IGNORECASE)

# п. 6: кто может поставлять действия. Новый владелец это новый внешний код рядом с секретами: только PR полного уровня
ACTION_OWNERS = {"actions"}
LOCAL_WORKFLOW = re.compile(r"\./\.github/workflows/[\w-]+\.ya?ml")
PINNED = re.compile(r"([A-Za-z0-9-]+)/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}")
# шаблоны, копии которых работают в ech-content и echo-ai-blog: там те же секреты и то же право записи
TEMPLATES = ("scripts/content-repo/*.yml", "scripts/site-live/*.yml")
IMAGE = re.compile(r"mirror\.gcr\.io/[^\s\"';|&()<>]*")
PINNED_IMAGE = re.compile(r"(?P<name>[\w./-]+:[\w.-]+)@(?P<digest>sha256:[0-9a-f]{64})")


def _images(doc: dict) -> set[str]:
    found = {m for s in _strings(doc) for m in IMAGE.findall(s)}
    for job in (doc.get("jobs") or {}).values():
        if not isinstance(job, dict):
            continue
        services = job.get("services")
        for box in [job.get("container"), *(services.values() if isinstance(services, dict) else [])]:
            image = box.get("image") if isinstance(box, dict) else box
            if isinstance(image, str):
                found.add(image)
    return found


def check_images(files: list[Path]) -> list[str]:
    errors, digests = [], {}
    for path in files:
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue  # об этом уже сказал check_workflow
        if not isinstance(doc, dict) or not isinstance(doc.get("jobs") or {}, dict):
            continue
        for image in sorted(_images(doc)):
            m = PINNED_IMAGE.fullmatch(image)
            if not m:
                errors.append(f"{path.name}: образ {image!r}: нужны метка и дайджест, имя:метка@sha256:<64 знака>")
            elif digests.setdefault(m["name"], m["digest"]) != m["digest"]:
                errors.append(f"{path.name}: у образа {m['name']} разные дайджесты в workflow")
    return errors


def check_template(path: Path) -> list[str]:
    """П. 6 для шаблона: все `uses` на любой глубине."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return [f"{path.name}: не разбирается как YAML"]
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict):
        return [f"{path.name}: не похож на workflow"]
    refs = [x["uses"] for job in jobs.values() if isinstance(job, dict)
            for x in [job, *(job.get("steps") or [])] if isinstance(x, dict) and "uses" in x]
    return [f"шаблон {path.name}: uses {ref!r}: {why}" for ref in refs if (why := _uses_error(ref))]


def _uses_error(ref) -> str | None:
    """Почему ссылка `uses` не закреплена; None, если закреплена или это workflow этого же коммита."""
    if isinstance(ref, str) and LOCAL_WORKFLOW.fullmatch(ref):
        return None
    m = PINNED.fullmatch(ref) if isinstance(ref, str) else None
    if not m:
        return "нужен полный SHA коммита (40 знаков), метка в комментарии рядом"
    if m.group(1).lower() not in ACTION_OWNERS:
        return f"владелец не из {sorted(ACTION_OWNERS)}"
    return None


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


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def _secret_names(obj) -> set[str]:
    # секреты доступны только внутри выражений ${{ ... }}; текст скрипта вроде check_workflow_secrets.py не в счет
    names = set()
    for s in _strings(obj):
        for expr in EXPR.findall(s):
            for m in SECRET_REF.finditer(expr):
                names.add(m.group(1).upper() if m.group(1) else "[выражение]")
    return names - ALLOWED_SECRETS


def _main_only(cond) -> bool:
    """Условие задания гарантирует main: проверка ref есть, не под отрицанием и не в альтернативе через ||."""
    if not isinstance(cond, str):
        return False
    c = cond.strip()
    if c.startswith("${{") and c.endswith("}}"):
        c = c[3:-2]
    return bool(MAIN_ONLY.search(c)) and "||" not in c and not re.search(r"!\s*\(", c)


def _required_success(cond: str) -> list[str]:
    """Задания, успех которых условие требует само: отдельное звено цепочки && ровно `needs.X.result == 'success'`.
    Сравнение результата с чем-то еще (`(needs.X.result == 'success') == false`) или скобки вокруг не засчитываются."""
    c = cond.strip()
    if c.startswith("${{") and c.endswith("}}"):
        c = c[3:-2]
    out = []
    for part in c.split("&&"):
        m = NEED_OK.fullmatch(part.strip())
        if m:
            out.append(m.group(1))
    return out


def _wr_guarded(job_id, jobs, seen=None) -> bool:
    """Задание не запустится от чужого workflow_run: свое условие события, только ручной запуск или зависимость от такого."""
    seen = set() if seen is None else seen
    if job_id in seen or job_id not in jobs or not isinstance(jobs[job_id], dict):
        return False
    seen.add(job_id)
    job = jobs[job_id]
    cond = job.get("if") if isinstance(job.get("if"), str) else ""
    if all(rx.search(cond) for rx in WR_CONDS):
        return True
    if DISPATCH_ONLY.search(cond) and "||" not in cond and not re.search(r"!\s*\(", cond):
        return True
    needs = job.get("needs")
    needs = [needs] if isinstance(needs, str) else (needs if isinstance(needs, list) else [])
    if STATUS_FN.search(cond):
        # always()/failure()/cancelled() запускают задание и без успеха зависимостей: засчитывается только зависимость,
        # успех которой условие требует явно (одной цепочкой &&, без отрицания скобок)
        if "||" in cond or re.search(r"!\s*\(", cond):
            return False
        needs = [n for n in _required_success(cond) if n in needs]
    return any(_wr_guarded(n, jobs, seen) for n in needs)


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
        steps = job.get("steps") if isinstance(job.get("steps"), list) else []
        for ref in [x["uses"] for x in [job, *steps] if isinstance(x, dict) and "uses" in x]:
            why = _uses_error(ref)
            if why:
                errors.append(f"{where}: uses {ref!r}: {why}")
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
        if not _main_only(job.get("if")):
            errors.append(f"{where}: окружение {env_name} без условия if: github.ref == 'refs/heads/main'")
        if "workflow_run" in _triggers(doc) and not _wr_guarded(job_id, jobs):
            errors.append(f"{where}: workflow_run: задание с окружением {env_name} не проверяет событие (push в main "
                          f"этого репозитория) и не зависит от задания, которое проверяет (решение 932 (2))")
    return errors


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(".github/workflows")
    files = sorted(list(root.glob("*.yml")) + list(root.glob("*.yaml")))
    if not files:
        print(f"нет workflow в {root}", file=sys.stderr)
        return 1
    errors = [e for f in files for e in check_workflow(f)] + check_images(files)
    if len(argv) <= 1:
        for pattern in TEMPLATES:
            found = sorted(Path().glob(pattern))
            if not found:
                errors.append(f"нет шаблонов {pattern}: перенесли их, поправьте TEMPLATES")
            errors += [e for f in found for e in check_template(f)]
    for e in errors:
        print(e)
    if not errors:
        print(f"проверено workflow: {len(files)}, секреты только в окружениях {sorted(PROTECTED)} и только на main")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
