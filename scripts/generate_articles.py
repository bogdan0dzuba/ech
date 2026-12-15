#!/usr/bin/env python3
"""Генерация статей клиента по плану тем через routerai.ru (Issue #320, решения 33, 34, 49, 83).

Запускается в Actions закрытого репозитория содержимого (шаблон scripts/content-repo/content-generate.yml), правила
и этот скрипт берутся из ech по SHA из ech.sha. Сервер продукта модель не вызывает (CLAUDE.md, решение 49).

Вход (каталог клиента `content/<slug>/` закрытого репозитория):
  brief-public.md  облачный бриф без ПДн, выгруженный из админки без изменений (решение 80); без него статья не пишется
  prices*          файлы цен (необязательно), уходят в модель вместе с брифом, как их читает check_articles.py
  plan.tsv         план тем, первая версия ручная. Колонки через TAB:
                   slug, primary_query, intent, asset, decision, closest, demand, ymyl[, date]
                   Первые две колонки те же, что читает check_articles.py (конфликт запросов). Строка только из
                   двух колонок это идея темы: в генерацию не идет. Строки с # пропускаются.
Выход:
  content/<slug>/<ГГГГ-ММ>/NN-<slug темы>.md  новые статьи (существующие файлы не перезаписываются), status: published;
                   до публикации их проверяют CI статей, проверяющий в PR и клиент в кабинете (согласование)
  <out>/report.md   итог для PR и журнала закрытого репозитория: темы, файлы, модель, токены, цена, замечания проверки
  <out>/attempts.json  все вызовы модели (этап, итог, usage), пишется и при аварийном выходе (A-COST-01)
  <out>/files.txt   пути созданных статей от корня репозитория

Темы берутся по порядку плана: те, для которых статьи с таким slug у клиента еще нет. Дата: колонка date или
ближайший день от --start (по умолчанию через 7 дней по Москве), не больше --per-day статей клиента в день.
Ключ берется из AI_KEY и нигде не печатается. Цена считается только при подтвержденной единице PRICE_UNIT
(per_token или per_1m), иначе «нет данных». Код выхода: 0 есть новые статьи или нечего делать, 1 ошибка.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import check_articles as ca

BASE = os.environ.get("AI_BASE", "https://routerai.ru/api/v1")
FAMILY = r"gemini.*flash"  # решение 49: Gemini Flash, новейшая версия из /v1/models
SKIP_MODELS = r"lite|image|preview|audio|tts|embed|thinking|exp|online|search|:"  # варианты с поиском и рассуждением другая цена и поведение
CLIENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")  # как app/echo_api/publishing/base.py
MAX_SLUG = 150
MAX_ARTICLES = 3  # потолок статей за запуск: расход согласует владелец (Issue #320)
RETRY_CODES = (429, 500, 502, 503, 504)
REQUESTS_PER_ARTICLE = 2  # один вызов и один повтор при сбое сети или кодах RETRY_CODES
MAX_TOKENS = 8192  # потолок ответа на вызов: статья 700-1000 слов это около 3000 токенов, запас на рассуждение модели
DEADLINE = 1200  # секунд на весь запуск: меньше timeout-minutes работы (30 минут), журнал попыток успевает выгрузиться
CALL_TIMEOUT = 300
PLAN_COLS = ("slug", "primary_query", "intent", "asset", "decision", "closest", "demand", "ymyl")
MOSCOW = dt.timezone(dt.timedelta(hours=3))
DEMAND_RE = re.compile(r"\d[\d\s]*,\s*Вордстат,\s*[^,]+,\s*[^,]+,\s*\d{2}\.\d{2}\.\d{4}")


class GenError(Exception):
    """Остановка до вызова модели или по потолку: причина короткая, без ключа и текста брифа."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Переадресация не выполняется: urllib перенес бы заголовок Authorization с ключом на новый адрес, в том числе на
    другой хост и на http (приемка PR 461, Д1). Ответ 3xx становится ошибкой без повтора."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "переадресация запрещена", headers, fp)


OPENER = urllib.request.build_opener(_NoRedirect)


