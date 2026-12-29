"""Выводы из замеров нейросетей для команды: разрыв с конкурентами, цитируемые источники, честное сравнение периодов,
порядок первого упоминания (Issue #972, пакет П3 направления OpenSEO #962, docs/research/openseo/03-ai-visibility.md,
раздел 4; docs/AI-INSIGHTS.md). Идеи сверены с every-app/open-seo (MIT, коммит 90ec204): код свой, дословного
переноса нет, запись в THIRD_PARTY_NOTICES.md не нужна.

Только чтение уже записанных замеров (`ai_probe_answer`): сети, моделей и новых расходов нет. Что выдает модуль:
- `gaps`: вопросы, на которые система назвала конкурента из списка панели, а клиента нет (название, домен и ссылка на
  сайт клиента не найдены в полном ответе). Оборванные и пустые ответы отсутствием не считаются. Это наблюдение
  («в этом ответе названы они, а не вы»), а не доказанная причина и не «доля голоса»;
- `sources`: какие сайты цитируют ответы (поле источников), класс `own` / `competitor` / `other` по регистрируемому
  домену (у порталов карты, услуги и маркет отдельно: `PLACES`), число разных ответов и вопросов, разрез по системам,
  до 20 примеров адреса без `#`, `utm_*`, `gclid`, `fbclid`, `msclkid`;
- `compare_periods`: сравнение двух окон по ячейкам (вопрос, версия панели) одной системы; изменение выдается только
  при статусе `comparable`, иначе статус и причина (`incomplete`, `scope_changed`, `no_previous`, `no_data`);
- `order_observation`: в ответах, где названы и клиент, и конкуренты, кто назван раньше в тексте. Это порядок в одном
  тексте, не позиция и не рейтинг.

Что считается: замеры одного режима (`live` по умолчанию; `fake` это поддельные проверки, в ответе они помечены
`demo`), вопросы `general` (в `branded` вопрос про саму компанию, разрыв там не про выбор), утвержденная панель
клиента, закрытые замеры `done` и `limit` (оборванный лимитом замер дает ответы, которые он успел получить).
Окно: последний закрытый замер каждой системы (без `days`) либо замеры, окончившиеся за `days` суток (день по
Москве). Порог покрытия один и тот же, что у вывода по замеру: `ai_probe_store.MIN_SHARE`, он подписан в выдаче.
"""
import math
from collections import Counter, defaultdict
from datetime import date, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import ai_answer as aa
from echo_api import ai_panel_service as svc
from echo_api import ai_probe_store as st
from echo_api import domain_names as dn
from echo_api.ai_providers import SYSTEM_RE
from echo_api.ai_results import measured_on
from echo_api.models import AiPanel, AiProbeAnswer, AiProbeRun

# закрытые замеры; `failed` (в том числе «имя модели неизвестно») в выдачу не входит, а замер без полных ответов
# отбрасывается в `_scope`: он прежний замер не заслоняет
CLOSED = ("done", "limit")
MODES = ("live", "fake")
MAX_DAYS = 365
EXAMPLES = 20  # адресов-примеров на источник
MAX_DOMAINS = 50  # источников в выдаче (всего считается и отдается `total_domains`)
OWN, COMPETITOR, OTHER, UNKNOWN = "own", "competitor", "other", "unknown"
# разделы портала это разные места, а зеркала одно: иначе счет всего yandex.ru выглядит как счет Яндекс Карт
PLACES = {
    "yandex.ru/maps": "yandex.ru/maps", "yandex.ru/profile": "yandex.ru/maps", "maps.yandex.ru": "yandex.ru/maps",
    "yandex.com/maps": "yandex.ru/maps", "yandex.com": "yandex.ru", "market.yandex.ru": "market.yandex.ru",
    "yandex.ru/uslugi": "uslugi.yandex.ru", "uslugi.yandex.ru": "uslugi.yandex.ru",
    "google.com/maps": "google.com/maps", "google.ru/maps": "google.com/maps", "maps.google.com": "google.com/maps",
    "google.ru": "google.com", "2gis.com": "2gis.ru", "vk.ru": "vk.com", "youtu.be": "youtube.com",
}
_RANK = {OWN: 0, COMPETITOR: 1, OTHER: 2, UNKNOWN: 3}
_TRACKING = ("gclid", "fbclid", "msclkid")
OBSERVATION = ("Наблюдение по ответам нейросетей на контрольные вопросы: это не доказанная причина, не позиция и не "
               "доля голоса.")


