#!/usr/bin/env python3
"""Живая сводка дорожной карты Echo AI (docs/ROADMAP.md, docs/roadmap/items.json).

Два шага. Сбор (`collect`): PR и запуски Actions из GitHub REST, версия релиза только из /health
(или --deployed-sha), предки коммитов по git (или compare API). PR привязывается к пункту только явно:
номером в items.json или строкой «Карта: B4.7, B6.5» в описании PR этого репозитория в main. Отрисовка (`render`): чистая функция от структуры карты
и снимка, без сети. Статусы по коду вычисляются, а не вводятся руками: в items.json только состав,
размер, рубеж, зависимости и ручные отметки «проверено в эксплуатации» и решений владельца.

Запуск:
  python3 scripts/roadmap_status.py --out /tmp/roadmap.md              # собрать и отрисовать
  python3 scripts/roadmap_status.py --save-snapshot s.json            # сохранить снимок
  python3 scripts/roadmap_status.py --snapshot s.json --write-doc docs/ROADMAP.md
Токен: GITHUB_TOKEN или GH_TOKEN (только чтение; запись тела Issue делает workflow).
Только стандартная библиотека.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

REPO = "bogdan0dzuba/ech"
HEALTH_URL = "https://api.echo-ai.tech/health"
START = "<!-- roadmap:auto:start -->"
END = "<!-- roadmap:auto:end -->"

LEVELS = ["planned", "in_progress", "code_ready", "accepted", "deployed", "verified"]
LEVEL_PCT = {"planned": 0, "in_progress": 25, "code_ready": 50, "accepted": 70, "deployed": 85, "verified": 100}
LEVEL_RU = {
    "planned": "запланировано",
    "in_progress": "в разработке",
    "code_ready": "код готов",
    "accepted": "принято",
    "deployed": "выложено и включено",
    "verified": "проверено в эксплуатации",
}
GATES = ["first", "commercial", "full"]
GATE_RU = {"first": "первый платный клиент", "commercial": "коммерческий запуск", "full": "полная концепция"}
GATE_SHORT = {"first": "1", "commercial": "2", "full": "3"}
KINDS = {"app", "ops", "ci", "owner"}
# Сценарии выпуска: у пункта без поля scenario общая обязательная часть, иначе только своя ветка.
SCENARIOS = {"manual": "ручной путь (публикация из кабинета)", "auto": "автоматический путь (WordPress и таймер публикатора)"}
WORKFLOWS = [
    ("deploy.yml", "Выкат"),
    ("live-checks.yml", "Живые проверки без входа"),
    ("server-verify.yml", "Независимая проверка сервера"),
    ("backup-watch.yml", "Контроль копий"),
    ("sysupdate.yml", "Системные обновления"),
]
HEX40 = re.compile(r"^[0-9a-f]{40}$")
# Только пробелы внутри строки: `^\s*` с re.M квадратичен на длинном теле из переводов строк (Issue #349).
# Отступ не больше 3 пробелов: строка с отступом 4 и больше это блок кода.
MARK = re.compile(r"^ {0,3}Карта:[ \t]*(B\d{1,2}\.\d{1,2}(?:[ \t]*,[ \t]*B\d{1,2}\.\d{1,2})*)[ \t\r]*$", re.M)
ITEM_ID = re.compile(r"^B\d{1,2}\.\d{1,2}$")
OK_CHECKS = {"success", "skipped", "neutral"}


# ---------------------------------------------------------------- структура карты

def load_items(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def all_items(data: dict) -> list[dict]:
    return [it for b in data["blocks"] for it in b["items"]]


def validate(data: dict) -> list[str]:
    """Ошибки структуры карты: пустой список значит порядок."""
    errors: list[str] = []
    ids: set[str] = set()
    items = all_items(data)
    si = data.get("status_issue")
    if not isinstance(si, int) or isinstance(si, bool) or si <= 0:
        errors.append("status_issue должен быть номером Issue (целое больше 0)")
    for it in items:
        iid = it.get("id", "?")
        if iid in ids:
            errors.append(f"{iid}: повтор id")
        ids.add(iid)
        if it.get("gate") not in GATES:
            errors.append(f"{iid}: gate должен быть одним из {GATES}")
        sc = it.get("scenario")
        if sc is not None and not (isinstance(sc, str) and sc in SCENARIOS):
            errors.append(f"{iid}: scenario должен быть одним из {sorted(SCENARIOS)}")
        if it.get("kind") not in KINDS:
            errors.append(f"{iid}: kind должен быть одним из {sorted(KINDS)}")
        size = it.get("size")
        if not isinstance(size, (int, float)) or not 0 < size <= 10:
            errors.append(f"{iid}: size должен быть числом от 0 до 10")
        for key in ("issues", "prs"):
            v = it.get(key, [])
            if not isinstance(v, list) or not all(isinstance(n, int) and n > 0 for n in v):
                errors.append(f"{iid}: {key} должен быть списком номеров")
        if not ITEM_ID.match(str(iid)):
            errors.append(f"{iid}: id должен быть вида B1.2")
        if it.get("kind") == "owner" and it.get("prs"):
            errors.append(f"{iid}: у пункта владельца не бывает PR")
        for flag in ("connect", "next_stage"):
            if flag in it and it[flag] is not True:
                errors.append(f"{iid}: {flag} может быть только true (или поля нет)")
        if it.get("connect") is True and it.get("next_stage") is True:
            errors.append(f"{iid}: пункт не может быть и в рубеже «можно начать подключать» (connect), и в «следующем этапе» (next_stage)")
        if it.get("next_stage") is True and it.get("gate") == "first":
            errors.append(f"{iid}: next_stage у пункта рубежа 1 недопустим: следующий этап начинается с рубежа 2")
        cap = it.get("cap")
        if cap is not None and (cap.get("level") not in LEVELS or not str(cap.get("reason", "")).strip()):
            errors.append(f"{iid}: cap требует level из {LEVELS} и причину (reason)")
        man = it.get("manual")
        if man is not None:
            if man.get("level") not in LEVELS:
                errors.append(f"{iid}: manual.level должен быть одним из {LEVELS}")
            if not str(man.get("evidence", "")).strip():
                errors.append(f"{iid}: у ручной отметки нужно доказательство (evidence)")
            if man.get("level") == "verified" and it.get("kind") != "owner" and not HEX40.match(str(man.get("sha", ""))):
                errors.append(f"{iid}: у отметки «проверено» нужен sha релиза или коммита main, на котором проверено (40 hex)")
    by_id_all = {it.get("id"): it for it in items}
    for it in items:
        for d in it.get("depends", []):
            if d not in ids:
                errors.append(f"{it['id']}: зависимость {d} не найдена")
                continue
            gd, gi = by_id_all[d].get("gate"), it.get("gate")
            if gd in GATES and gi in GATES and GATES.index(gd) > GATES.index(gi):
                errors.append(f"{it['id']}: зависимость {d} относится к более позднему рубежу ({GATE_RU[gd]}), чем сам пункт ({GATE_RU[gi]}): рубеж пункта считается неполным; перенесите {d} на рубеж не позже или уберите зависимость")
            sd, si_ = by_id_all[d].get("scenario"), it.get("scenario")
            if sd is not None and sd != si_:
                errors.append(f"{it['id']}: зависимость {d} из сценария {sd} недопустима: общий пункт или другая ветка не могут зависеть от ветки сценария")
    # рубеж «можно начать подключать»: замкнут по зависимостям (иначе его критический путь вел бы за его границу)
    for it in items:
        if it.get("connect") is True:
            for d in it.get("depends", []):
                if d in by_id_all and by_id_all[d].get("connect") is not True:
                    errors.append(f"{it['id']}: входит в рубеж «можно начать подключать», а зависимость {d} нет: пометьте {d} как connect или уберите зависимость")
    # циклы зависимостей
    graph = {it["id"]: it.get("depends", []) for it in items}
    state: dict[str, int] = {}

    def visit(n: str, stack: list[str]) -> None:
        if state.get(n) == 2:
            return
        if state.get(n) == 1:
            errors.append("цикл зависимостей: " + " -> ".join(stack + [n]))
            return
        state[n] = 1
        for d in graph.get(n, []):
            if d in graph:
                visit(d, stack + [n])
        state[n] = 2

    for n in graph:
        visit(n, [])
    return errors


REQ_GATE = {"первый клиент": "first", "коммерческий запуск": "commercial", "полная концепция": "full"}
REQ_RULE = "правило"


def check_requirements(data: dict, path: str) -> list[str]:
    """Сверка реестра требований (docs/REQUIREMENTS.md) с картой.

    У каждой строки R последний столбец «Пункты карты»: id пунктов через запятую или «правило»
    (сквозное ограничение без отдельной работы). Рубеж требования должен совпадать с самым поздним
    рубежом его пунктов: требование выполнено к рубежу, когда выполнены все его пункты."""
    errors: list[str] = []
    gate_of = {it["id"]: it["gate"] for it in all_items(data)}
    seen = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not re.match(r"^\|\s*R\d+\s*\|", line):
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            seen += 1
            rid = cells[0]
            if len(cells) < 8:
                errors.append(f"{rid}: нет столбца «Пункты карты»")
                continue
            gate = REQ_GATE.get(cells[4])
            if gate is None:
                errors.append(f"{rid}: неизвестный рубеж «{cells[4]}»")
                continue
            refs = cells[-1]
            if refs == REQ_RULE:
                continue
            ids = [x.strip() for x in refs.split(",") if x.strip()]
            if not ids:
                errors.append(f"{rid}: не указан пункт карты (или «{REQ_RULE}»)")
                continue
            bad = [x for x in ids if x not in gate_of]
            if bad:
                errors.append(f"{rid}: пункты {', '.join(bad)} не найдены в items.json")
                continue
            latest = max((gate_of[x] for x in ids), key=GATES.index)
            if latest != gate:
                errors.append(f"{rid}: рубеж требования «{cells[4]}», а самый поздний рубеж пунктов {', '.join(ids)}: «{GATE_RU[latest]}»")
    if seen == 0:
        errors.append(f"{path}: не найдено ни одной строки требования")
    return errors


# ---------------------------------------------------------------- статусы

def _lvl(name: str) -> int:
    return LEVELS.index(name)


def _both(a: dict) -> bool | None:
    d, u = a.get("deployed"), a.get("sysupdate")
    if d is False or u is False:
        return False
    if d is True and u is True:
        return True
    return None


def derive(item: dict, snap: dict) -> dict:
    """Статус пункта по снимку. Возвращает level, source (код, вручную), warnings, open_prs.

    PR пункта: номера из items.json и PR с явной строкой «Карта: <id>» (snap["marked"]). Упоминание
    номера Issue в описании PR статус не двигает. «Выложено» требует известной версии на сервере;
    cap ограничивает уровень выключенного или не подключенного кода (с причиной)."""
    warnings: list[str] = []
    kind = item["kind"]
    prs_all = snap.get("prs", {})
    numbers = list(item.get("prs", []))
    for n in snap.get("marked", {}).get(item["id"], []):
        if n not in numbers:
            numbers.append(n)
    linked = []
    missing: list[int] = []
    for n in numbers:
        p = prs_all.get(str(n))
        if p is None:
            missing.append(n)
            continue
        if p["state"] == "closed":
            continue  # закрыт без слияния или влит не в main: не учитывается
        linked.append((n, p))
    man = item.get("manual")
    open_prs = [(n, p) for n, p in linked if p["state"] == "open"]
    merged = [(n, p) for n, p in linked if p["state"] == "merged"]

    level = "planned"
    if kind != "owner":
        if open_prs:
            # «код готов» только когда все открытые PR пункта зеленые и не черновики
            ready = all(p.get("checks") == "success" and not p.get("draft") for _, p in open_prs)
            level = "code_ready" if ready else "in_progress"
        elif merged:
            level = "accepted"
            if kind == "ci":
                level = "deployed"
            else:
                anc = snap.get("ancestors", {})
                if kind == "app":
                    flags = [anc.get(p.get("merge_sha") or "", {}).get("deployed") for _, p in merged]
                else:
                    # ops: root-части применяет sysupdate, а код приложения в тех же PR выкатывается релизом;
                    # засчитываем, только когда коммит есть и в применении, и в релизе
                    flags = [_both(anc.get(p.get("merge_sha") or "", {})) for _, p in merged]
                if flags and all(f is True for f in flags):
                    level = "deployed"
                elif any(f is None for f in flags):
                    warnings.append("нет данных, выложен ли код (версия на сервере не определена)")
    if missing and kind != "owner":
        # часть работы пункта неизвестна: не выше «в разработке», пока PR не найден
        warnings.append("нет данных о PR " + ", ".join(f"#{n}" for n in missing) + ": статус не выше «в разработке»")
        if _lvl(level) > _lvl("in_progress"):
            level = "in_progress"
        if man and man.get("level") == "verified":
            man = None
    cap = item.get("cap")
    if cap and _lvl(level) > _lvl(cap["level"]):
        level = cap["level"]
        warnings.append("не выше «" + LEVEL_RU[cap["level"]] + "»: " + cap["reason"])
    source = "код"
    if man:
        want = man["level"]
        if want == "verified":
            if kind == "owner":
                level, source = "verified", "вручную"
            elif _lvl(level) < _lvl("deployed"):
                warnings.append(f"отметка «проверено» ({man['evidence']}) не применена: код пункта не выложен или выключен")
            else:
                vsha = man.get("sha", "")
                anc = snap.get("ancestors", {})
                flags = [anc.get(p.get("merge_sha") or "", {}).get("v:" + vsha) for _, p in merged]
                if all(f is True for f in flags):
                    level, source = "verified", "вручную"
                elif any(f is False for f in flags):
                    warnings.append(f"отметка «проверено» устарела: после {vsha[:7]} в пункт влит новый код")
                else:
                    warnings.append("нет данных, относится ли отметка «проверено» к текущему коду")
        elif _lvl(want) > _lvl(level):
            level, source = want, "вручную"
    return {"level": level, "source": source, "warnings": warnings, "open_prs": [n for n, _ in open_prs]}


def is_done(item: dict, level: str) -> bool:
    if item["kind"] == "owner":
        return level == "verified"
    return _lvl(level) >= _lvl("deployed")


def remaining(item: dict, level: str) -> float:
    return round(item["size"] * (1 - LEVEL_PCT[level] / 100), 2)


def gate_set(gate: str) -> set[str]:
    return set(GATES[: GATES.index(gate) + 1])


def compute(data: dict, snap: dict) -> dict:
    items = all_items(data)
    st = {it["id"]: derive(it, snap) for it in items}
    by_id = {it["id"]: it for it in items}

    def pct(sel: list[dict]) -> float:
        total = sum(it["size"] for it in sel)
        if not total:
            return 0.0
        return round(sum(it["size"] * LEVEL_PCT[st[it["id"]]["level"]] for it in sel) / total, 1)

    def agent_days(sel: list[dict]) -> float:
        return round(sum(remaining(it, st[it["id"]]["level"]) for it in sel if it["kind"] != "owner"), 1)

    def in_scn(it: dict, scn: str | None) -> bool:
        # scn None: все пункты (общая сводка); иначе общая часть и своя ветка сценария
        return scn is None or it.get("scenario") in (None, scn)

    memo: dict[tuple[str | None, str], tuple[float, list[str]]] = {}

    def path(iid: str, scn: str | None = None) -> tuple[float, list[str]]:
        key = (scn, iid)
        if key in memo:
            return memo[key]
        it = by_id[iid]
        lv = st[iid]["level"]
        if is_done(it, lv):
            memo[key] = (0.0, [])
            return memo[key]
        own = 0.5 if it["kind"] == "owner" else remaining(it, lv)
        best: tuple[float, list[str]] = (0.0, [])
        for d in it.get("depends", []):
            if not in_scn(by_id[d], scn):
                continue
            c = path(d, scn)
            if c[0] > best[0]:
                best = c
        memo[key] = (round(own + best[0], 2), best[1] + [iid])
        return memo[key]

    def milestone(sel: list[dict]) -> dict:
        crit = max((path(it["id"]) for it in sel), key=lambda x: x[0], default=(0.0, []))
        scenarios = {}
        for sc in SCENARIOS:
            ssel = [it for it in sel if in_scn(it, sc)]
            sc_crit = max((path(it["id"], sc) for it in ssel), key=lambda x: x[0], default=(0.0, []))
            scenarios[sc] = {
                "pct": pct(ssel),
                "agent_days": agent_days(ssel),
                "critical_days": sc_crit[0],
                "critical": sc_crit[1],
                "owner_open": [it["id"] for it in ssel if it["kind"] == "owner" and not is_done(it, st[it["id"]]["level"])],
                "count": len(ssel),
                "done": sum(1 for it in ssel if is_done(it, st[it["id"]]["level"])),
            }
        return {
            "pct": pct(sel),
            "agent_days": agent_days(sel),
            "critical_days": crit[0],
            "critical": crit[1],
            "scenarios": scenarios,
            "owner_open": [it["id"] for it in sel if it["kind"] == "owner" and not is_done(it, st[it["id"]]["level"])],
            "count": len(sel),
            "done": sum(1 for it in sel if is_done(it, st[it["id"]]["level"])),
        }

    milestones = {g: milestone([it for it in items if it["gate"] in gate_set(g)]) for g in GATES}
    # «можно начать подключать»: помеченные пункты (connect), не уровень рубежей, а срез внутри них
    connect = milestone([it for it in items if it.get("connect") is True])
    blocks = []
    for b in data["blocks"]:
        counts = {lv: 0 for lv in LEVELS}
        for it in b["items"]:
            counts[st[it["id"]]["level"]] += 1
        blocks.append({"id": b["id"], "title": b["title"], "pct": pct(b["items"]),
                       "agent_days": agent_days(b["items"]), "counts": counts,
                       "first_pct": pct([it for it in b["items"] if it["gate"] == "first"]) if any(it["gate"] == "first" for it in b["items"]) else None})
    startable, working, waiting_owner = [], [], []
    for it in items:
        lv = st[it["id"]]["level"]
        if is_done(it, lv):
            continue
        deps_open = [d for d in it.get("depends", []) if not is_done(by_id[d], st[d]["level"])]
        if it["kind"] == "owner" or it.get("blocked"):
            waiting_owner.append(it["id"])
        elif lv in ("in_progress", "code_ready", "accepted"):
            working.append(it["id"])
        elif not deps_open:
            startable.append(it["id"])
    return {"status": st, "milestones": milestones, "connect": connect, "blocks": blocks,
            "startable": startable, "working": working, "waiting": waiting_owner}


# ---------------------------------------------------------------- отрисовка

def clean(text: str, limit: int = 120) -> str:
    """Текст из GitHub в таблицу: без разметки, упоминаний и буквы, которую проект не пишет."""
    t = str(text).replace("ё", "е").replace("Ё", "Е")
    t = re.sub(r"[`<>|\[\]\r\n*\\]", " ", t).replace("@", "@​")
    t = re.sub(r"\s+", " ", t).strip()
    t = t if len(t) <= limit else t[: limit - 1] + "…"
    return t.replace("_", "\\_")  # имена вида GOOGLE_CLIENT_ID остаются читаемыми и без курсива


def link_pr(n: int) -> str:
    return f"[#{n}](https://github.com/{REPO}/pull/{n})"


def link_issue(n: int) -> str:
    return f"[#{n}](https://github.com/{REPO}/issues/{n})"


def run_link(run: dict | None) -> str:
    if not run:
        return "нет данных"
    concl = {"success": "успех", "failure": "сбой", "cancelled": "отменен"}.get(run.get("conclusion") or "", run.get("conclusion") or run.get("status") or "?")
    return f"[{run['id']}](https://github.com/{REPO}/actions/runs/{run['id']}) {run.get('date', '')[:16].replace('T', ' ')} UTC, {concl}, {str(run.get('sha', ''))[:7]}"


def render(data: dict, snap: dict, res: dict) -> str:
    items = all_items(data)
    by_id = {it["id"]: it for it in items}
    st = res["status"]
    out: list[str] = []
    gen = snap.get("generated_at", "нет данных")
    out.append(f"Срез: {gen[:16].replace('T', ' ')} UTC. Собрано скриптом `scripts/roadmap_status.py` из GitHub; руками не править (методика: docs/ROADMAP.md).")
    out.append("")
    dep = snap.get("deployed") or {}
    main_sha = snap.get("main_sha") or ""
    dep_sha = dep.get("sha") or ""
    src = {"health": "по /health сервера", "given": "задано при запуске (--deployed-sha)"}.get(dep.get("source", ""), "нет данных: /health недоступен, «выложено» не засчитывается")
    behind = snap.get("behind_by")
    out.append("### Что сейчас на сервере")
    out.append("")
    out.append("| Что | Значение |")
    out.append("|---|---|")
    out.append(f"| Вершина main | `{main_sha[:7] or 'нет данных'}` |")
    behind_txt = "нет данных" if behind is None else ("совпадает с main" if behind == 0 else f"main впереди на {behind} коммитов")
    out.append(f"| Релиз на сервере | `{dep_sha[:7] or 'нет данных'}` ({src}); {behind_txt} |")
    for wf, title in WORKFLOWS:
        out.append(f"| {title} | {run_link(snap.get('runs', {}).get(wf))} |")
    out.append(f"| Открытых PR / Issue | {snap.get('open_pr_count', 'нет данных')} / {snap.get('open_issue_count', 'нет данных')} |")
    out.append("")
    out.append("### Готовность по рубежам")
    out.append("")
    out.append("| Рубеж | Готовность | Пунктов готово | Осталось работы агентов, дней | Критический путь, дней | Ждут владельца |")
    out.append("|---|---|---|---|---|---|")
    c = res["connect"]
    if c["count"]:
        out.append(f"| Можно начать подключать (пункты с пометкой «подключение»; срез внутри рубежей 1-2) | **{c['pct']:.0f}%** | {c['done']} из {c['count']} | {c['agent_days']} | {c['critical_days']} | {len(c['owner_open'])} |")
    for g in GATES:
        m = res["milestones"][g]
        out.append(f"| {GATE_RU[g]} | **{m['pct']:.0f}%** | {m['done']} из {m['count']} | {m['agent_days']} | {m['critical_days']} | {len(m['owner_open'])} |")
    out.append("")
    out.append("Рубежи вложены: коммерческий запуск включает пункты первого клиента, полная концепция включает все. Дни: оценка размера оставшейся работы (гипотеза, не замер); критический путь: самая длинная цепочка зависимостей, его нельзя сократить параллельной работой.")
    out.append("")
    out.append("### Готовность по блокам")
    out.append("")
    out.append("| Блок | Готовность | Для 1-го клиента | " + " | ".join(LEVEL_RU[lv] for lv in LEVELS) + " | Осталось, дней |")
    out.append("|---|---|---|" + "---|" * len(LEVELS) + "---|")
    for b in res["blocks"]:
        fp = "нет пунктов" if b["first_pct"] is None else f"{b['first_pct']:.0f}%"
        cells = " | ".join(str(b["counts"][lv] or "") for lv in LEVELS)
        out.append(f"| {b['id']} {b['title']} | **{b['pct']:.0f}%** | {fp} | {cells} | {b['agent_days']} |")
    out.append("")
    sections = [("Критический путь до первого платного клиента", res["milestones"]["first"])]
    if res["connect"]["count"]:
        sections.insert(0, ("Критический путь до «можно начать подключать»", res["connect"]))
    for title, ms in sections:
        out.append(f"### {title}")
        out.append("")
        out.append("Считается отдельно для каждого сценария выпуска: общая обязательная часть плюс своя ветка. Общий пункт карты считается и там, и там.")
        out.append("")
        for sc, label in SCENARIOS.items():
            m = ms["scenarios"][sc]
            crit = m["critical"]
            out.append(f"**{label[0].upper()}{label[1:]}**: {m['pct']:.0f}%, осталось {m['critical_days']} дн. по цепочке, пунктов {m['done']} из {m['count']}")
            out.append("")
            if crit:
                out.append(" -> ".join(f"{i} {clean(by_id[i]['title'], 60)} ({LEVEL_RU[st[i]['level']]})" for i in crit))
            else:
                out.append("Нет незавершенных пунктов.")
            out.append("")
    out.append("### Можно начинать сейчас (зависимости выполнены, параллельно)")
    out.append("")
    for iid in res["startable"]:
        it = by_id[iid]
        refs = ", ".join(link_issue(n) for n in it.get("issues", [])) or "задачи нет"
        out.append(f"- {iid} {clean(it['title'])} (рубеж {GATE_SHORT[it['gate']]}, {it['size']} дн.; {refs})")
    if not res["startable"]:
        out.append("- нет")
    out.append("")
    out.append("### Ждут владельца или внешнего")
    out.append("")
    for iid in res["waiting"]:
        it = by_id[iid]
        out.append(f"- {iid} {clean(it['title'])}: {clean(it.get('blocked') or 'решение владельца', 160)}")
    if not res["waiting"]:
        out.append("- нет")
    out.append("")
    out.append("### Влито вне карты")
    out.append("")
    out.append("PR с кодом (не только docs/ и .md в корне), влитые в main после самой ранней проверки в эксплуатации и не привязанные ни к одному пункту. Они могли изменить проверенное: координатор привязывает их к пунктам (items.json или строка «Карта:»).")
    out.append("")
    um = snap.get("unmapped")
    if um is None:
        out.append("- нет данных")
    for u in um or []:
        if "unknown_sha" in u:
            out.append(f"- дата проверки {clean(u['unknown_sha'][:7])} неизвестна: PR после нее могли не попасть в список")
            continue
        areas = ", ".join(clean(a, 40) for a in u.get("areas", []))
        out.append(f"- {link_pr(u['number'])}, влит {str(u.get('merged_at', ''))[:10]}: {areas}")
    if um == []:
        out.append("- нет")
    out.append("")
    out.append("### Все пункты")
    out.append("")
    for b in data["blocks"]:
        out.append(f"<details><summary>{b['id']} {clean(b['title'])}: {next(x['pct'] for x in res['blocks'] if x['id'] == b['id']):.0f}%</summary>")
        out.append("")
        out.append("| Пункт | Рубеж | Статус | Issue | PR | Примечание |")
        out.append("|---|---|---|---|---|---|")
        for it in b["items"]:
            s = st[it["id"]]
            prs = sorted(set(it.get("prs", [])) | set(s["open_prs"]))
            note_parts = []
            if s["source"] == "вручную" and it.get("manual"):
                note_parts.append(clean(it["manual"]["evidence"], 160))
            if it.get("blocked") and not is_done(it, s["level"]):
                note_parts.append("ждет: " + clean(it["blocked"], 120))
            open_deps = [d for d in it.get("depends", []) if not is_done(by_id[d], st[d]["level"])]
            if open_deps:
                note_parts.append("после " + ", ".join(open_deps))
            if it.get("connect") is True:
                note_parts.append("подключение")
            if it.get("next_stage") is True:
                note_parts.append("следующий этап")
            if it.get("note"):
                note_parts.append(clean(it["note"], 160))
            note_parts += [clean(w, 160) for w in s["warnings"]]
            out.append(
                f"| {it['id']} {clean(it['title'])} | {GATE_SHORT[it['gate']]} | {LEVEL_RU[s['level']]} | "
                f"{', '.join(link_issue(n) for n in it.get('issues', [])) or ''} | {', '.join(link_pr(n) for n in prs) or ''} | {'; '.join(note_parts)} |"
            )
        out.append("")
        out.append("</details>")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def write_doc(path: str, block: str) -> bool:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if START not in text or END not in text or text.index(START) > text.index(END):
        raise SystemExit(f"{path}: нет меток {START} и {END}")
    head, rest = text.split(START, 1)
    _, tail = rest.split(END, 1)
    new = head + START + "\n" + block + END + tail
    if new == text:
        return False
    with open(path, "w", encoding="utf-8") as f:
        f.write(new)
    return True


# ---------------------------------------------------------------- сбор из GitHub

class GitHub:
    def __init__(self, repo: str, token: str | None):
        self.repo = repo
        self.token = token
        self.calls = 0

    def get(self, path: str):
        if "://" in path:
            raise ValueError("только относительные пути API GitHub")  # токен не уходит на чужие адреса
        url = f"https://api.github.com/repos/{self.repo}/{path}"
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "echo-roadmap"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        self.calls += 1
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    def pages(self, path: str, limit: int = 10, first: int = 1) -> list:
        out: list = []
        sep = "&" if "?" in path else "?"
        for page in range(first, first + limit):
            chunk = self.get(f"{path}{sep}per_page=100&page={page}")
            out.extend(chunk)
            if len(chunk) < 100:
                break
        return out


def fetch_health(url: str) -> str | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "echo-roadmap"})
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read(4000).decode("utf-8", "replace")
        v = json.loads(body).get("version", "")
        return v if HEX40.match(str(v)) else None
    except (urllib.error.URLError, ValueError, OSError, AttributeError):
        return None


def git_is_ancestor(a: str, b: str) -> bool | None:
    try:
        r = subprocess.run(["git", "merge-base", "--is-ancestor", a, b], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode in (0, 1):
        return r.returncode == 0
    return None  # коммита нет в локальной истории


PULLS = "pulls?state=all&sort=created&direction=desc"
LISTED_PAGES = 10  # столько страниц по 100 PR читается всегда; дальше только поиск PR из items.json
MAX_PULL_PAGES = 100


def collect(data: dict, gh: GitHub, deployed_sha: str | None, health_url: str) -> dict:
    snap: dict = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    snap["main_sha"] = gh.get("branches/main")["commit"]["sha"]
    item_ids = {it["id"] for it in all_items(data)}
    pulls = gh.pages(PULLS, limit=LISTED_PAGES)
    prs: dict = {}
    marked: dict[str, list[int]] = {}
    own_repo = gh.repo.lower()
    open_count = 0
    for p in pulls:
        base = ((p.get("base") or {}).get("ref") or "")
        state = p["state"]
        if p.get("merged_at"):
            state = "merged" if base == "main" else "closed"  # влит в другую ветку: в main его нет
        head_repo = ((p.get("head") or {}).get("repo") or {}).get("full_name", "").lower()
        prs[str(p["number"])] = {"state": state, "draft": bool(p.get("draft")),
                                 "merge_sha": p.get("merge_commit_sha") if state == "merged" else None,
                                 "merged_at": p.get("merged_at") if state == "merged" else None,
                                 "head_sha": (p.get("head") or {}).get("sha"), "fork": head_repo != own_repo}
        if state == "open":
            open_count += 1
        if head_repo != own_repo or base != "main" or state == "closed":
            continue  # разметку «Карта:» принимаем только у PR этого репозитория в main
        for m in MARK.finditer(visible_text(p.get("body") or "")):
            for iid in re.split(r"\s*,\s*", m.group(1).strip()):
                if iid in item_ids and p["number"] not in marked.setdefault(iid, []):
                    marked[iid].append(p["number"])
    # Явно указанные в items.json PR, не попавшие в список, ищутся на его следующих страницах: по 100 за запрос, а не по
    # одному (30.12.2026: 261 запрос на каждую сводку). Чего нет и там, запрашивается по номеру.
    want = {n for it in all_items(data) for n in it.get("prs", []) if str(n) not in prs}
    older: dict = {}
    page = LISTED_PAGES
    while len(pulls) >= LISTED_PAGES * 100 and want - set(older) and page < MAX_PULL_PAGES:
        page += 1
        chunk = gh.pages(PULLS, limit=1, first=page)
        older.update({p["number"]: p for p in chunk})
        if len(chunk) < 100:
            break
    for it in all_items(data):
        for n in it.get("prs", []):
            if str(n) in prs:
                continue
            try:
                p = older.get(n) or gh.get(f"pulls/{n}")
            except urllib.error.HTTPError:
                continue  # нет такого PR: derive понизит пункт и покажет предупреждение
            base = ((p.get("base") or {}).get("ref") or "")
            state = p["state"]
            if p.get("merged_at"):
                state = "merged" if base == "main" else "closed"
            head_repo = ((p.get("head") or {}).get("repo") or {}).get("full_name", "").lower()
            prs[str(n)] = {"state": state, "draft": bool(p.get("draft")),
                           "merge_sha": p.get("merge_commit_sha") if state == "merged" else None,
                           "head_sha": (p.get("head") or {}).get("sha"), "fork": head_repo != own_repo}
    for n, p in prs.items():
        if p["state"] == "open" and not p["fork"] and p["head_sha"]:
            runs = gh.get(f"commits/{p['head_sha']}/check-runs?per_page=100").get("check_runs", [])
            if not runs:
                p["checks"] = "none"
            elif any(r.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required", "startup_failure") for r in runs):
                p["checks"] = "failure"
            elif all(r.get("status") == "completed" and r.get("conclusion") in OK_CHECKS for r in runs):
                p["checks"] = "success"
            else:
                p["checks"] = "pending"
    snap["prs"] = prs
    snap["marked"] = marked
    snap["open_pr_count"] = open_count
    issues = gh.pages("issues?state=open")
    snap["open_issue_count"] = sum(1 for i in issues if "pull_request" not in i)
    runs: dict = {}
    for wf, _ in WORKFLOWS:
        try:
            r = gh.get(f"actions/workflows/{wf}/runs?branch=main&per_page=1&status=completed")
            wr = (r.get("workflow_runs") or [None])[0]
            # системные обновления применяются только запуском по push (ручной check или status ничего не меняет)
            if wf == "sysupdate.yml":
                okr = sysupdate_applied(gh)
            else:
                ok = gh.get(f"actions/workflows/{wf}/runs?branch=main&per_page=1&status=success")
                okr = (ok.get("workflow_runs") or [None])[0]
        except urllib.error.HTTPError:
            wr = okr = None
        runs[wf] = None if not wr else {"id": wr["id"], "date": wr["created_at"], "conclusion": wr.get("conclusion"), "sha": wr["head_sha"]}
        runs[wf + ":success"] = None if not okr else {"id": okr["id"], "date": okr["created_at"], "conclusion": "success", "sha": okr["head_sha"]}
    snap["runs"] = runs
    # Версия релиза только с сервера: head_sha запуска выката не равен выкаченной версии (ручной ref, откат).
    if deployed_sha and HEX40.match(deployed_sha):
        snap["deployed"] = {"sha": deployed_sha, "source": "given"}
    else:
        dep = fetch_health(health_url)
        snap["deployed"] = {"sha": dep, "source": "health"} if dep else {}
    sys_ok = runs.get("sysupdate.yml:success")
    dsha = snap["deployed"].get("sha")
    ssha = sys_ok["sha"] if sys_ok else None
    if dsha:
        try:
            snap["behind_by"] = gh.get(f"compare/{dsha}...{snap['main_sha']}").get("ahead_by")
        except urllib.error.HTTPError:
            snap["behind_by"] = None
    anc: dict = {}
    for it in all_items(data):
        nums = {str(n) for n in it.get("prs", [])} | {str(n) for n in marked.get(it["id"], [])}
        vsha = (it.get("manual") or {}).get("sha")
        for n in nums:
            p = prs.get(n)
            if not p or p["state"] != "merged" or not p["merge_sha"]:
                continue
            m = p["merge_sha"]
            a = anc.setdefault(m, {})
            if "deployed" not in a:
                a["deployed"] = ancestor(gh, m, dsha)
                a["sysupdate"] = ancestor(gh, m, ssha)
            if vsha and "v:" + vsha not in a:
                a["v:" + vsha] = ancestor(gh, m, vsha)
    snap["ancestors"] = anc
    snap["unmapped"] = unmapped_merges(data, gh, prs, marked)
    return snap


# Части описания PR, которых читатель не видит или видит как код. Это один проход: кто начался раньше,
# тот и главный (забор внутри комментария не мешает закрыть комментарий и наоборот). Повторы ограничены,
# чтобы разбор чужого длинного текста не становился квадратичным.
_HIDDEN = re.compile(
    "|".join((
        r"^ {0,3}(?P<f>`{3,}(?=[^`\n]*$)|~{3,})[\s\S]*?(?:^ {0,3}(?P=f)[`~]*[ \t\r]*$|\Z)",  # забор
        r"(?<![`\\])(?P<t>`{1,10})(?!`)(?:(?!\n[ \t\r]*\n)[^`]){0,2000}(?P=t)(?!`)",  # встроенный код
        # в начале строки незакрытая разметка прячет все до конца, в середине фразы GitHub показывает ее текстом
        r"^ {0,3}(?:<!--[\s\S]*?(?:-->|\Z)|<!\[CDATA\[[\s\S]*?(?:\]\]>|\Z)|<\?[\s\S]*?(?:\?>|\Z))",
        r"<!--(?:(?!<!--)[\s\S])*?-->",
        r"<!\[CDATA\[(?:(?!<!\[)[\s\S])*?\]\]>",
        r"<\?(?:(?!<\?)[\s\S])*?\?>",
        r"""<[A-Za-z/!](?:"[^"]{0,2000}"|'[^']{0,2000}'|[^<>"']){0,2000}>""",  # тег с атрибутами
        r"!\[[^\[\]]{0,2000}\]",  # подпись картинки
        r"""\]\([^()"'\n]{0,2000}(?:"[^"]{0,2000}"|'[^']{0,2000}')[ \t\r\n]{0,20}\)""",  # title ссылки
        r"""^ {0,3}\[[^\]\n]{1,200}\]:[^"'\n]{0,2000}\n?[ \t]{0,20}(?:"[^"]{0,2000}"|'[^']{0,2000}')""",  # сноска
    )),
    re.M,
)


