"""Сборщик скорости сайта клиента по PageSpeed Insights (Issue #38): `python -m echo_api.pagespeed_collect
[--client SLUG] [--force]`. Раз в неделю на клиента; запускается из token_health.main (суточный таймер
echo-token-health, одновременно со сборщиками чисел, в том же общем сроке, решение 124) и отдельно как
модуль. Описание: docs/SEO-INTEGRATIONS.md, раздел «Сбор скорости PageSpeed Insights».
Пороги важности аудитов Lighthouse адаптированы из OpenSEO (MIT):
https://github.com/every-app/open-seo/blob/90ec204eea64ac7ee6347f01ddd50f3c8edbd246/src/server/lib/lighthouseStoredPayload.ts
(по описанию в docs/research/openseo/04-site-audit.md, раздел 4.7; выборка аудитов сверена с этим файлом).

Что собирается. Главная сайта клиента и до MAX_PAGES других страниц (по одной на шаблон адреса, из списка адресов
индекса сайта site_index; нет индекса: только главная), стратегии mobile и desktop. Ключ PageSpeed берется из окружения
(PSI_API_KEY), в базу, журнал и итог не попадает; запрос идет только по IPv4
(по инструкции Issue #38 ключ ограничен IPv4-адресом сервера).
Без ключа сбор не идет: «нет данных» с причиной no_key в итоге запуска, строки не пишутся, ноль не ставится.

Что хранится.
- site_metric, источник speed (одна строка на клиента, читают «Здоровье сайта», срез site_baseline и план сайта): числа
  главной: оценка performance для телефона и компьютера, LCP и CLS (лабораторные, телефон). Нет числа = None;
- site_speed_run: каждый замер (клиент, адрес, стратегия, день): оценка, LCP, CLS, TBT, INP (если ответ его дал),
  полевые
  данные из loadingExperience ответа (отдельный API CrUX не вызывается; нет полевых данных = NULL, «нет данных») и
  провалившиеся аудиты Lighthouse с важностью critical, warning или info (lighthouse_audits). Сырой ответ не хранится.
  Замер с ошибкой пишется строкой status=error с кодом из site_health.ERROR_CODES, числа в ноль не превращаются.
  Страница не открылась у самого Google: код UNREACHABLE.

Правила (решение 78, AGENTS.md «Честность»):
- один прогон клиента и источника за раз: pg_try_advisory_lock на пару клиент и источник; занятая пара пропускается
  (busy), не ждет и не считается сбоем; в site_health.record и record_error передается attempted_at (начало прогона),
  после записи commit;
- пауза: замер (адрес, стратегия) с успешной строкой не старше WEEK_GAP не повторяется, поэтому недособранное (предел
  времени клиента, сбой) добирается на следующих суточных запусках, а лишних вызовов в неделю нет; --force снимает;
- 429 и отказ ключа (400 с кодом ключа, 403) останавливают весь запуск: квота общая на ключ, остальным клиентам тоже
  не дадут; прежние числа остаются с их датой, у текущего клиента пишется ошибка источника;
- у клиента свой предел времени SPEED_CLIENT_LIMIT (Budget из collect_budget): новый вызов после срока не начинается,
  клиент считается в client_timeout, недособранное идет в следующий запуск; это не сбой (failed), потому что 12
  вызовов по 10-40 с штатно могут не уложиться; новый вызов не начинается позже hard_stop - CALL_OVERRUN;
- ответ 200 без оценки performance или с runtimeError Lighthouse это ошибка bad_response, не успешный замер;
- ошибка не заменяет успешный замер того же дня (повтор с --force);
- числа главной в site_metric: последний успешный замер каждой стратегии в пределах свежести источника (14 дней),
  стратегии могут быть с разных дней, fetched_at по самому позднему;
- клиенты на полной ступени остановки (service_hold.FULL) не собираются;
- значения (адреса, числа, ответы) в журнал и итог не пишутся: только счетчики и классы ошибок.
"""
import argparse
import http.client
import json
import logging
import math
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.parse
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import service_hold
from echo_api import site_health as sh
from echo_api.collect_budget import Budget, ClientTimeout
from echo_api.collect_run import wait_db
from echo_api.models import Client, Site, SiteIndex, SiteIndexPage, SiteMetric, SiteSpeedRun, now

log = logging.getLogger("echo_api.pagespeed_collect")