class InsightError(Exception):
    """Код ошибки запроса (латиницей, для API)."""

    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


# --- выбор замеров ------------------------------------------------------------------------------------------------

def _check(mode, days) -> None:
    if mode not in MODES:
        raise InsightError("bad_mode")
    if days is not None and (not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS):
        raise InsightError("bad_days")


def _day(run: AiProbeRun) -> date:
    """День замера: окончание по Москве, без окончания плановая дата (как `ai_results.measured_on`)."""
    return st.moscow_day(run.finished_at) if run.finished_at else run.planned_for


def _order(run: AiProbeRun) -> tuple:
    return (run.planned_for, run.finished_at.timestamp() if run.finished_at else 0.0, run.created_at.timestamp(),
            str(run.id))


def _scope(db: Session, client_id, mode: str, days, today: date):
    """(утвержденная панель, замеры окна). Нет панели: (None, [])."""
    panel = svc.approved(db, client_id)
    if panel is None:
        return None, []
    runs = sorted(db.scalars(select(AiProbeRun).where(
        AiProbeRun.client_id == client_id, AiProbeRun.mode == mode, AiProbeRun.panel_id == panel.id,
        AiProbeRun.status.in_(CLOSED))), key=_order)
    if runs:  # замер без единого полного ответа (лимит кончился до первого вопроса) прежний замер не заслоняет
        with_answers = set(db.scalars(select(AiProbeAnswer.run_id).where(
            AiProbeAnswer.run_id.in_([r.id for r in runs]), AiProbeAnswer.status == "ok").distinct()))
        runs = [r for r in runs if r.id in with_answers]
    if days is None:
        last: dict = {}
        for run in runs:
            last[(run.system, run.kind)] = run  # по возрастанию: остается последний
        return panel, sorted(last.values(), key=lambda r: (r.system, r.kind))
    since = today - timedelta(days=days)
    return panel, [r for r in runs if since < _day(r) <= today]


def _general_keys(db: Session, panel: AiPanel) -> dict:
    """Ключ -> текст вопроса `general` утвержденной панели."""
    return {q.question_key: q.text for q in svc.questions_of(db, panel.id) if q.kind == "general"}


def _answers(db: Session, runs, keys) -> list[AiProbeAnswer]:
    if not runs:
        return []
    return list(db.scalars(select(AiProbeAnswer).where(
        AiProbeAnswer.run_id.in_([r.id for r in runs]), AiProbeAnswer.question_key.in_(list(keys)))))


def _head(mode: str, panel, days, runs) -> dict:
    return {"mode": mode, "demo": mode == "fake", "panel_version": panel.version if panel else None,
            "scope": "latest" if days is None else "days", "days": days, "note": OBSERVATION,
            "runs": [{"system": r.system, "kind": r.kind, "measured_on": measured_on(r), "status": r.status}
                     for r in runs]}


# --- разрыв «конкурент назван, клиента нет» ------------------------------------------------------------------------

def is_gap(a: AiProbeAnswer) -> bool:
    """Полный ответ, в котором нет ни названия клиента, ни его домена, ни ссылки на его сайт, но назван конкурент
    из списка панели (по названию, домену или ссылке). `None` («нет данных», оборванный или пустой ответ) разрывом
    не считается: отсутствие в таком тексте ничего не доказывает."""
    return (a.status == "ok" and a.brand_mentioned is False and a.domain_mentioned is False
            and a.site_linked is False and bool(a.competitors))


