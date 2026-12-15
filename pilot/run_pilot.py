#!/usr/bin/env python3
"""Пилот статей через ИИ-роутер routerai.ru (OpenAI-формат). Только стандартная библиотека.
Ключ берется из AI_KEY, нигде не печатается. Результат: pilot/out/results.json и report.md."""
import json, os, re, sys, time, urllib.request, urllib.error

BASE = os.environ.get("AI_BASE", "https://routerai.ru/api/v1")
KEY = os.environ.get("AI_KEY", "")
OUT = os.environ.get("PILOT_OUT", "pilot/out")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIEF = open(os.path.join(ROOT, "content/echo-ai/brief-public.md"), encoding="utf-8").read()
TOPICS = [  # (тема, ключ, актив)
    ("Заходы ChatGPT на сайт: робот или человек", "заходы ChatGPT на сайт", "таблица четырех слоев метрик и реальные числа Лиды из брифа с источником и датой"),
    ("Стоимость SEO статей: цены российских сервисов", "стоимость SEO статей", "таблица цен сервисов из брифа с датой проверки 03.12.2026"),
    ("Чек-лист SEO статьи перед публикацией", "чек-лист SEO статьи", "чек-лист из 10 пунктов"),
]
FAMILIES = {  # регулярка по id модели в /v1/models
    "claude-sonnet": r"sonnet",
    "gemini-flash": r"gemini.*flash",
    "deepseek-pro": r"deepseek.*pro",
}
FORBIDDEN = ["уникальный", "лучший на рынке", "революционный"]


MAX_REQUESTS = int(os.environ.get("MAX_REQUESTS", "8"))  # потолок вызовов /chat/completions за запуск (3 статьи + 3 корректора + запас)
REQUESTS = 0
ATTEMPTS = []  # журнал всех попыток вызова /chat/completions (A-COST-01): этап, модель, итог, usage; пишется в attempts.json
STAGE = {"stage": None, "model": None, "topic": None}  # этап текущего вызова: author | judge


def usage_of(resp):
    """Подтвержденный расход из ответа роутера или None. Неполный usage не дополняется нулем и оценкой по длине."""
    u = resp.get("usage") if isinstance(resp, dict) else None
    if not isinstance(u, dict): return None
    p, c = u.get("prompt_tokens"), u.get("completion_tokens")
    ok = lambda x: isinstance(x, int) and not isinstance(x, bool) and x >= 0
    return {"prompt_tokens": p, "completion_tokens": c} if ok(p) and ok(c) else None


def stage_cost(usage, price, unit):
    """Цена одного этапа; None («нет данных»), если нет usage, цены или подтвержденной единицы цены."""
    if usage is None or price is None or unit not in ("per_token", "per_1m"): return None
    if price.get("in") is None or price.get("out") is None: return None
    div = 1 if unit == "per_token" else 1e6
    return (usage["prompt_tokens"] * price["in"] + usage["completion_tokens"] * price["out"]) / div


def sum_known(costs):
    """Сумма цен; если хотя бы одна неизвестна, итог неизвестен (None), не частичная сумма."""
    return None if (not costs or any(c is None for c in costs)) else sum(costs)