KEY_ENV = "PSI_API_KEY"
ENDPOINT_HOST = "pagespeedonline.googleapis.com"
ENDPOINT_PATH = "/pagespeedonline/v5/runPagespeed"
STRATEGIES = ("mobile", "desktop")
MAX_PAGES = 5  # страниц сайта кроме главной
WEEK_GAP = timedelta(days=6)  # успешный замер не повторяется раньше (сбор раз в неделю, запас на суточный запуск)
RUN_DEADLINE = 25 * 60
# секунд на весь вызов PSI, от соединения до конца тела (_deadline; заголовки
# ответа приходят разом, их предел на одну операцию): прогон Lighthouse обычно 10-40 с, на
# тяжелых страницах дольше; с 60 с главная Лиды два запуска подряд не измерялась (timeout, Issue #38), поэтому 120 с
CALL_TIMEOUT = 120.0
# предел клиента у скорости свой: 12 вызовов по 10-40 с не укладываются в общий CLIENT_LIMIT (4 мин, вызовы до 25 с).
# Не уложились: недособранное идет завтра (пауза считается по каждому адресу и стратегии), это не сбой.
SPEED_CLIENT_LIMIT = 6 * 60
# клиентов меряем одновременно: у клиента до 12 замеров в неделю, на 50 клиентов подряд это почти 3 часа. Работа вся
# на стороне Google, квота ключа по сторонним данным 240 вызовов в минуту, а три потока делают до 18
WORKERS = 3
# вызов, начатый до срока, идет до CALL_TIMEOUT, а collect_budget рассчитан на вызовы до 25 с: новый вызов
# не начинается позже hard_stop минус разница, худший конец службы тот же, что у других сборщиков
CALL_OVERRUN = CALL_TIMEOUT - 25
MAX_BODY = 8 * 1024 * 1024
HISTORY_DAYS = 400  # срок хранения замеров (около года и запас на сравнение «год к году»)
MAX_AUDITS = 40  # провалившихся аудитов в одном замере (по убыванию важности и потерь)
MAX_URL = 2048
LOCK_SOURCE = "speed"
MSK = sh.MSK

# --- пороги важности аудитов Lighthouse (OpenSEO, раздел 4.7) ---
SKIP_MODES = frozenset({"numeric", "notApplicable", "informative", "manual", "error"})  # режимы без оценки провала
# служебные аудиты-диагностики без оценки провала (как у OpenSEO): в список не идут при любой оценке
DIAGNOSTIC_AUDITS = frozenset({
    "largest-contentful-paint-element", "layout-shifts", "diagnostics", "metrics", "network-requests", "network-rtt",
    "network-server-latency", "main-thread-tasks", "screenshot-thumbnails", "final-screenshot", "script-treemap-data",
    "resource-summary"})
SELECT_BELOW = 90  # в список идут аудиты с оценкой (в процентах) меньше этого числа
CRITICAL_MS, CRITICAL_BYTES, CRITICAL_SCORE = 300, 150_000, 50
WARNING_MS, WARNING_BYTES, WARNING_SCORE = 100, 50_000, 90
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
_AUDIT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_KEY_REASONS = frozenset({"API_KEY_INVALID", "API_KEY_EXPIRED", "API_KEY_SERVICE_BLOCKED", "API_KEY_IP_ADDRESS_BLOCKED",
                          "API_KEY_HTTP_REFERRER_BLOCKED", "API_KEY_NOT_FOUND", "PERMISSION_DENIED"})
_REASON = re.compile(r"[A-Z_]{3,60}")
# почему ответ PSI не годится (код bad_response): закрытый список для итога сбора (why_<подробность>), без адресов и
# текстов. Имена Lighthouse: https://github.com/GoogleChrome/lighthouse/blob/main/core/lib/lh-error.js
LH_CODES = frozenset({"NO_FCP", "NO_LCP", "NOT_HTML", "PAGE_HUNG", "DNS_FAILURE", "FAILED_DOCUMENT_REQUEST",
                      "ERRORED_DOCUMENT_REQUEST", "INSECURE_DOCUMENT_REQUEST", "CHROME_INTERSTITIAL_ERROR",
                      "PROTOCOL_TIMEOUT", "NO_NAVSTART", "NO_SPEEDLINE_FRAMES", "TARGET_CRASHED"})
_LH_CODE = re.compile(r"[A-Z]+(?:_[A-Z]+)+")
# страница не открылась у Google: соединение не вышло или сайт ответил отказом. В строке замера это отдельный код, чтобы
# заметить сайт, закрытый для зарубежных адресов (foreign_access); в site_metric идет прежний bad_response
UNREACHABLE = "page_unreachable"
_UNREACHABLE = frozenset({"lh_failed_document_request", "lh_errored_document_request"})