def gaps(db: Session, client_id, *, mode: str = "live", days: int | None = None, today: date | None = None) -> dict:
    """Разрыв по вопросам панели. Строка `items`: вопрос, система и вид, сколько полных ответов и в скольких из них
    разрыв (`gap_runs` из `ok_runs`), дата последнего разрыва, назван ли разрыв в последнем замере, конкуренты со
    счетом замеров. Вопросы без разрыва в выдачу не входят. `not_counted`: ответы без данных, в разрыв не вошли.
    `competitors_listed`: сколько конкурентов в списке панели; при нуле пустой `items` значит «сравнить не с кем»."""
    _check(mode, days)
    panel, runs = _scope(db, client_id, mode, days, today or st.moscow_day())
    out = _head(mode, panel, days, runs)
    out.update({"items": [], "ok_answers": 0, "gap_answers": 0, "not_counted": 0, "competitors_listed": 0})
    if panel is None:
        return out
    out["competitors_listed"] = len(svc.aliases_of(db, panel.id)["competitors"])
    questions = _general_keys(db, panel)
    by_run = {r.id: r for r in runs}
    cells: dict = {}
    for a in _answers(db, runs, questions):
        run = by_run[a.run_id]
        if a.status != "ok":
            out["not_counted"] += 1
            continue
        out["ok_answers"] += 1
        cell = cells.setdefault((a.question_key, run.system, run.kind), {"ok": 0, "gap": 0, "last": None,
                                                                          "latest": False, "comp": {}})
        cell["ok"] += 1
        if is_gap(a):
            out["gap_answers"] += 1
            cell["gap"] += 1
            when = (_day(run), _order(run))
            if cell["last"] is None or when > cell["last"][0]:
                cell["last"] = (when, measured_on(run), [c for c in a.competitors if isinstance(c, dict)])
            for c in a.competitors:
                if isinstance(c, dict) and isinstance(c.get("label"), str):
                    row = cell["comp"].setdefault(c["label"], {"runs": 0, "via": set()})
                    row["runs"] += 1
                    row["via"].update(v for v in c.get("via") or [] if isinstance(v, str))
    latest_id: dict = {}
    for r in sorted(runs, key=_order):
        latest_id[(r.system, r.kind)] = r.id  # по возрастанию: остается последний замер системы
    for a in _answers(db, [r for r in runs if latest_id[(r.system, r.kind)] == r.id], questions):
        if is_gap(a):
            run = by_run[a.run_id]
            cells[(a.question_key, run.system, run.kind)]["latest"] = True
    for (key, system, kind), c in sorted(cells.items()):
        if not c["gap"]:
            continue
        out["items"].append({
            "question_key": key, "question": questions[key], "system": system, "kind": kind,
            "ok_runs": c["ok"], "gap_runs": c["gap"], "last_gap_on": c["last"][1], "gap_in_latest_run": c["latest"],
            "competitors": [{"label": label, "runs": row["runs"], "via": sorted(row["via"])}
                            for label, row in sorted(c["comp"].items(), key=lambda kv: (-kv[1]["runs"], kv[0]))]})
    return out


# --- цитируемые источники -----------------------------------------------------------------------------------------

def clean_source_url(url) -> str | None:
    """Адрес источника без `#...` и меток отслеживания (`utm_*`, `gclid`, `fbclid`, `msclkid`); хост в нижнем
    регистре, без `www.`. Не http(s), IP, localhost, мусор: None. Адрес без схемы читается как http."""
    host = aa.host_of(url)
    if host is None:
        return None
    s = url.strip()
    if "://" not in s:
        s = "http://" + s
    try:
        parts = urlsplit(s)
        port = parts.port  # плохой порт (`:99999`, `:abc`) поднимает ValueError: такой адрес не источник
    except ValueError:
        return None
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in _TRACKING]
    netloc = host + (":%d" % port if port and port not in (80, 443) else "")
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", urlencode(query), ""))


def _place(host: str, url: str) -> str:
    """Источник для счета: раздел портала из `PLACES`, иначе регистрируемый домен."""
    domain = dn.registrable_domain(host)
    section = "%s/%s" % (host, urlsplit(url).path.split("/")[1])
    return PLACES.get(section) or PLACES.get(host) or PLACES.get(domain, domain)