class PaidBodyError(Exception):
    """Статус 200 получен, тело не дочитано (обрыв, сброс, таймаут): вызов оплачен, повтор оплатил бы второй."""


@dataclass
class Topic:
    slug: str
    query: str
    intent: str
    asset: str
    decision: str
    closest: str
    demand: str
    ymyl: str
    date: dt.date | None = None
    line: int = 0


@dataclass
class Router:
    """Вызовы routerai.ru (OpenAI-формат) с потолком запросов и журналом всех попыток."""
    key: str
    max_requests: int
    transport: object = None  # (method, path, payload) -> dict; в тестах подменяется
    requests: int = 0
    attempts: list = field(default_factory=list)
    sleep: object = None  # пауза перед повтором; None = time.sleep (в тестах подменяется)
    base: str = BASE
    deadline: float = 0.0  # time.monotonic(), после которого новые вызовы не начинаются; 0 = без срока

    def _timeout(self) -> float:
        if not self.deadline:
            return CALL_TIMEOUT
        left = self.deadline - time.monotonic()
        if left < 30:
            raise GenError("срок запуска исчерпан, новые вызовы модели не начинаются")
        return min(CALL_TIMEOUT, left)

    def _http(self, method, path, payload):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(payload).encode() if payload is not None else None,
                                     headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"})
        with OPENER.open(req, timeout=self._timeout()) as r:
            try:
                raw = r.read()
            except (OSError, http.client.HTTPException) as e:  # после заголовков ответа 200: обрыв, сброс, таймаут
                raise PaidBodyError(type(e).__name__) from None
        return json.loads(raw)

    def models(self) -> list:
        resp = (self.transport or self._http)("GET", "/models", None)
        data = resp.get("data", []) if isinstance(resp, dict) else resp
        return [m for m in data if isinstance(m, dict) and isinstance(m.get("id"), str)]

    def chat(self, payload: dict, topic: str) -> dict:
        send = self.transport or self._http
        for attempt in range(REQUESTS_PER_ARTICLE):
            if self.requests >= self.max_requests:
                raise GenError(f"потолок запросов {self.max_requests} за запуск исчерпан")
            self._timeout()  # срок проверяется до вызова: начатый вызов оплачивается
            self.requests += 1
            t0 = time.time()
            try:
                resp = send("POST", "/chat/completions", payload)
                self._log(payload, topic, "ok", resp, t0)
                return resp
            except urllib.error.HTTPError as e:
                self._log(payload, topic, f"http_{e.code}", None, t0)
                if e.code in RETRY_CODES and attempt + 1 < REQUESTS_PER_ARTICLE:
                    (self.sleep or time.sleep)(5)
                    continue
                raise GenError(f"HTTP {e.code} от роутера") from None
            except (ValueError, PaidBodyError, http.client.IncompleteRead):  # ответ 200 пришел, но не JSON или тело оборвано (IncompleteRead): он оплачен, повтор оплатил бы второй (З3)
                self._log(payload, topic, "bad_json", None, t0)
                raise GenError("ответ роутера не JSON") from None
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
                self._log(payload, topic, type(e).__name__, None, t0)
                if attempt + 1 < REQUESTS_PER_ARTICLE:
                    (self.sleep or time.sleep)(5)
                    continue
                raise GenError(f"сбой вызова роутера: {type(e).__name__}") from None
        raise GenError("вызов роутера не удался")

    def _log(self, payload, topic, outcome, resp, t0):
        self.attempts.append({"n": len(self.attempts) + 1, "stage": "author", "topic": topic, "model": payload.get("model"),
                              "outcome": outcome, "usage": usage_of(resp), "seconds": round(time.time() - t0, 1),
                              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})


def usage_of(resp):
    """Подтвержденный расход из ответа роутера или None. Неполный usage не дополняется нулем (как pilot/run_pilot.py)."""
    u = resp.get("usage") if isinstance(resp, dict) else None
    if not isinstance(u, dict):
        return None
    p, c = u.get("prompt_tokens"), u.get("completion_tokens")
    ok = lambda x: isinstance(x, int) and not isinstance(x, bool) and x >= 0  # noqa: E731
    return {"prompt_tokens": p, "completion_tokens": c} if ok(p) and ok(c) else None