def visible_text(body: str) -> str:
    """Видимый текст описания без комментариев, кода и атрибутов: «Карта:» должна быть видна читателю PR."""
    return _HIDDEN.sub("", body)


def _is_doc(path: str) -> bool:
    """Документ: docs/ или файл .md в корне (AGENTS.md, CLAUDE.md). Код и workflow документом не считаются."""
    return path.startswith("docs/") or ("/" not in path and path.endswith(".md"))


def unmapped_merges(data: dict, gh: GitHub, prs: dict, marked: dict) -> list[dict] | None:
    """Влитые в main PR с кодом (не только docs/), которые не привязаны ни к одному пункту и влиты после
    самой ранней проверки в эксплуатации. Такой код мог изменить проверенное, а отметка этого не видит:
    координатор привязывает PR к пункту (и пункт теряет «проверено» до новой живой проверки)."""
    linked = {n for it in all_items(data) for n in it.get("prs", [])} | {n for v in marked.values() for n in v}
    shas = sorted({(it.get("manual") or {}).get("sha") for it in all_items(data)} - {None, ""})
    if not shas:
        return []  # проверок в эксплуатации нет: сравнивать не с чем
    dates, unknown = [], []
    for sha in shas:
        date = commit_date(gh, sha)
        if date:
            dates.append(date)
        else:
            unknown.append(sha)
    if not dates:
        return None  # ни одной даты: «нет данных», а не «нет»
    since = min(dates)
    out = []
    for n, p in prs.items():
        # PR из форка тоже показывается: его разметку «Карта:» не принимаем, а код в main он меняет
        if p["state"] != "merged" or int(n) in linked or not p.get("merged_at") or p["merged_at"] <= since:
            continue
        names = git_changed_files(p.get("merge_sha"))
        if names is None:
            try:
                names = [f.get("filename", "") for f in gh.pages(f"pulls/{n}/files", limit=30)]  # предел API 3000 файлов
            except urllib.error.HTTPError:
                out.append({"number": int(n), "merged_at": p["merged_at"], "areas": ["нет данных"]})
                continue
        code = [f for f in names if not _is_doc(f)]
        if code:
            areas = sorted({c.split("/")[0] + ("/" if "/" in c else "") for c in code})
            out.append({"number": int(n), "merged_at": p["merged_at"], "areas": areas})
    out.sort(key=lambda x: x["number"])
    # неизвестная дата не скрывает найденное по остальным, но и не выдается за «нет»
    return out + [{"unknown_sha": sha} for sha in unknown]