def _classes(a: AiProbeAnswer) -> dict:
    """Хост -> (класс, метка конкурента) по ссылкам, разобранным при записи ответа по тогдашним вариантам панели."""
    out = {}
    for row in a.links or []:
        if isinstance(row, dict) and isinstance(row.get("host"), str):
            cls = {aa.CLIENT: OWN, aa.COMPETITOR: COMPETITOR, aa.OTHER: OTHER}.get(row.get("class"), UNKNOWN)
            out.setdefault(row["host"], (cls, row.get("competitor")))
    return out


def sources(db: Session, client_id, *, mode: str = "live", days: int | None = None, today: date | None = None,
            limit: int = MAX_DOMAINS) -> dict:
    """Сводка источников из полных ответов (`ok`) на вопросы `general`. Источник это регистрируемый домен или раздел
    портала (`_place`); в ответе он считается один раз, сколько бы страниц ни процитировали. `by_class`: сколько разных
    источников и ответов у класса; `unknown`: класс не определен (адрес не попал в разобранные ссылки ответа)."""
    _check(mode, days)
    panel, runs = _scope(db, client_id, mode, days, today or st.moscow_day())
    out = _head(mode, panel, days, runs)
    out.update({"ok_answers": 0, "ignored_urls": 0, "total_domains": 0, "domains": [],
                "by_class": {c: {"domains": 0, "answers": 0} for c in (OWN, COMPETITOR, OTHER, UNKNOWN)}})
    if panel is None:
        return out
    questions = _general_keys(db, panel)
    by_run = {r.id: r for r in runs}
    groups: dict = {}
    for a in _answers(db, runs, questions):
        if a.status != "ok":
            continue
        out["ok_answers"] += 1
        run, ident, known = by_run[a.run_id], (a.run_id, a.question_key), _classes(a)
        seen_domains, seen_urls = set(), set()
        for raw in a.citations or []:
            url = clean_source_url(raw)
            host = aa.host_of(raw) if url else None
            if url is None or host is None:
                out["ignored_urls"] += 1
                continue
            domain = _place(host, url)
            g = groups.setdefault(domain, {"domain": domain, "class": UNKNOWN, "competitor": None, "answers": set(),
                                           "questions": set(), "systems": defaultdict(set), "urls": Counter()})
            cls, label = known.get(host, (UNKNOWN, None))
            if _RANK[cls] < _RANK[g["class"]]:  # порядок строк из базы не задан: берется известный класс по приоритету
                g["class"], g["competitor"] = cls, label
            if domain not in seen_domains:
                seen_domains.add(domain)
                g["answers"].add(ident)
                g["questions"].add(a.question_key)
                g["systems"][(run.system, run.kind)].add(ident)
            if url not in seen_urls:
                seen_urls.add(url)
                g["urls"][url] += 1
    class_answers = {c: set() for c in out["by_class"]}
    for g in groups.values():  # класс домена окончателен только после всех ответов
        out["by_class"][g["class"]]["domains"] += 1
        class_answers[g["class"]] |= g["answers"]
    for cls, ids in class_answers.items():
        out["by_class"][cls]["answers"] = len(ids)
    out["total_domains"] = len(groups)
    for g in sorted(groups.values(), key=lambda g: (-len(g["answers"]), g["domain"]))[:max(0, int(limit))]:
        row = {"domain": g["domain"], "class": g["class"], "answers": len(g["answers"]),
               "questions": len(g["questions"]),
               "systems": [{"system": s, "kind": k, "answers": len(ids)}
                           for (s, k), ids in sorted(g["systems"].items())],
               "examples": [{"url": u, "answers": n}
                            for u, n in sorted(g["urls"].items(), key=lambda kv: (-kv[1], kv[0]))[:EXAMPLES]]}
        if g["competitor"]:
            row["competitor"] = g["competitor"]
        out["domains"].append(row)
    return out