def find_price(entry: dict) -> dict:
    p = entry.get("pricing") or entry.get("price") or {}

    def num(*names):
        for n in names:
            for src in (p, entry):
                if isinstance(src, dict) and isinstance(src.get(n), (int, float, str)) and not isinstance(src.get(n), bool):
                    try:
                        return float(src[n])
                    except ValueError:
                        pass
        return None
    return {"in": num("prompt", "input", "input_price", "prompt_price"),
            "out": num("completion", "output", "output_price", "completion_price")}


def attempt_cost(att: dict, price: dict | None, unit: str):
    u = att.get("usage")
    if u is None or price is None or unit not in ("per_token", "per_1m") or price.get("in") is None or price.get("out") is None:
        return None
    return (u["prompt_tokens"] * price["in"] + u["completion_tokens"] * price["out"]) / (1 if unit == "per_token" else 1e6)


def sum_known(costs):
    """Сумма цен; если хотя бы одна неизвестна, итог «нет данных» (None), а не частичная сумма."""
    return None if (not costs or any(c is None for c in costs)) else sum(costs)


def pick_model(models: list, wanted: str) -> dict:
    by_id = {m["id"]: m for m in models}
    allowed = lambda i: re.search(FAMILY, i, re.I) and not re.search(SKIP_MODELS, i, re.I)  # noqa: E731
    if wanted:  # только другая версия той же модели (решение 49): цена и качество другой модели не согласованы
        if not allowed(wanted):
            raise GenError("разрешены только модели Gemini Flash (решение 49)")
        if wanted not in by_id:
            raise GenError("модели с таким id нет в /v1/models роутера")
        return by_id[wanted]
    cand = [i for i in by_id if allowed(i)]
    if not cand:
        raise GenError("в /v1/models нет модели семейства Gemini Flash")
    key = lambda s: [int(x) for x in re.findall(r"\d+", s) if len(x) < 4]  # noqa: E731
    return by_id[sorted(cand, key=key)[-1]]


def today_moscow() -> dt.date:
    return dt.datetime.now(MOSCOW).date()


def client_dir(repo: Path, client: str) -> Path:
    if not CLIENT_RE.fullmatch(client):
        raise GenError("имя клиента: латиница в нижнем регистре, цифры и дефис (slug клиента из кабинета)")
    content = repo / "content"
    cdir = content / client
    if content.is_symlink() or cdir.is_symlink() or not cdir.is_dir():
        raise GenError(f"нет каталога content/{client}")
    return cdir


def load_plan(cdir: Path) -> tuple[list[Topic], list[str]]:
    """Темы плана с полной карточкой и замечания по строкам. Ошибка формата в строке с карточкой останавливает
    запуск до вызова модели: деньги не тратятся на тему, которую CI все равно заблокирует."""
    plan = cdir / "plan.tsv"
    if plan.is_symlink() or not plan.is_file():
        raise GenError(f"нет плана тем content/{cdir.name}/plan.tsv")
    topics, notes, errors, seen = [], [], [], set()
    for n, line in enumerate(plan.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split("\t")]
        if len(parts) < len(PLAN_COLS):
            notes.append(f"строка {n}: тема без карточки (нужно {len(PLAN_COLS)} колонок), в генерацию не идет")
            continue
        t = Topic(*parts[:len(PLAN_COLS)], line=n)
        bad = []
        if not SLUG_RE.fullmatch(t.slug) or len(t.slug) > MAX_SLUG:
            bad.append("slug: латиница в нижнем регистре, цифры и дефисы")
        if t.slug in seen:
            bad.append("slug повторяется в плане")
        if not t.query:
            bad.append("пустой primary_query")
        if t.intent not in ca.INTENTS:
            bad.append("intent: " + ", ".join(sorted(ca.INTENTS)))
        if len(t.asset) < 10:
            bad.append("asset не описан (нет актива: обновление или отказ, не новая статья)")
        if t.decision != "новая" and not re.fullmatch(r"обновление\s+\S+", t.decision):
            bad.append("decision: «новая» или «обновление <slug или URL>»")
        if not t.closest:
            bad.append("closest: своя страница или «нет»")
        if t.demand != "нет данных" and not DEMAND_RE.fullmatch(t.demand):
            bad.append("demand: «<число>, Вордстат, <регион>, <период>, ДД.ММ.ГГГГ» или «нет данных»")
        if t.ymyl not in ca.YMYL:
            bad.append("ymyl: " + ", ".join(sorted(ca.YMYL)))
        if len(parts) > len(PLAN_COLS) and parts[len(PLAN_COLS)]:
            try:
                t.date = dt.date.fromisoformat(parts[len(PLAN_COLS)])
            except ValueError:
                bad.append("date: ГГГГ-ММ-ДД")
        if any(re.search(r"[\x00-\x1f\x7f<>\"]", v) for v in parts):
            bad.append("управляющие символы, кавычки или < > в полях")
        seen.add(t.slug)
        if bad:
            errors.append(f"строка {n} ({t.slug}): " + "; ".join(bad))
        else:
            topics.append(t)
    if errors:
        raise GenError("план тем с ошибками, модель не вызывалась:\n" + "\n".join(errors))
    return topics, notes