def git_changed_files(sha: str | None) -> list[str] | None:
    """Файлы, которые влитый PR изменил в main (против первого родителя; у переименованного новое имя, как в API).
    None: коммита или его родителя нет в локальной истории."""
    if not sha or not HEX40.match(sha):
        return None
    try:
        r = subprocess.run(["git", "diff", "--name-only", "-z", "-M", f"{sha}^1", sha, "--"], capture_output=True, text=True,
                           timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return [f for f in r.stdout.split("\0") if f] if r.returncode == 0 else None


def git_commit_time(sha: str) -> int | None:
    try:
        r = subprocess.run(["git", "show", "-s", "--format=%ct", f"{sha}^{{commit}}"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else None


def commit_date(gh: GitHub, sha: str) -> str | None:
    """Дата коммита в UTC в том же виде, что merged_at: сначала из локальной истории, затем из API."""
    ts = git_commit_time(sha)
    if ts is not None:
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        return gh.get(f"commits/{sha}")["commit"]["committer"]["date"]
    except (urllib.error.HTTPError, KeyError, TypeError):
        return None


SYSUPDATE_APPLY_STEP = "Применить или проверить на сервере"


def sysupdate_applied(gh: GitHub, scan: int = 10) -> dict | None:
    """Последний запуск sysupdate.yml, который действительно применил архив.

    Зеленый запуск по push еще не доказательство: если механизм на сервере не установлен, шаг
    применения пропускается (skipped), а запуск остается зеленым. Засчитывается только запуск
    по push (режим apply), где шаг применения завершился success."""
    r = gh.get(f"actions/workflows/sysupdate.yml/runs?branch=main&event=push&status=success&per_page={scan}")
    for run in r.get("workflow_runs") or []:
        try:
            jobs = gh.get(f"actions/runs/{run['id']}/jobs").get("jobs", [])
        except urllib.error.HTTPError:
            continue
        steps = [st for j in jobs for st in (j.get("steps") or []) if st.get("name") == SYSUPDATE_APPLY_STEP]
        if steps and all(st.get("conclusion") == "success" for st in steps):
            return run
    return None


def ancestor(gh: GitHub, a: str, b: str | None) -> bool | None:
    if not b:
        return None
    if a == b:
        return True
    local = git_is_ancestor(a, b)
    if local is not None:
        return local
    try:
        st = gh.get(f"compare/{a}...{b}").get("status")
    except urllib.error.HTTPError:
        return None
    return st in ("ahead", "identical")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--items", default="docs/roadmap/items.json")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", REPO))
    ap.add_argument("--snapshot", help="взять снимок из файла вместо GitHub")
    ap.add_argument("--save-snapshot", help="сохранить снимок в файл")
    ap.add_argument("--deployed-sha", help="версия релиза на сервере (40 hex), иначе /health")
    ap.add_argument("--health-url", default=HEALTH_URL)
    ap.add_argument("--out", help="записать сводку в файл (иначе stdout)")
    ap.add_argument("--write-doc", help="заменить блок между метками в документе")
    ap.add_argument("--check", action="store_true", help="только проверить items.json и сверку с реестром требований")
    ap.add_argument("--requirements", default="docs/REQUIREMENTS.md", help="реестр требований для --check")
    args = ap.parse_args(argv)

    data = load_items(args.items)
    errors = validate(data)
    if errors:
        print("Ошибки docs/roadmap/items.json:\n" + "\n".join(errors), file=sys.stderr)
        return 1
    if args.check:
        req_errors = check_requirements(data, args.requirements)
        if req_errors:
            print(f"Расхождения {args.requirements} и карты:\n" + "\n".join(req_errors), file=sys.stderr)
            return 1
        print(f"items.json: {len(all_items(data))} пунктов, ошибок нет; реестр требований сходится с картой")
        return 0
    if args.snapshot:
        with open(args.snapshot, encoding="utf-8") as f:
            snap = json.load(f)
    else:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        gh = GitHub(args.repo, token)
        snap = collect(data, gh, args.deployed_sha, args.health_url)
        # запас запросов у всех workflow репозитория общий: 30.12.2026 сводка съела его, и ворота приемки с выкатом встали
        print(f"Запросов к GitHub: {gh.calls}", file=sys.stderr)
    if args.save_snapshot:
        with open(args.save_snapshot, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=1, sort_keys=True)
    md = render(data, snap, compute(data, snap))
    if args.write_doc:
        write_doc(args.write_doc, md)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(md)
    elif not args.write_doc:
        sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