class PsiError(RuntimeError):
    """Сбой вызова PSI. code: код из site_health.ERROR_CODES. Без текстов ответа, адресов и ключа. detail: почему ответ
    не годится, строчными буквами и «_» (lh_<код Lighthouse>, http, no_result, no_score, not_json, too_big)."""

    def __init__(self, code: str, status: int | None = None, detail: str | None = None):
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.status = status


# ---------------------------------------------------------------- разбор ответа

def percent(score) -> int | None:
    """Оценка Lighthouse (0..1) в целых процентах с обычным округлением половины вверх (0.895 это 90, 0.894 это 89)."""
    if isinstance(score, bool) or not isinstance(score, int | float) or not math.isfinite(score):
        return None
    return max(0, min(100, math.floor(score * 100 + 0.5 + 1e-9)))


def severity(pct: int, savings_ms: float | None, savings_bytes: float | None) -> str:
    """Важность аудита по порогам OpenSEO: critical при потере 300 мс и больше, 150 000 байт и больше или оценке
    меньше 50; warning при 100 мс, 50 000 байт или оценке меньше 90; иначе info."""
    ms, size = savings_ms or 0, savings_bytes or 0
    if ms >= CRITICAL_MS or size >= CRITICAL_BYTES or pct < CRITICAL_SCORE:
        return "critical"
    if ms >= WARNING_MS or size >= WARNING_BYTES or pct < WARNING_SCORE:
        return "warning"
    return "info"


def _num(value):
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return value


def _title(value) -> str:
    if not isinstance(value, str):
        return ""
    value = "".join(ch for ch in " ".join(value.split()) if ch.isprintable())
    return value[:200]


def lighthouse_audits(audits, refs=None) -> list[dict]:
    """Провалившиеся аудиты Lighthouse, как у OpenSEO: только аудиты категории performance (refs, ее auditRefs; без
    refs все аудиты ответа), не из DIAGNOSTIC_AUDITS, режим оценки не из SKIP_MODES, оценка есть и меньше SELECT_BELOW
    процентов. Потери только из details.overallSavingsMs и overallSavingsBytes: numericValue не берется, у части
    аудитов это не потеря, а число элементов, байт или общее время. По убыванию важности, затем потерь; не больше
    MAX_AUDITS."""
    out = []
    if not isinstance(audits, dict):
        return out
    if isinstance(refs, list):
        ids = list(dict.fromkeys(r.get("id") for r in refs if isinstance(r, dict)))
    else:
        ids = list(audits)
    for aid in ids:
        audit = audits.get(aid) if isinstance(aid, str) else None
        if not isinstance(aid, str) or not _AUDIT_ID.fullmatch(aid) or aid in DIAGNOSTIC_AUDITS \
                or not isinstance(audit, dict):
            continue
        mode = audit.get("scoreDisplayMode")
        if not isinstance(mode, str) or mode in SKIP_MODES:
            continue
        pct = percent(audit.get("score"))
        if pct is None or pct >= SELECT_BELOW:
            continue
        details = audit.get("details") if isinstance(audit.get("details"), dict) else {}
        ms, size = _num(details.get("overallSavingsMs")), _num(details.get("overallSavingsBytes"))
        out.append({"id": aid, "title": _title(audit.get("title")), "score": pct,
                    "savings_ms": None if ms is None else round(ms),
                    "savings_bytes": None if size is None else round(size),
                    "severity": severity(pct, ms, size)})
    out.sort(key=lambda a: (SEVERITY_ORDER[a["severity"]], -(a["savings_ms"] or 0), -(a["savings_bytes"] or 0),
                            a["id"]))
    return out[:MAX_AUDITS]


def _field(experience) -> dict | None:
    """Полевые данные из loadingExperience ответа (не CrUX API): LCP (мс), CLS, INP (мс) по 75-му процентилю и общая
    категория. None = полевых данных у адреса нет («нет данных»: ответ без metrics, малопосещаемый адрес)."""
    if not isinstance(experience, dict) or not isinstance(experience.get("metrics"), dict):
        return None
    metrics = experience["metrics"]

    def pick(name):
        item = metrics.get(name)
        return _num(item.get("percentile")) if isinstance(item, dict) else None

    lcp, cls = pick("LARGEST_CONTENTFUL_PAINT_MS"), pick("CUMULATIVE_LAYOUT_SHIFT_SCORE")
    inp = pick("INTERACTION_TO_NEXT_PAINT")
    category = experience.get("overall_category")
    out = {"lcp_ms": None if lcp is None else round(lcp),
           "cls": None if cls is None else round(cls / 100, 3),  # PSI отдает CLS умноженным на 100
           "inp_ms": None if inp is None else round(inp),
           "category": category if category in ("FAST", "AVERAGE", "SLOW") else None}
    return None if all(v is None for v in out.values()) else out