def read_brief(cdir: Path) -> tuple[str, str]:
    """Текст для модели (бриф и файлы цен) и brief_sha (первые 12 знаков sha256 файла brief-public.md)."""
    brief = cdir / "brief-public.md"
    if brief.is_symlink() or not brief.is_file():
        raise GenError("нет облачного брифа brief-public.md: статья без фактов не пишется")
    raw = brief.read_bytes()
    text = raw.decode("utf-8")
    if not text.strip():
        raise GenError("облачный бриф пуст")
    for p in sorted(cdir.glob("prices*")):
        if p.is_file() and not p.is_symlink():
            text += "\n\n" + p.read_text(encoding="utf-8")
    return text, hashlib.sha256(raw).hexdigest()[:12]


def existing_articles(cdir: Path) -> tuple[set, dict]:
    """slug всех статей клиента и число статей по датам (для предела в день)."""
    findings: list = []
    c = ca.load_client(cdir, findings)
    slugs = {ca.article_slug(a) for a in c.articles} | {a.path.stem for a in c.articles}
    per_day: dict = {}
    for a in c.articles:
        try:
            d = dt.date.fromisoformat(a.meta.get("date", ""))
        except ValueError:
            continue
        per_day[d] = per_day.get(d, 0) + 1
    return slugs, per_day


def assign_date(topic: Topic, start: dt.date, per_day: dict, limit: int) -> dt.date:
    """Дата публикации темы. Дата из плана не раньше --start (окно согласования) и в пределах статей в день (З1)."""
    if topic.date:
        if topic.date < start:
            raise GenError(f"тема {topic.slug}: дата {topic.date} раньше {start}, клиент не успеет согласовать")
        if per_day.get(topic.date, 0) >= limit:
            raise GenError(f"тема {topic.slug}: на {topic.date} уже {limit} статьи клиента (предел в день)")
        d = topic.date
    else:
        d = start
        while per_day.get(d, 0) >= limit:
            d += dt.timedelta(days=1)
    per_day[d] = per_day.get(d, 0) + 1
    return d


def next_path(cdir: Path, day: dt.date, slug: str) -> Path:
    month = cdir / day.strftime("%Y-%m")
    nums = [int(m.group(1)) for p in (month.glob("*.md") if month.is_dir() else []) if (m := re.match(r"(\d+)-", p.name))]
    return month / f"{(max(nums) + 1 if nums else 1):02d}-{slug}.md"