# --- сравнение периодов -------------------------------------------------------------------------------------------

def _window(runs, start: date, end: date, questions: dict) -> dict:
    """Окно (start, end]: замеры, плановое число ответов (general-вопросы каждого замера), ячейки только из пригодных
    замеров, счет полученных ответов по замерам."""
    sel = [r for r in runs if start < _day(r) <= end]
    return {"runs": sel, "planned": sum(len(questions[r.panel_id]) for r in sel), "cells": {}, "received": 0,
            "usable": 0, "got": Counter(), "cut": set()}


def _share(rows, field_) -> float | None:
    vals = [v[field_] / v["n"] for v in rows if v["n"]]
    return sum(vals) / len(vals) if vals else None


def _need(total: int) -> int:
    """Сколько полных ответов `general` нужно замеру, чтобы по нему был вывод: не меньше `MIN_SHARE`, округление вверх
    (15 вопросов это 12 ответов), как `ai_probe_store.summary`."""
    return math.ceil(st.MIN_SHARE * total - 1e-9)


def compare_periods(db: Session, client_id, system: str, kind: str, *, mode: str = "live", days: int = 30,
                    today: date | None = None) -> dict:
    """Сравнение последних `days` суток с предыдущими `days` для одной системы и вида. Замер без вывода по правилу
    `ai_probe_store.summary` (полных ответов `general` меньше `MIN_SHARE` или есть ответ, оборванный лимитом) в
    сравнение не входит: он считается в `skipped_runs`, а ответы идут в `planned`, `received` и `coverage` как есть.
    Ячейка это
    (версия панели, вопрос `general`) из пригодных замеров окна, в нее идут только полные ответы; доля ячейки =
    (название или домен) / полученные. `mention_level` и `link_level` это среднее долей всех ячеек окна; `*_common` это
    среднее по ячейкам, которые есть в обоих окнах, и только оно дает `delta` (в процентных пунктах, 0,1). Статусы по
    порядку: `no_data` (в текущем окне нет замеров или полных ответов), `no_previous` (в прежнем нет), `incomplete`
    (в одном из окон нет ни одного замера с выводом), `scope_changed` (нет общих ячеек: сменилась панель или набор
    вопросов), иначе `comparable`. `delta` только при `comparable`; уровни показываются, когда данные есть."""
    _check(mode, days)
    if days is None:
        raise InsightError("bad_days")
    if not isinstance(system, str) or not SYSTEM_RE.fullmatch(system) or kind not in ("search", "model"):
        raise InsightError("bad_request")
    end = today or st.moscow_day()
    mid, start = end - timedelta(days=days), end - timedelta(days=2 * days)
    runs = [r for r in db.scalars(select(AiProbeRun).where(
        AiProbeRun.client_id == client_id, AiProbeRun.mode == mode, AiProbeRun.system == system,
        AiProbeRun.kind == kind, AiProbeRun.status == "done")) if start < _day(r) <= end]
    panel_ids = {r.panel_id for r in runs}
    versions = {p.id: p.version for p in db.scalars(select(AiPanel).where(AiPanel.id.in_(panel_ids)))} \
        if panel_ids else {}
    questions = {pid: {q.question_key for q in svc.questions_of(db, pid) if q.kind == "general"} for pid in panel_ids}
    windows = {"previous": _window(runs, start, mid, questions), "current": _window(runs, mid, end, questions)}
    by_run = {r.id: (name, r) for name, w in windows.items() for r in w["runs"]}
    answers = list(db.scalars(select(AiProbeAnswer).where(AiProbeAnswer.run_id.in_(list(by_run))))) if by_run else []
    for a in answers:  # сначала счет по замерам: пригоден ли замер, потом ячейки только из пригодных
        name, run = by_run[a.run_id]
        if a.question_key not in questions[run.panel_id]:
            continue
        w = windows[name]
        if a.status == "ok":
            w["got"][run.id] += 1
            w["received"] += 1
        elif a.status == "limit":
            w["cut"].add(run.id)
    usable = {}
    for name, w in windows.items():
        usable[name] = {r.id for r in w["runs"]
                        if w["got"][r.id] >= _need(len(questions[r.panel_id])) and r.id not in w["cut"]}
        w["usable"] = len(usable[name])
    for a in answers:
        name, run = by_run[a.run_id]
        if run.id not in usable[name] or a.status != "ok" or a.question_key not in questions[run.panel_id]:
            continue
        cell = windows[name]["cells"].setdefault((versions[run.panel_id], a.question_key),
                                                 {"n": 0, "mention": 0, "link": 0})
        cell["n"] += 1
        cell["mention"] += 1 if (a.brand_mentioned or a.domain_mentioned) else 0
        cell["link"] += 1 if a.site_linked else 0
    common = set(windows["current"]["cells"]) & set(windows["previous"]["cells"])
    out = {"system": system, "kind": kind, "mode": mode, "demo": mode == "fake", "days": days,
           "min_share": st.MIN_SHARE, "common_cells": len(common), "note": OBSERVATION, "delta": None}
    for name, w in windows.items():
        planned, got = w["planned"], w["received"]
        rows = list(w["cells"].values())
        both = [w["cells"][k] for k in common]
        lo, hi = (mid, end) if name == "current" else (start, mid)
        out[name] = {"from": (lo + timedelta(days=1)).isoformat(), "to": hi.isoformat(), "runs": len(w["runs"]),
                     "usable_runs": w["usable"], "skipped_runs": len(w["runs"]) - w["usable"],
                     "planned": planned, "received": got, "coverage": round(got / planned, 2) if planned else None,
                     "cells": len(rows),
                     "mention_level": _pp(_share(rows, "mention")), "link_level": _pp(_share(rows, "link")),
                     "mention_level_common": _pp(_share(both, "mention")),
                     "link_level_common": _pp(_share(both, "link"))}
    cur, prev = windows["current"], windows["previous"]
    if not cur["runs"] or not cur["received"]:
        status = "no_data"
    elif not prev["runs"] or not prev["received"]:
        status = "no_previous"
    elif not cur["usable"] or not prev["usable"]:
        status = "incomplete"
    elif not common:
        status = "scope_changed"
    else:
        status = "comparable"
    out["status"] = status
    if status == "comparable":
        out["delta"] = {f: round(out["current"][f + "_level_common"] - out["previous"][f + "_level_common"], 1)
                        for f in ("mention", "link")}
        out["delta_basis"] = "общие ячейки"
    return out