def _lighthouse(error) -> str:
    """Код сбоя Lighthouse из закрытого списка LH_CODES (lh_no_fcp), иначе lh_other."""
    code = error.get("code") if isinstance(error, dict) else None
    return "lh_" + (code.lower() if isinstance(code, str) and code in LH_CODES else "other")


def parse(body) -> dict:
    """Ответ runPagespeed в поля замера: score, lcp_ms, cls, tbt_ms, inp_ms, field, audits. Нет числа = None. Ответ без
    lighthouseResult: PsiError(bad_response) (замер не засчитывается и в ноль не превращается)."""
    result = body.get("lighthouseResult") if isinstance(body, dict) else None
    if not isinstance(result, dict) or not isinstance(result.get("audits"), dict):
        raise PsiError("bad_response", detail="no_result")
    if result.get("runtimeError"):  # Lighthouse не смог прогнать страницу (NO_FCP и т. п.), ответ при этом 200
        raise PsiError("bad_response", detail=_lighthouse(result["runtimeError"]))
    audits = result["audits"]

    def value(name):
        item = audits.get(name)
        return _num(item.get("numericValue")) if isinstance(item, dict) else None

    perf = result.get("categories", {}).get("performance") if isinstance(result.get("categories"), dict) else None
    score = percent(perf.get("score")) if isinstance(perf, dict) else None
    if score is None:  # замер без оценки не успех: иначе пауза в неделю закрыла бы повтор, а причина потерялась
        raise PsiError("bad_response", detail="no_score")
    lcp, cls = value("largest-contentful-paint"), value("cumulative-layout-shift")
    tbt, inp = value("total-blocking-time"), value("interaction-to-next-paint")
    return {"score": score, "lcp_ms": None if lcp is None else round(lcp),
            "cls": None if cls is None else round(cls, 3),
            "tbt_ms": None if tbt is None else round(tbt), "inp_ms": None if inp is None else round(inp),
            "field": _field(body.get("loadingExperience")), "audits": lighthouse_audits(
                audits, perf.get("auditRefs") if isinstance(perf, dict) else None)}


# ---------------------------------------------------------------- вызов PSI

class _V4Connection(http.client.HTTPSConnection):
    """Соединение только по IPv4: ключ PageSpeed ограничен IPv4-адресом сервера (api/seo/integrations_check.py)."""

    def connect(self):
        infos = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
        if not infos:
            raise OSError("no ipv4")
        raw = socket.create_connection(infos[0][4][:2], self.timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)


def api_key() -> str | None:
    """Ключ из окружения службы. None = ключа нет или он явно не похож на ключ (пробелы, переносы)."""
    key = (os.environ.get(KEY_ENV) or "").strip()
    return key if key and len(key) <= 256 and key.isprintable() and not any(c.isspace() for c in key) else None


def _reasons(raw: bytes) -> set[str]:
    try:
        err = json.loads(raw).get("error") or {}
        items = list(err.get("errors") or []) + list(err.get("details") or [])
        found = {i.get("reason") for i in items if isinstance(i, dict)} | {err.get("status")}
    except (ValueError, TypeError, AttributeError):
        return set()
    return {r for r in found if isinstance(r, str) and _REASON.fullmatch(r)}


def error_code(status: int, raw: bytes = b"") -> str:
    """HTTP-статус PSI в код из site_health.ERROR_CODES: 429 rate_limited, 403 и 400 с причиной по ключу forbidden
    (ключ отвергнут, закрыт по IP, API выключен), прочие 4xx bad_response, остальное unavailable."""
    if status == 429:
        return "rate_limited"
    if status == 403 or (status == 400 and _reasons(raw) & _KEY_REASONS):
        return "forbidden"
    if 400 <= status < 500:
        return "bad_response"
    return "unavailable"


def _http_detail(raw: bytes) -> str:
    """Подробность отказа 4xx: код Lighthouse, если Google назвал его в ответе («Lighthouse returned error: ...»)."""
    found = set(_LH_CODE.findall(raw.decode("utf-8", "replace"))) & LH_CODES
    return "lh_" + min(found).lower() if found else "http"