def writer_messages(brief: str, t: Topic, title_min: int, title_max: int, desc_max: int) -> list:
    system = ("Ты автор статей для сайта компании. Пиши по-русски, строго по брифу. Факты, числа и цены только из брифа; "
              "чего нет в брифе, того не пиши, нет данных, значит так и напиши. Не выдумывай кейсы, отзывы, цитаты, "
              "экспертов, статистику и клиентов. Без личных имен, без обещаний позиций, трафика и попадания в ответы "
              "нейросетей. Не используй букву ё. Формат ответа строго такой: первая строка '# Заголовок' "
              f"({title_min}-{title_max} символов, основной запрос в начале); вторая строка 'Описание: ...' "
              f"(до {desc_max} символов, без кавычек); затем текст статьи в Markdown: введение, разделы с "
              "подзаголовками '## ', актив статьи (таблица, расчет, шаблон или чек-лист), вывод. 700-1000 слов. "
              "Других заголовков первого уровня нет.")
    user = (f"БРИФ КОМПАНИИ:\n{brief}\n\nОсновной запрос: {t.query}\nНамерение читателя: {t.intent}\n"
            f"Актив статьи (чего нет в выдаче): {t.asset}\n"
            + (f"Это обновление существующей страницы: {t.decision.split(None, 1)[1]}\n" if t.decision != "новая" else "")
            + "Напиши статью.")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def clean_line(s: str) -> str:
    s = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", s)  # как BAD_CHARS check_articles (З8)
    s = re.sub(r"\s+", " ", s).strip().strip("*_ ").strip()
    s = s.replace("ё", "е").replace("Ё", "Е")
    s = re.sub(r"[<>]", "", s)
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    return s


def parse_answer(text: str) -> tuple[str, str, str]:
    """Заголовок, описание и тело из ответа модели. Не по формату: GenError (статья не пишется)."""
    text = text.replace("\r\n", "\n").strip()
    fence = re.fullmatch(r"```[a-zA-Z]*\n(.*)\n```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    lines = text.split("\n")
    i = next((k for k, ln in enumerate(lines) if ln.strip()), None)
    if i is None or not re.match(r"#\s+\S", lines[i].strip()):
        raise GenError("ответ модели не по формату: нет первой строки '# Заголовок'")
    title = clean_line(lines[i].strip()[1:])
    j = next((k for k in range(i + 1, len(lines)) if lines[k].strip()), None)
    m = re.match(r"\s*\**\s*описание\s*\**\s*:\s*(.+)$", lines[j], re.I) if j is not None else None
    if not m:
        raise GenError("ответ модели не по формату: нет строки 'Описание: ...'")
    description = clean_line(m.group(1))
    body = "\n".join(lines[j + 1:]).strip()
    body = re.sub(r"^#(\s)", r"##\1", body, flags=re.M)  # заголовок первого уровня берется из front matter
    body = body.replace("ё", "е").replace("Ё", "Е")
    body = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f  \r]", "", body)
    if not title or not description or len(body) < 200:
        raise GenError("ответ модели не по формату: пустой заголовок, описание или текст")
    return title, description, body + "\n"


def render(t: Topic, title: str, description: str, body: str, day: dt.date, brief_sha: str) -> str:
    meta = [("title", f'"{title}"'), ("description", f'"{description}"'), ("date", day.isoformat()), ("status", "published"),
            ("primary_query", t.query), ("intent", t.intent), ("asset", t.asset), ("decision", t.decision),
            ("closest", t.closest), ("demand", t.demand), ("brief_sha", brief_sha), ("ymyl", t.ymyl)]
    return "---\n" + "\n".join(f"{k}: {v}" for k, v in meta) + "\n---\n" + body


def money(v) -> str:
    return "нет данных" if v is None else f"{v:.4f}"


