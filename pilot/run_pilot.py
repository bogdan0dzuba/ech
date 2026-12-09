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
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300].replace(KEY, "***")
            if e.code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(5 * (attempt + 1)); continue
            sys.exit(f"HTTP {e.code} {path}: {body}")
        except Exception as e:
            if attempt == 2: sys.exit(f"{path}: {type(e).__name__}")
            time.sleep(5)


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
    r = call("/chat/completions", {"model": judge_model, "temperature": 0,
        "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": text}]})
    raw = r["choices"][0]["message"]["content"]
    m = re.search(r"\{.*\}", raw, re.S)
    try: return json.loads(m.group(0)).get("errors", [])
    except Exception: return [{"type": "judge_parse_failed", "quote": "", "severity": "major"}]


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
        price = find_price(by_id[mid])
        for title, kw, asset in TOPICS:
            t0 = time.time()
            r = call("/chat/completions", {"model": mid, "temperature": 0.5, "messages": writer_messages(title, kw, asset)})
            text = r["choices"][0]["message"]["content"]
            u = r.get("usage", {})
            ptitle, issues = rule_checks(text, kw)
            errs = judge(judge_model, text) if judge_model else []
            toks = u.get("completion_tokens") or max(1, len(text) // 3)
            cost = None
            unit = os.environ.get("PRICE_UNIT", "")  # единицу цены роутера подтверждаем по models.json: per_token или per_1m; иначе стоимость «нет данных»
            if price["in"] is not None and price["out"] is not None and unit in ("per_token", "per_1m"):
                div = 1 if unit == "per_token" else 1e6
                cost = (u.get("prompt_tokens", 0) * price["in"] + toks * price["out"]) / div
            major = sum(1 for e in errs if e.get("severity") == "major")
            results.append({"family": fam, "model": mid, "topic": title, "title": ptitle,
                "completion_tokens": toks, "prompt_tokens": u.get("prompt_tokens"), "seconds": round(time.time() - t0, 1),
                "rule_issues": issues, "language_errors": errs, "errors_per_1000_tokens": round(len(errs) * 1000 / toks, 2) if judge_model else None,
                "major_errors": major, "cost": cost, "accepted": None if not judge_model else (not issues and major == 0 and len(errs) * 1000 / toks <= 3)})
            open(f"{OUT}/{fam}-{len(results)}.md", "w", encoding="utf-8").write(text)
            print(fam, title[:30], "errs", len(errs), "rules", len(issues), flush=True)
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
        costs = [x["cost"] for x in rs]
        tot = None if None in costs else sum(costs)
        per = "нет данных" if (tot is None or nj) else (f"{tot/acc:.4f}" if acc else "нет принятых")
        lines.append(f"| {chosen[fam]} | {'нет данных (ревью вручную)' if nj else f'{acc}/{len(rs)}'} | {'нет данных' if nj else f'{avg:.2f}'} (замечаний правил: {rules}) | {'нет данных' if tot is None else f'{tot:.4f}'} | {per} |")
    open(f"{OUT}/report.md", "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print("модели:", chosen, "| цены из /models (сырые):", {f: find_price(by_id[m])["raw"] for f, m in chosen.items() if m})


if __name__ == "__main__":
    main()