def _read_body(resp, sock, deadline: float) -> bytes:
    """Тело ответа не длиннее MAX_BODY + 1 к сроку deadline. Предел сокета действует на одну операцию, поэтому медленная
    отдача по кусочку растянула бы вызов: перед каждым чтением предел сокета это остаток срока (Issue #38)."""
    parts, size = [], 0
    while size <= MAX_BODY:
        _deadline(sock, deadline)
        part = resp.read1(min(64 * 1024, MAX_BODY + 1 - size))
        if not part:
            if getattr(resp, "length", None):  # соединение закрылось раньше обещанной длины
                raise http.client.IncompleteRead(b"")
            break
        parts.append(part)
        size += len(part)
        if resp.isclosed():  # тело прочитано до конца, сокет закрыт: ставить ему предел уже нельзя (Issue #1823)
            break
    return b"".join(parts)


def _deadline(sock, deadline: float) -> None:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    if sock is not None:
        sock.settimeout(left)


class PsiApi:
    """Один вызов runPagespeed: ключ в заголовке X-Goog-Api-Key (не в адресе, адрес может попасть в журнал прокси)."""

    def __init__(self, key: str, connection=_V4Connection):
        self._key = key
        self._connection = connection

    def run(self, url: str, strategy: str) -> dict:
        query = urllib.parse.urlencode({"url": url, "strategy": strategy, "category": "performance"})
        deadline = time.monotonic() + CALL_TIMEOUT
        conn = self._connection(ENDPOINT_HOST, 443, timeout=CALL_TIMEOUT)
        try:
            conn.request("GET", ENDPOINT_PATH + "?" + query, headers={"X-Goog-Api-Key": self._key,
                                                                      "Accept": "application/json"})
            sock = conn.sock  # до ответа: после «Connection: close» соединение забывает сокет, а тело еще не прочитано
            _deadline(sock, deadline)
            resp = conn.getresponse()
            status = resp.status
            raw = _read_body(resp, sock, deadline)
        except TimeoutError:
            raise PsiError("timeout") from None
        except (OSError, http.client.HTTPException):
            raise PsiError("unavailable") from None
        finally:
            conn.close()
        if status != 200:
            raw = raw[:64 * 1024]
            code = error_code(status, raw)
            detail = _http_detail(raw)
            raise PsiError(code, status, detail if code == "bad_response" or detail in _UNREACHABLE else None)
        if len(raw) > MAX_BODY:
            raise PsiError("bad_response", status, "too_big")
        try:
            body = json.loads(raw)
        except ValueError:
            raise PsiError("bad_response", status, "not_json") from None
        if not isinstance(body, dict):
            raise PsiError("bad_response", status, "no_result")
        return body


# ---------------------------------------------------------------- адреса