def log_attempt(payload, outcome, resp=None, seconds=None):
    ATTEMPTS.append({"n": len(ATTEMPTS) + 1, "stage": STAGE["stage"], "topic": STAGE["topic"],
        "model": payload.get("model"), "outcome": outcome, "usage": usage_of(resp) if resp is not None else None,
        "seconds": seconds, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Переадресация не выполняется: urllib перенес бы заголовок Authorization с ключом на новый адрес, в том числе на
    другой хост и на http. Ответ 3xx становится ошибкой без повтора (Issue #471)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "переадресация запрещена", headers, fp)


# urlopen идет через этот opener: запрет действует на все вызовы модуля
urllib.request.install_opener(urllib.request.build_opener(_NoRedirect))


def call(path, payload=None):
    global REQUESTS
    if payload is not None:
        REQUESTS += 1
        if REQUESTS > MAX_REQUESTS: sys.exit(f"Потолок запросов {MAX_REQUESTS} превышен, стоп")
    req = urllib.request.Request(BASE + path, method="POST" if payload else "GET",
        data=json.dumps(payload).encode() if payload else None,
        headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    for attempt in range(3):
        if attempt and payload is not None:
            REQUESTS += 1
            if REQUESTS > MAX_REQUESTS: sys.exit(f"Потолок запросов {MAX_REQUESTS} превышен, стоп")
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                resp = json.load(r)
            if payload is not None: log_attempt(payload, "ok", resp, round(time.time() - t0, 1))
            return resp
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300].replace(KEY, "***")
            if payload is not None: log_attempt(payload, f"http_{e.code}", None, round(time.time() - t0, 1))
            if e.code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(5 * (attempt + 1)); continue
            flush_attempts()
            sys.exit(f"HTTP {e.code} {path}: {body}")
        except Exception as e:
            if payload is not None: log_attempt(payload, type(e).__name__, None, round(time.time() - t0, 1))
            if attempt == 2:
                flush_attempts()
                sys.exit(f"{path}: {type(e).__name__}")
            time.sleep(5)


def flush_attempts():
    """Журнал попыток пишется и при аварийном выходе: брак и обрывы тоже стоят денег."""
    try:
        os.makedirs(OUT, exist_ok=True)
        with open(f"{OUT}/attempts.json", "w", encoding="utf-8") as f:
            json.dump(ATTEMPTS, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def newest(ids, pattern):
    cand = [i for i in ids if re.search(pattern, i, re.I) and not re.search(r"lite|image|preview|audio|tts|embed", i, re.I)]
    # старший номер версии: сравнение по числам в id
    key = lambda s: [int(x) for x in re.findall(r"\d+", s) if len(x) < 4]
    return sorted(cand, key=key)[-1] if cand else None


def find_price(entry):
    """Ищет цены вход/выход в записи модели; формат шлюза уточняется по первому запуску."""
    flat = json.dumps(entry, ensure_ascii=False).lower()
    p = entry.get("pricing") or entry.get("price") or {}
    def num(*names):
        for n in names:
            for src in (p, entry):
                if isinstance(src, dict) and isinstance(src.get(n), (int, float, str)):
                    try: return float(src[n])
                    except ValueError: pass
        return None
    return {"in": num("prompt", "input", "input_price", "prompt_price"),
            "out": num("completion", "output", "output_price", "completion_price"),
            "raw": p if p else None, "hint": "pricing" in flat}


def writer_messages(title, kw, asset):
    system = ("Ты автор статей для сайта компании. Пиши по-русски, строго по брифу. "
              "Факты и цены только из брифа, ничего не выдумывай; нет данных, значит так и напиши. "
              "Без личных имен, без запретных слов, без обещаний позиций и трафика. "
              "Не используй букву ё. Формат: первая строка '# Заголовок' (50-60 символов, ключ в начале), "
              "затем введение, разделы с подзаголовками, актив (таблица или чек-лист), вывод. 700-900 слов.")
    user = f"БРИФ:\n{BRIEF}\n\nТема: {title}\nКлюч: {kw}\nАктив статьи: {asset}\nНапиши статью. Любое число и факт только из брифа, с источником и датой там, где они есть. Цену Echo AI не называй."
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def rule_checks(text, kw):
    issues = []
    m = re.match(r"\s*#\s*(.+)", text)
    title = m.group(1).strip() if m else ""
    if not 50 <= len(title) <= 60: issues.append(f"title {len(title)} символов, нужно 50-60")
    if kw.split()[0].lower() not in title.lower()[:30]: issues.append("ключ не в начале title")
    for w in FORBIDDEN:
        if w in text.lower(): issues.append(f"запретное слово: {w}")
    if re.search(r"[一-鿿぀-ヿ가-힯]", text): issues.append("иероглифы в тексте")
    lat = re.findall(r"\b[A-Za-z]{4,}\b", text)
    brief_lat = set(re.findall(r"[A-Za-z]{2,}", BRIEF)) | {"GEO", "SEO"}
    lat = [w for w in lat if w not in brief_lat]
    if lat: issues.append("латиница в русском тексте: " + ", ".join(sorted(set(lat))[:8]))
    brief_nums = set(re.findall(r"\d+(?:[\u00a0 ]\d{3})*", BRIEF))
    norm = lambda x: re.sub(r"[\u00a0 ]", "", x)
    known = {norm(x) for x in brief_nums}
    for n in re.findall(r"\d+(?:[\u00a0 ]\d{3})*", text):
        if norm(n) not in known and len(norm(n)) > 1 and norm(n) not in {"10", "30"}:
            issues.append(f"число вне брифа: {n.strip()}")
    if re.search(r"[ёЁ]", text): issues.append("буква ё")
    return title, issues


def judge(judge_model, text):
    sys_p = ("Ты придирчивый корректор русского языка. Найди ошибки в статье: грамматика, "
             "орфография, пунктуация, согласование, калька с английского, неестественные обороты, "
             "посторонние слова на других языках. Ответ только JSON: "
             '{"errors":[{"type":"...","quote":"...","severity":"minor|major"}]}. '
             "Не придумывай ошибок: нет ошибок, значит пустой список.")
    STAGE["stage"] = "judge"
    r = call("/chat/completions", {"model": judge_model, "temperature": 0,
        "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": text}]})
    raw = r["choices"][0]["message"]["content"]
    m = re.search(r"\{.*\}", raw, re.S)
    try: errs = json.loads(m.group(0)).get("errors", [])
    except Exception: errs = [{"type": "judge_parse_failed", "quote": "", "severity": "major"}]
    return errs, usage_of(r)


def main():
    if not KEY: sys.exit("Не задан AI_KEY")
    os.makedirs(OUT, exist_ok=True)
    models = call("/models")
    data = models.get("data", models if isinstance(models, list) else [])
    by_id = {m["id"]: m for m in data}
    json.dump(data, open(f"{OUT}/models.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    chosen = {fam: newest(list(by_id), pat) for fam, pat in FAMILIES.items()}
    missing = [f for f, m in chosen.items() if not m and f == (os.environ.get("ONLY_FAMILY") or "gemini-flash")]
    if missing: sys.exit(f"В /v1/models нет моделей семейств: {missing}. Список в models.json")
    judge_model = os.environ.get("JUDGE_MODEL", "")  # пусто = без модели-корректора, ошибки языка считает ревьюер вручную
    only = os.environ.get("ONLY_FAMILY") or "gemini-flash"
    if only not in FAMILIES: sys.exit(f"Неизвестное семейство {only}; допустимо: {list(FAMILIES)}")  # по умолчанию только Flash; запасной claude-sonnet
    results = []
    for fam, mid in chosen.items():
        if only and fam != only: continue
        if not mid: continue
        for title, kw, asset in TOPICS:
            first = len(ATTEMPTS)
            STAGE.update(stage="author", model=mid, topic=title)
            t0 = time.time()
            r = call("/chat/completions", {"model": mid, "temperature": 0.5, "messages": writer_messages(title, kw, asset)})
            text = r["choices"][0]["message"]["content"]
            ptitle, issues = rule_checks(text, kw)
            errs, _ = judge(judge_model, text) if judge_model else ([], None)
            u = usage_of(r)
            est = max(1, len(text) // 3)
            toks = u["completion_tokens"] if u and u["completion_tokens"] else est  # для плотности ошибок; к цене не относится
            unit = os.environ.get("PRICE_UNIT", "")  # единицу цены роутера подтверждаем по models.json: per_token или per_1m; иначе стоимость «нет данных»
            mine = ATTEMPTS[first:]
            stages = {}
            for st in ("author", "judge"):
                rows = [x for x in mine if x["stage"] == st]
                stages[st] = sum_known([stage_cost(x["usage"], find_price(by_id[x["model"]]) if x["model"] in by_id else None, unit) for x in rows]) if rows else (0.0 if st == "judge" and not judge_model else None)
            cost = sum_known(list(stages.values()))
            major = sum(1 for e in errs if e.get("severity") == "major")
            accepted = None if not judge_model else (not issues and major == 0 and len(errs) * 1000 / toks <= 3)
            reasons = [] if accepted in (True, None) else (["правила: " + i for i in issues] + [f"существенных ошибок языка: {major}"] * (major > 0) + ["плотность ошибок выше 3 на 1000 токенов"] * (len(errs) * 1000 / toks > 3))
            results.append({"family": fam, "model": mid, "price_snapshot": {**find_price(by_id[mid]), "unit": unit or None, "date": time.strftime("%Y-%m-%d", time.gmtime())},
                "topic": title, "title": ptitle,
                "completion_tokens": u["completion_tokens"] if u else None, "prompt_tokens": u["prompt_tokens"] if u else None,
                "completion_tokens_estimate": est, "usage_confirmed": u is not None,
                "attempts": len(mine), "attempts_without_usage": sum(1 for x in mine if x["usage"] is None),
                "seconds": round(time.time() - t0, 1),
                "rule_issues": issues, "language_errors": errs, "errors_per_1000_tokens": round(len(errs) * 1000 / toks, 2) if judge_model else None,
                "major_errors": major, "cost_author": stages["author"], "cost_judge": stages["judge"], "cost": cost,
                "accepted": accepted, "reject_reasons": reasons})
            open(f"{OUT}/{fam}-{len(results)}.md", "w", encoding="utf-8").write(text)
            print(fam, title[:30], "errs", len(errs), "rules", len(issues), flush=True)
    flush_attempts()
    json.dump({"judge": judge_model, "chosen": chosen, "prices": {f: find_price(by_id[m]) for f, m in chosen.items() if m},
               "results": results}, open(f"{OUT}/results.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    lines = ["| Модель | Статей принято | Ошибок на 1000 токенов (среднее) | Цена 3 статей | Цена принятой |", "|---|---|---|---|---|"]
    for fam in chosen:
        rs = [x for x in results if x["family"] == fam]
        if not rs: continue
        nj = not judge_model
        acc = sum(bool(x["accepted"]) for x in rs)
        avg = None if nj else sum(x["errors_per_1000_tokens"] for x in rs) / len(rs)
        rules = sum(len(x["rule_issues"]) for x in rs)
        tot = sum_known([x["cost"] for x in rs])  # все попытки, оба этапа, принятые и забракованные
        per = "нет данных" if (tot is None or nj) else (f"{tot/acc:.4f}" if acc else "нет принятых")
        lines.append(f"| {chosen[fam]} | {'нет данных (ревью вручную)' if nj else f'{acc}/{len(rs)}'} | {'нет данных' if nj else f'{avg:.2f}'} (замечаний правил: {rules}) | {'нет данных' if tot is None else f'{tot:.4f}'} | {per} |")
    open(f"{OUT}/report.md", "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print("модели:", chosen, "| цены из /models (сырые):", {f: find_price(by_id[m])["raw"] for f, m in chosen.items() if m})


if __name__ == "__main__":
    try:
        main()
    finally:
        flush_attempts()  # журнал пишется при любом выходе: лимит запросов, ответ без choices, Ctrl+C