def run(repo: Path, client: str, max_articles: int, model: str, cfg_path: Path | None, out: Path, router: Router,
        start: dt.date | None = None, per_day_limit: int = 2, today: dt.date | None = None,
        price_unit: str = "") -> dict:
    today = today or today_moscow()
    start = start or today + dt.timedelta(days=7)
    if start <= today:
        raise GenError("--start должен быть позже сегодняшнего дня")
    cfg = ca.load_config(cfg_path) if cfg_path else ca.load_config(repo / "content" / "quality.toml")
    cdir = client_dir(repo, client)
    brief, brief_sha = read_brief(cdir)
    topics, notes = load_plan(cdir)
    have, per_day = existing_articles(cdir)
    role = ca.specialist_in_dir(cdir)
    todo = []
    for t in topics:
        if t.slug in have:
            continue
        if t.ymyl != "нет" and role is None:  # CI заблокировал бы статью (ymyl-specialist): оплачивать ее незачем
            notes.append(f"{t.slug}: ymyl «{t.ymyl}», в {client}/brief-public.md нет строки «Специалист: <роль>»; "
                         "тема пропущена до вызова модели, добавьте роль в бриф и выгрузите его заново "
                         "(docs/CONTENT-QUALITY.md, раздел 4, пункт 7)")
            continue
        todo.append(t)
    todo = todo[:max_articles]
    result = {"client": client, "brief_sha": brief_sha, "model": None, "price_unit": price_unit or None, "notes": notes,
              "articles": [], "failed": [], "findings": []}
    if not todo:
        return result
    days = {t.slug: assign_date(t, start, per_day, per_day_limit) for t in todo}  # до вызова модели (З1)
    chosen = pick_model(router.models(), model)
    price = find_price(chosen)
    result["model"] = chosen["id"]
    result["price_snapshot"] = {**price, "unit": price_unit or None, "date": today.isoformat()}
    created = []
    for t in todo:
        first = len(router.attempts)
        day = days[t.slug]
        payload = {"model": chosen["id"], "temperature": 0.5, "max_tokens": MAX_TOKENS,
                   "messages": writer_messages(brief, t, cfg["title"]["min"], cfg["title"]["max"], cfg["description"]["max"])}
        try:
            resp = router.chat(payload, t.slug)
            try:
                choice = resp["choices"][0]
                answer, finish = choice["message"]["content"], choice.get("finish_reason")
            except (KeyError, IndexError, TypeError, AttributeError):
                raise GenError("в ответе роутера нет текста") from None
            if finish != "stop":  # обрыв по длине, фильтр или неизвестная причина: текст неполный (Д2)
                raise GenError(f"ответ модели не завершен (finish_reason: {str(finish)[:20]})")
            title, description, body = parse_answer(answer if isinstance(answer, str) else "")
            path = next_path(cdir, day, t.slug)
            path.parent.mkdir(exist_ok=True)
            try:
                with open(path, "x", encoding="utf-8", newline="\n") as fh:  # существующий файл не перезаписывается
                    fh.write(render(t, title, description, body, day, brief_sha))
            except FileExistsError:
                raise GenError("файл статьи уже есть, не перезаписан") from None
        except GenError as e:
            per_day[day] -= 1
            cost = sum_known([attempt_cost(a, price, price_unit) for a in router.attempts[first:]])
            result["failed"].append({"slug": t.slug, "reason": str(e), "cost": cost, "attempts": len(router.attempts) - first})
            if "потолок" in str(e) or "срок" in str(e):
                break
            continue
        rel = path.relative_to(repo).as_posix()
        created.append(rel)
        u = usage_of(resp)
        result["articles"].append({"slug": t.slug, "file": rel, "date": day.isoformat(), "title": title,
                                   "attempts": len(router.attempts) - first,
                                   "prompt_tokens": u["prompt_tokens"] if u else None,
                                   "completion_tokens": u["completion_tokens"] if u else None,
                                   "cost": sum_known([attempt_cost(a, price, price_unit) for a in router.attempts[first:]])})
    if created:
        findings = ca.run(repo / "content", set(created), today, cfg, repo)
        result["findings"] = [{"level": f.level, "file": f.file, "code": f.code, "message": f.message} for f in findings]
    result["files"] = created
    return result