def home_url(site: Site) -> str | None:
    """Адрес главной для замера: схема http или https (нет схемы: https), имя с точкой и не IP, без якоря и
    параметров."""
    raw = (site.url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urllib.parse.urlsplit(raw)
        host = (parts.hostname or "").lower().rstrip(".")
        parts.port  # noqa: B018 - неверный порт даст ValueError
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or "." not in host or re.fullmatch(r"[0-9.]+|.*:.*", host):
        return None
    url = urllib.parse.urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", "", ""))
    return url if len(url) <= MAX_URL else None


def _host(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def template_of(url: str) -> str | None:
    """Шаблон адреса: «/*» для страниц первого уровня (/about, /contacts),
    «/первый-сегмент/*» для вложенных (/blog/статья).
    Главная (путь «/») шаблона не имеет: ее замеряем отдельно. Адрес с параметрами запроса это вариант страницы."""
    parts = urllib.parse.urlsplit(url)
    if parts.query:
        return None
    segments = [s for s in parts.path.split("/") if s]
    if not segments:
        return None
    return "/*" if len(segments) == 1 else "/%s/*" % segments[0].lower()


def pick_pages(db: Session, client_id, site: Site, home: str, previous: list[str]) -> list[str]:
    """До MAX_PAGES страниц сайта кроме главной, по одной на шаблон адреса, из списка адресов индекса сайта (site_index,
    порядок: карта сайта, затем ссылки). Страницы, которые индекс прочитал и они не открываются, закрыты от индекса
    (noindex) или не страницы, пропускаются. Прежде измеренные страницы шаблона предпочитаются новым, чтобы ряд для
    сравнения не прыгал при смене порядка карты. Нет индекса или он от другого адреса: пустой
    список (только главная)."""
    index = db.get(SiteIndex, client_id)
    if (index is None or not isinstance(index.targets, list)
            or sh.norm_subject(index.site_url) != sh.norm_subject(site.url)):
        return []
    skip = {r.url for r in db.scalars(select(SiteIndexPage).where(
        SiteIndexPage.client_id == client_id, (SiteIndexPage.kind != "page") | SiteIndexPage.noindex))}
    host = _host(home)
    candidates, seen = [], set()
    for url in index.targets:
        if not isinstance(url, str) or len(url) > MAX_URL or url in skip or url in seen:
            continue
        seen.add(url)
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or _host(url) != host or template_of(url) is None:
            continue
        candidates.append(url)
    keep = {sh.norm_subject(u): u for u in candidates}
    chosen: dict[str, str] = {}
    for old in previous:  # прежние страницы, если они еще в списке и шаблон не занят
        url = keep.get(sh.norm_subject(old))
        tpl = template_of(url) if url else None
        if tpl and tpl not in chosen:
            chosen[tpl] = url
    for url in candidates:
        tpl = template_of(url)
        if tpl not in chosen:
            chosen[tpl] = url
    pages = [u for u in chosen.values() if sh.norm_subject(u) != sh.norm_subject(home)]
    return pages[:MAX_PAGES]


# ---------------------------------------------------------------- запись

def _day(moment: datetime) -> date:
    return moment.astimezone(MSK).date()


def _store(db: Session, client_id, url: str, strategy: str, moment: datetime, ok: dict | None,
           code: str | None) -> None:
    """Строка замера (ok: разобранные поля, иначе код ошибки). Повторный замер того же дня заменяет прежний, кроме
    одного случая: ошибка не заменяет успешный замер того же дня (повтор с --force). Попутно очистка замеров этого
    клиента старше HISTORY_DAYS."""
    values = {"client_id": client_id, "url": url, "strategy": strategy, "day": _day(moment), "fetched_at": moment,
              "status": "ok" if ok is not None else "error", "error": None if ok is not None else code,
              "score": None, "lcp_ms": None, "cls": None, "tbt_ms": None, "inp_ms": None, "field": None, "audits": None}
    if ok is not None:
        values.update(ok)
    db.execute(insert(SiteSpeedRun).values(**values).on_conflict_do_update(
        constraint="uq_site_speed_run_day", set_={k: v for k, v in values.items() if k not in ("client_id", "url",
                                                                                               "strategy", "day")},
        where=None if ok is not None else SiteSpeedRun.status != "ok"))
    db.execute(delete(SiteSpeedRun).where(SiteSpeedRun.client_id == client_id,
                                          SiteSpeedRun.day < _day(moment) - timedelta(days=HISTORY_DAYS)))
    db.commit()


def _recent_ok(db: Session, client_id, since: datetime) -> set[tuple[str, str]]:
    rows = db.execute(select(SiteSpeedRun.url, SiteSpeedRun.strategy).where(
        SiteSpeedRun.client_id == client_id, SiteSpeedRun.status == "ok", SiteSpeedRun.fetched_at >= since)).all()
    return {(u, s) for u, s in rows}


def _previous_pages(db: Session, client_id, home: str) -> list[str]:
    rows = db.scalars(select(SiteSpeedRun.url).where(SiteSpeedRun.client_id == client_id, SiteSpeedRun.url != home)
                      .group_by(SiteSpeedRun.url).order_by(func.max(SiteSpeedRun.fetched_at).desc()).limit(20))
    return list(rows)


def _home_numbers(db: Session, client_id, home: str, since: datetime):
    """Числа главной для site_metric из последних успешных замеров каждой стратегии не старше since:
    ({perf_mobile, perf_desktop, lcp_ms, cls}, время самого позднего). Нет числа = None."""
    data, latest = {"perf_mobile": None, "perf_desktop": None, "lcp_ms": None, "cls": None}, None
    for strategy in STRATEGIES:
        row = db.scalar(select(SiteSpeedRun).where(
            SiteSpeedRun.client_id == client_id, SiteSpeedRun.url == home, SiteSpeedRun.strategy == strategy,
            SiteSpeedRun.status == "ok", SiteSpeedRun.fetched_at >= since)
            .order_by(SiteSpeedRun.fetched_at.desc()).limit(1))
        if row is None:
            continue
        data["perf_" + strategy] = row.score
        if strategy == "mobile":  # LCP и CLS главной лабораторные, по телефону (основа оценок Google)
            data["lcp_ms"], data["cls"] = row.lcp_ms, row.cls
        latest = row.fetched_at if latest is None or row.fetched_at > latest else latest
    return data, latest


@contextmanager
def _lock(factory, client_id):
    """pg_try_advisory_lock на пару клиент и источник (решение 78), сессионная, на своем соединении."""
    key = "echo:psi:%s:%s" % (client_id, LOCK_SOURCE)
    engine = factory.kw["bind"]
    with engine.connect() as lock:
        got = bool(lock.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), {"k": key}))
        lock.commit()
        try:
            yield got
        finally:
            if got:
                lock.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), {"k": key})
                lock.commit()