def _pp(value) -> float | None:
    return None if value is None else round(value * 100, 1)


# --- порядок первого упоминания -----------------------------------------------------------------------------------

def order_observation(db: Session, client_id, *, mode: str = "live", days: int | None = None,
                      today: date | None = None) -> dict:
    """Среди полных ответов, где названы и клиент, и конкурент: сколько раз клиент назван в тексте раньше всех и
    сколько раз раньше него назван конкурент (по системам). Порядок в одном тексте, не позиция и не рейтинг; ответы
    без одного из двух в счет не входят."""
    _check(mode, days)
    panel, runs = _scope(db, client_id, mode, days, today or st.moscow_day())
    out = _head(mode, panel, days, runs)
    out["systems"] = []
    if panel is None:
        return out
    by_run = {r.id: r for r in runs}
    rows: dict = {}
    for a in _answers(db, runs, _general_keys(db, panel)):
        if a.status != "ok":
            continue
        who = [x.get("who") for x in a.first_order or [] if isinstance(x, dict)]
        if aa.CLIENT not in who or aa.COMPETITOR not in who:
            continue
        run = by_run[a.run_id]
        row = rows.setdefault((run.system, run.kind), {"both": 0, "client_first": 0, "competitor_first": 0})
        row["both"] += 1
        row["client_first" if who[0] == aa.CLIENT else "competitor_first"] += 1
    out["systems"] = [{"system": s, "kind": k, **row} for (s, k), row in sorted(rows.items())]
    return out