def report(res: dict) -> str:
    total = sum_known([a["cost"] for a in res["articles"]] + [f["cost"] for f in res["failed"]])
    lines = [f"# Генерация статей: клиент {res['client']}", "",
             f"Модель: {res['model'] or 'не вызывалась'}; brief_sha: {res['brief_sha']}; единица цены: "
             f"{res.get('price_unit') or 'не подтверждена (цена: нет данных)'}", ""]
    if res["articles"]:
        lines += ["| Тема | Файл | Дата | Попыток | Токены (вход/выход) | Цена |", "|---|---|---|---|---|---|"]
        for a in res["articles"]:
            tok = "нет данных" if a["prompt_tokens"] is None else f"{a['prompt_tokens']}/{a['completion_tokens']}"
            lines.append(f"| {a['slug']} | `{a['file']}` | {a['date']} | {a['attempts']} | {tok} | {money(a['cost'])} |")
    else:
        lines.append("Новых статей нет.")
    for f in res["failed"]:
        lines.append(f"- Не написана тема {f['slug']}: {f['reason']} (попыток {f['attempts']}, цена {money(f['cost'])})")
    lines += ["", f"Цена запуска (все попытки, в том числе брак): {money(total)}"]
    accepted = len(res["articles"])
    lines.append(f"Цена статьи в среднем: {money(total / accepted) if total is not None and accepted else 'нет данных'}"
                 " (принятой станет после проверки в PR)")
    if res["notes"]:
        lines += ["", "## План тем"] + [f"- {n}" for n in res["notes"]]
    errs = [f for f in res["findings"] if f["level"] == "error"]
    revs = [f for f in res["findings"] if f["level"] == "review"]
    lines += ["", f"## Проверка статей: блокирующих {len(errs)}, проверяющему {len(revs)}"]
    lines += [f"- `{f['file']}` [{f['code']}] {'БЛОК: ' if f['level'] == 'error' else ''}{f['message']}" for f in errs + revs]
    lines += ["", "Дальше: проверяющий отвечает по списку («из брифа», «есть источник», «удалить»), правит или отклоняет; "
              "после слияния статьи доставляются на сервер и ждут согласования клиента в кабинете."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True, help="корень репозитория содержимого (в нем content/<клиент>/)")
    ap.add_argument("--client", required=True, help="slug клиента: имя каталога content/<slug>/, как в кабинете")
    ap.add_argument("--max-articles", type=int, default=1, help=f"статей за запуск, 1-{MAX_ARTICLES}")
    ap.add_argument("--model", default="", help="id модели в /v1/models; пусто: новейшая Gemini Flash (решение 49)")
    ap.add_argument("--config", help="пороги (по умолчанию <repo>/content/quality.toml)")
    ap.add_argument("--start", help="первая дата публикации ГГГГ-ММ-ДД (по умолчанию через 7 дней по Москве)")
    ap.add_argument("--per-day", type=int, default=2, help="не больше статей клиента в день (CONTENT-QUALITY.md, 7)")
    ap.add_argument("--out", default="gen-out", help="каталог отчета")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    key = os.environ.get("AI_KEY", "")
    router = Router(key=key, max_requests=max(0, min(args.max_articles, MAX_ARTICLES)) * REQUESTS_PER_ARTICLE,
                    deadline=time.monotonic() + DEADLINE)
    code = 1
    try:
        if not 1 <= args.max_articles <= MAX_ARTICLES:
            raise GenError(f"--max-articles от 1 до {MAX_ARTICLES}")
        if not 1 <= args.per_day <= 2:
            raise GenError("--per-day 1 или 2")
        if args.config and not Path(args.config).is_file():
            raise GenError("нет файла порогов --config")
        if not key:
            raise GenError("не задан AI_KEY (секрет router_ai_ru)")
        if not router.base.startswith("https://"):
            raise GenError("адрес роутера только https")
        start = dt.date.fromisoformat(args.start) if args.start else None
        res = run(Path(args.repo).resolve(), args.client, args.max_articles, args.model,
                  Path(args.config) if args.config else None, out, router, start=start, per_day_limit=args.per_day,
                  price_unit=os.environ.get("PRICE_UNIT", ""))
        text = report(res)
        (out / "report.md").write_text(text, encoding="utf-8")
        (out / "files.txt").write_text("".join(f + "\n" for f in res.get("files", [])), encoding="utf-8")
        print(text)
        code = 0 if res["articles"] or not res["failed"] else 1
    except (GenError, ValueError, UnicodeDecodeError) as e:
        msg = str(e).replace(key, "***") if key else str(e)
        (out / "report.md").write_text(f"# Генерация статей: остановка\n\n{msg}\n", encoding="utf-8")
        (out / "files.txt").write_text("", encoding="utf-8")
        print(f"Остановка: {msg}", file=sys.stderr)
    finally:
        (out / "attempts.json").write_text(json.dumps(router.attempts, ensure_ascii=False, indent=1), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