class Stop(Exception):
    """Останов всего запуска: общая квота или отказ ключа. code: код из site_health.ERROR_CODES."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def collect_one(factory, client_id, api, budget: Budget | None = None, force: bool = False,
                clock=None) -> Counter:
    """Один клиент. Возвращает счетчики исходов без данных клиента: measured, measure_error, recent, busy, skipped,
    service_hold, client_timeout, speed_ok, speed_error. Stop (429, отказ ключа) всплывает к run(): запись ошибки
    источника уже сделана."""
    counts, clock = Counter(), clock or now
    if service_hold.held_in(factory, client_id, service_hold.FULL):
        counts["service_hold"] += 1
        return counts
    with _lock(factory, client_id) as got:
        if not got:
            counts["busy"] += 1
            return counts
        started = clock()
        with factory() as db:
            site = db.scalar(select(Site).where(Site.client_id == client_id))
            home = home_url(site) if site is not None else None
            if home is None:
                db.rollback()
                counts["skipped"] += 1  # нет сайта или адрес не годится для замера
                return counts
            subject = sh.subject_of("speed", site)
            pages = pick_pages(db, client_id, site, home, _previous_pages(db, client_id, home))
            done = set() if force else _recent_ok(db, client_id, started - WEEK_GAP)
            db.rollback()
        # порядок: главная (оба устройства), затем страницы на телефоне, затем страницы на компьютере
        plan = [(home, s) for s in STRATEGIES] + [(p, "mobile") for p in pages] + [(p, "desktop") for p in pages]
        todo = [t for t in plan if t not in done]
        if not todo:
            counts["recent"] += 1
            return counts
        first_error, home_measured, summed = None, False, False
        try:
            for url, strategy in todo:
                if home_measured and url != home and not summed:
                    # итог по главной сразу, до страниц: остановка службы посреди страниц иначе оставляла клиента без
                    # числа на неделю, потому что свежую главную следующий запуск не меряет (Issue #1475)
                    summed = True
                    _speed_summary(factory, client_id, home, subject, started, home_measured, first_error, counts,
                                   clock)
                if budget is not None:
                    budget.check()
                at = clock()
                try:
                    fields = parse(api.run(url, strategy))
                except PsiError as e:
                    code = UNREACHABLE if e.detail in _UNREACHABLE else e.code if e.code in sh.ERROR_CODES else "error"
                    with factory() as db:
                        _store(db, client_id, url, strategy, at, None, code)
                    counts["measure_error"] += 1
                    counts["error_" + (e.code if e.code in sh.ERROR_CODES else "error")] += 1
                    if e.detail:
                        counts["why_" + e.detail] += 1  # почему ответ не годится: иначе причина не видна в итоге
                    if url == home:
                        home_measured = True
                        first_error = first_error or e.code
                    if e.code in ("rate_limited", "forbidden"):
                        raise Stop(e.code) from None  # квота и ключ общие для всех клиентов
                    continue
                with factory() as db:
                    _store(db, client_id, url, strategy, at, fields, None)
                counts["measured"] += 1
                home_measured = home_measured or url == home
        except ClientTimeout:
            counts["client_timeout"] += 1
        except Stop as stop:
            if not summed:
                _speed_summary(factory, client_id, home, subject, started, home_measured, stop.code, counts, clock)
            raise
        if not summed:
            _speed_summary(factory, client_id, home, subject, started, home_measured, first_error, counts, clock)
    return counts


def _speed_summary(factory, client_id, home, subject, started, home_measured, error, counts, clock) -> None:
    """Числа главной в site_metric (источник speed). Только если главную в этом прогоне пытались измерить: иначе строка
    не трогается. Есть числа (из этого прогона или последних успешных замеров в пределах свежести источника): record;
    чисел нет: record_error с кодом первого сбоя (или error), прежние числа и дата остаются."""
    if not home_measured:
        return
    with factory() as db:
        since = started - timedelta(days=sh.SOURCES["speed"]["fresh_days"])
        data, latest = _home_numbers(db, client_id, home, since)
        db.rollback()
        try:
            if latest is not None and latest >= started and any(v is not None for v in data.values()):
                ok = sh.record(db, client_id, "speed", subject, data, fetched_at=latest, attempted_at=started)
                counts["speed_ok" if ok else "speed_older"] += 1
            elif latest is not None and latest < started and error is None:
                return  # свежих замеров главной в этом прогоне нет и сбоя нет: строку не трогаем
            else:
                sh.record_error(db, client_id, "speed", subject, error if error in sh.ERROR_CODES else "error",
                                started_at=started)
                db.commit()
                counts["speed_error"] += 1
        except sh.MetricError as e:
            db.rollback()
            log.warning("PageSpeed: числа главной не приняты (%s)", e)  # только код проверки, без чисел
            sh.record_error(db, client_id, "speed", subject, "bad_response", started_at=started)
            db.commit()
            counts["speed_error"] += 1


# ---------------------------------------------------------------- прогон

def eligible(db: Session, only_slug: str | None = None) -> list:
    """Клиенты с сайтом: давно не собиравшиеся первыми (по времени последней попытки источника speed)."""
    query = (select(Client.id).join(Site, Site.client_id == Client.id)
             .outerjoin(SiteMetric, (SiteMetric.client_id == Client.id) & (SiteMetric.source == "speed"))
             .order_by(SiteMetric.attempted_at.asc().nulls_first(), Client.created_at))
    if only_slug:
        query = query.where(Client.slug == only_slug)
    return list(db.scalars(query))


def run(factory, api=None, only_slug=None, force=False, deadline: float | None = None,
        hard_stop: float | None = None, key: str | None = None, workers: int | None = None) -> Counter:
    """Один прогон по клиентам. Возвращает счетчики итогов без данных клиентов. api: объект с методом run(url, strategy)
    (в тестах имитация); без него берется ключ из окружения: нет ключа = no_key (сбор не идет, строки не пишутся).
    deadline и hard_stop как у остальных сборщиков (token_health): новых клиентов после deadline не начинаем, предел
    клиента SPEED_CLIENT_LIMIT, новый вызов не позже hard_stop - CALL_OVERRUN. Клиентов берут workers потоков из общей
    очереди, отказ квоты или ключа (Stop) останавливает очередь для всех."""
    counts = Counter()
    if api is None:
        key = key or api_key()
        if key is None:
            counts["no_key"] = 1
            return counts
        api = PsiApi(key)
    started = time.monotonic()
    stop_at = deadline if deadline is not None else started + RUN_DEADLINE
    with factory() as db:
        ids = eligible(db, only_slug)
    queue, lock, closed = iter(ids), threading.Lock(), threading.Event()

    def take():
        """Следующий клиент или None: очередь пуста, срок вышел или запуск остановлен."""
        with lock:
            return None if closed.is_set() or time.monotonic() > stop_at else next(queue, None)

    def note(client_counts: dict) -> None:
        with lock:
            counts.update(client_counts)

    def work() -> None:
        while (client_id := take()) is not None:
            try:
                wait_db(factory, stop_at)
                note(collect_one(factory, client_id, api, Budget(
                    SPEED_CLIENT_LIMIT, None if hard_stop is None else hard_stop - CALL_OVERRUN), force))
            except Stop as stop:
                closed.set()
                note({"stopped_" + stop.code: 1})
                return
            except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных; значения в журнал не пишем
                note({"client_failed": 1})
                log.error("PageSpeed, клиент %s: ошибка %s", client_id, type(e).__name__)
            note({"clients": 1})

    # daemon: при остановке службы (SIGTERM) процесс не ждет ответа PageSpeed
    threads = [threading.Thread(target=work, name="pagespeed-%d" % n, daemon=True)
               for n in range(min(WORKERS if workers is None else workers, len(ids)))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    left = sum(1 for _ in queue)
    if left:
        counts["not_collected"] = left
    return counts


def failed(counts: Counter) -> bool:
    """Сбой у нас или запуск не дошел до всех клиентов. 429 и обычные отказы страниц сбоем не считаются; отказ ключа
    (forbidden), сбой клиента и недошедшие клиенты считаются. Предел времени клиента (client_timeout) не сбой: замер
    недельный, недособранное идет на следующих суточных запусках, счетчик виден в итоге. Нет ключа (no_key) сбой не
    поднимает (источник не настроен, как «нет подключения»), но виден в итоге."""
    return bool(counts["client_failed"] or counts["stopped_forbidden"]
                or (counts["not_collected"] and not counts["stopped_rate_limited"]))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m echo_api.pagespeed_collect")
    parser.add_argument("--client", help="slug клиента (по умолчанию все)")
    parser.add_argument("--force", action="store_true", help="не соблюдать паузу в неделю")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    try:
        counts = run(session_factory(), only_slug=args.client, force=args.force)
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("Сбор PageSpeed упал: %s", type(e).__name__)
        return 1
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "клиентов нет"))
    return 1 if failed(counts) else 0


if __name__ == "__main__":
    sys.exit(main())

