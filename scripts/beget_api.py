#!/usr/bin/env python3
"""Beget API для Echo AI: проверка доступа и операции только чтения (Issue 249, решение 67, docs/BEGET-API.md).

Два разных API, учетные данные проверяются раздельно:
- хостинг (домены, DNS, сайты, копии хостинга): https://cp.beget.com/api/<раздел>/<метод>, POST формой,
  login + passwd (пароль API из настроек аккаунта), перед API стоит проверка cookie через JavaScript;
- облако (VPS, S3, облачные базы): https://api.beget.com/v1/..., POST /v1/auth {login, password} -> JWT,
  дальше заголовок Authorization: Bearer.

Правила:
- выполняются только операции класса READ; операции классов CHANGE и RISKY описаны в реестре для матрицы
  и журнала, но исполнитель их отклоняет до обращения к сети (включение: отдельный PR и разрешение владельца);
- секреты только из окружения, в аргументы командной строки и URL не попадают; пароль, логин и токен
  вырезаются из любого текста ошибки; тела ответов не печатаются: наружу идет только сводка по белому списку
  полей (количество, статусы, типы записей), потому что журналы Actions публичного репозитория видны всем;
- редиректы не выполняются (пароль не уйдет на другой адрес), адреса только https://*.beget.com;
- каждый вызов пишется в журнал (JSON-строки): время, API, операция, класс, итог, код ошибки, HTTP, длительность.
Только стандартная библиотека Python.
"""
import argparse
import dataclasses
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HOSTING_BASE = os.environ.get("BEGET_HOSTING_BASE", "https://cp.beget.com/api/").rstrip("/") + "/"
CLOUD_BASE = os.environ.get("BEGET_CLOUD_BASE", "https://api.beget.com").rstrip("/")
BASE_RE = re.compile(r"^https://([a-z0-9-]+\.)*beget\.com(/|$)")
for _b in (HOSTING_BASE, CLOUD_BASE + "/"):
    if not BASE_RE.match(_b):
        raise SystemExit("адрес Beget API должен быть https-адресом на beget.com")

ECHO_ZONE = "echo-ai.tech"
ECHO_SERVER_IP = os.environ.get("ECHO_SERVER_IP", "159.194.252.11")
COOKIE_RE = re.compile(r"document\.cookie\s*=\s*['\"]([A-Za-z0-9_-]{1,64})=([A-Za-z0-9_.-]{1,256})")
MAX_BODY = 5 * 1024 * 1024
UA = "echo-ai-beget/1.0"
PAUSE = float(os.environ.get("BEGET_PAUSE", "1.0"))  # пауза между вызовами: бережем лимиты Beget

READ, CHANGE, RISKY = "read", "change", "risky"
ALLOWED_CLASSES = frozenset({READ})  # меняется только PR с решением владельца (docs/BEGET-API.md)


CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,39}$")  # начинается с буквы: строка из цифр (телефон, сумма) не код

# Журналы публичные: наружу идут только код (свой или код Beget по CODE_RE) и фиксированное сообщение отсюда.
# Тексты ошибок Beget и все, что собрано из ответа, остаются внутри исключения и не печатаются.
MESSAGES = {
    "NO_CREDENTIALS": "не заданы логин или пароль",
    "BAD_URL": "адрес вне beget.com",
    "REDIRECT": "Beget ответил редиректом, переход не выполнялся",
    "NETWORK": "нет соединения или таймаут",
    "TOO_LARGE": "ответ больше предела",
    "NOT_JSON": "ответ не JSON",
    "CHALLENGE_LOOP": "проверка cookie Beget не пройдена за 3 попытки",
    "BAD_RESPONSE": "неожиданная форма ответа",
    "NO_TOKEN": "нет токена облака",
    "ECHO_VPS_NOT_FOUND": "сервер Echo AI не найден в списке VPS",
    "NOT_ALLOWED": "операция не из класса read",
    "UNKNOWN_OP": "неизвестная операция",
    "NO_AUTH": "пропущено: вход в этот API не прошел",
    "UNRECOGNIZED": "код ошибки Beget нестандартного вида (не печатается)",
    "AUTH_ERROR": "логин или пароль API хостинга не приняты",
    "INCORRECT_CREDENTIALS": "логин или пароль облака не приняты",
    "IP_BLOCKED": "Beget заблокировал адрес",
    "CODE_REQUIRED_EMAIL": "нужен код из письма (двухфакторный вход)",
    "CODE_REQUIRED_SMS": "нужен код из SMS (двухфакторный вход)",
    "CODE_REQUIRED_TOTP": "нужен код приложения (двухфакторный вход)",
    "CODE_REQUIRED": "нужен код подтверждения",
    "EXPIRED_PASSWORD": "срок пароля истек",
    "METHOD_FAILED": "метод вернул ошибку",
    "INVALID_DATA": "метод не принял параметры",
}


def safe_code(value, default="UNRECOGNIZED"):
    """Код ошибки из ответа Beget пропускается, только если похож на код (A-Z, 0-9, _), иначе подменяется."""
    v = str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    return v if CODE_RE.match(v) else default


class BegetError(Exception):
    """text только для отладки внутри процесса; в журнал и вывод идут code, http и MESSAGES[code]."""
    def __init__(self, text, code="", http=None):
        super().__init__(text)
        self.code = code
        self.http = http if isinstance(http, int) else None


class Forbidden(BegetError):
    pass


# ---------- секреты и очистка текста ----------

def _env(name):
    return os.environ.get(name, "").strip()


def credentials():
    """Логин общий для обоих API. Пароль хостинга: BEGET_API_PASSWORD. Пароль облака: BEGET_CLOUD_PASSWORD,
    если задан, иначе проверяется BEGET_API_PASSWORD (то, что он подходит облаку, не предполагается, а проверяется)."""
    login = _env("BEGET_API_LOGIN") or _env("BEGET_LOGIN")
    hosting_pw = _env("BEGET_API_PASSWORD")
    cloud_pw = _env("BEGET_CLOUD_PASSWORD") or hosting_pw
    cloud_src = "BEGET_CLOUD_PASSWORD" if _env("BEGET_CLOUD_PASSWORD") else "BEGET_API_PASSWORD"
    return login, hosting_pw, cloud_pw, cloud_src


_SENSITIVE = []


def remember_sensitive(value):
    if value and value not in _SENSITIVE:
        _SENSITIVE.append(value)
        _SENSITIVE.sort(key=len, reverse=True)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            for line in value.splitlines() or [value]:  # ::add-mask:: маскирует одну строку
                if line.strip():
                    print(f"::add-mask::{line}", flush=True)


def scrub(text):
    text = str(text)
    for v in list(_SENSITIVE) + [_env(n) for n in
                                 ("BEGET_API_LOGIN", "BEGET_LOGIN", "BEGET_API_PASSWORD", "BEGET_CLOUD_PASSWORD")]:
        if v:
            text = text.replace(v, "***")
            q = urllib.parse.quote_plus(v)
            if q != v:
                text = text.replace(q, "***")
    # токены вида JWT, даже незнакомые
    text = re.sub(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*", "***", text)
    return text.replace("\r", " ").replace("\n", " ")[:300]


# ---------- транспорт ----------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _default_opener():
    return urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


class Transport:
    """HTTP без редиректов, с проверкой cookie Beget (до 3 попыток) и одним повтором при 429/5xx для чтения."""

    def __init__(self, opener=None, sleep=time.sleep):
        self.opener = opener or _default_opener()
        self.sleep = sleep
        self.cookie = ""

    def request(self, method, url, body=None, headers=None, label=""):
        if not BASE_RE.match(url):
            raise BegetError(f"{label}: адрес вне beget.com", "BAD_URL")
        retried = False
        for _ in range(4):
            h = {"User-Agent": UA, "Accept": "application/json"}
            h.update(headers or {})
            if self.cookie:
                h["Cookie"] = self.cookie
            req = urllib.request.Request(url, data=body, headers=h, method=method)
            try:
                with self.opener.open(req, timeout=30) as r:
                    status = getattr(r, "status", 200)
                    raw = r.read(MAX_BODY + 1)
            except urllib.error.HTTPError as e:
                if e.code in (429, 502, 503, 504) and not retried:
                    retried = True
                    self.sleep(5)
                    continue
                try:
                    raw = e.read(MAX_BODY + 1)
                except Exception:
                    raw = b""
                loc = e.headers.get("Location") if getattr(e, "headers", None) else None
                if 300 <= e.code < 400:
                    same = loc and urllib.parse.urljoin(url, loc) == url
                    raise BegetError(f"{label}: HTTP {e.code}, редирект {'на тот же адрес' if same else 'не выполняется'}",
                                     "REDIRECT", e.code)
                data = _json_or_none(raw)
                if data is None:
                    m = COOKIE_RE.search(raw.decode("utf-8", "replace"))
                    if m:
                        self.cookie = f"{m.group(1)}={m.group(2)}"
                        continue
                return e.code, data, raw
            except urllib.error.URLError as e:
                raise BegetError(scrub(f"{label}: нет соединения ({type(e.reason).__name__})"), "NETWORK")
            except Exception as e:  # noqa: BLE001 - сеть, таймаут, TLS
                raise BegetError(scrub(f"{label}: запрос не удался ({type(e).__name__})"), "NETWORK")
            if len(raw) > MAX_BODY:
                raise BegetError(f"{label}: ответ больше {MAX_BODY} байт", "TOO_LARGE", status)
            data = _json_or_none(raw)
            if data is None:
                m = COOKIE_RE.search(raw.decode("utf-8", "replace"))
                if m:
                    self.cookie = f"{m.group(1)}={m.group(2)}"
                    continue
                raise BegetError(f"{label}: ответ не JSON (HTTP {status})", "NOT_JSON", status)
            return status, data, raw
        raise BegetError(f"{label}: проверка Beget не пройдена за 3 попытки", "CHALLENGE_LOOP")


def _json_or_none(raw):
    try:
        return json.loads(raw.decode("utf-8", "replace")) if raw else None
    except ValueError:
        return None


# ---------- клиенты ----------

class HostingClient:
    def __init__(self, login, password, transport):
        self.login, self.password, self.t = login, password, transport

    def call(self, method, params=None):
        if not self.login or not self.password:
            raise BegetError("не заданы логин или пароль API хостинга", "NO_CREDENTIALS")
        fields = {"login": self.login, "passwd": self.password, "output_format": "json"}
        if params is not None:
            fields["input_format"] = "json"
            fields["input_data"] = json.dumps(params)
        body = urllib.parse.urlencode(fields).encode()
        status, data, _ = self.t.request("POST", HOSTING_BASE + method, body,
                                         {"Content-Type": "application/x-www-form-urlencoded"}, method)
        if not isinstance(data, dict):
            raise BegetError(f"{method}: HTTP {status}, неожиданный ответ", "BAD_RESPONSE", status)
        if data.get("status") != "success":
            raise BegetError(f"{method}: ошибка конверта", safe_code(data.get("error_code") or "API_ERROR"), status)
        ans = data.get("answer")
        if isinstance(ans, dict) and ans.get("status") == "error":  # ошибка метода внутри success-конверта
            errs = ans.get("errors") or [{}]
            first = errs[0] if isinstance(errs[0], dict) else {}
            raise BegetError(f"{method}: ошибка метода", safe_code(first.get("error_code") or "METHOD_FAILED"), status)
        if isinstance(ans, dict) and "result" in ans:
            return ans["result"]
        return ans


class CloudClient:
    def __init__(self, login, password, transport):
        self.login, self.password, self.t = login, password, transport
        self.token = None

    def auth(self):
        if not self.login or not self.password:
            raise BegetError("не заданы логин или пароль облака", "NO_CREDENTIALS")
        body = json.dumps({"login": self.login, "password": self.password}).encode()
        status, data, _ = self.t.request("POST", CLOUD_BASE + "/v1/auth", body,
                                         {"Content-Type": "application/json"}, "v1/auth")
        data = data if isinstance(data, dict) else {}
        token = data.get("token")
        if status == 200 and isinstance(token, str) and token:
            remember_sensitive(token)
            self.token = token
            return
        raise BegetError("v1/auth: вход не прошел", safe_code(data.get("error") or data.get("code") or f"HTTP_{status}"), status)

    def get(self, path, label, query=None):
        if not self.token:
            raise BegetError("облако: нет токена (авторизация не прошла)", "NO_TOKEN")
        url = CLOUD_BASE + path + (("?" + urllib.parse.urlencode(query)) if query else "")
        # метка: имя операции, не путь (в пути id сервера)
        status, data, _ = self.t.request("GET", url, None, {"Authorization": f"Bearer {self.token}"}, label)
        if status != 200:
            code = safe_code(data.get("error") or data.get("code"), "") if isinstance(data, dict) else ""
            raise BegetError(f"{label}: HTTP {status}", code or f"HTTP_{status}", status)
        return data

    def logout(self):
        if not self.token:
            return
        try:
            self.t.request("POST", CLOUD_BASE + "/v1/auth/logout", b"{}",
                           {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
                           "v1/auth/logout")
        except BegetError:
            pass
        self.token = None


# ---------- сводки (белый список полей, без тел ответов) ----------

def _list(v, *keys):
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        for k in keys:
            if isinstance(v.get(k), list):
                return v[k]
    return None


def s_count(*keys):
    def f(res, ctx):
        items = _list(res, *keys)
        if items is None and isinstance(res, dict):  # имя списка заранее не известно: первый список в ответе
            items = next((v for v in res.values() if isinstance(v, list)), None)
        if items is not None:
            return {"элементов": len(items)}
        return shape(res)
    return f


def s_ok(res, ctx):
    return {"ответ": "получен"}


def shape(res):
    """Ответ неизвестной формы: только тип и размер. Имена ключей не печатаются: ими могут быть домены и id."""
    if isinstance(res, dict):
        return {"тип": "объект", "ключей": len(res)}
    if isinstance(res, list):
        return {"тип": "список", "элементов": len(res)}
    return {"тип": type(res).__name__}


def s_keys(res, ctx):
    """Только размер ответа, без имен полей и значений (баланс, тариф, контакты в журнал не идут)."""
    return shape(res)


def s_domains(res, ctx):
    items = _list(res) or []
    return {"доменов": len(items), "echo-ai.tech в аккаунте": any(
        isinstance(d, dict) and d.get("fqdn") == ECHO_ZONE for d in items)}


def s_subdomains(res, ctx):
    items = _list(res) or []
    echo = sorted(d.get("fqdn") for d in items if isinstance(d, dict) and str(d.get("fqdn", "")).endswith("." + ECHO_ZONE))
    return {"поддоменов всего": len(items), "поддомены echo-ai.tech": echo}  # имена echo-ai.tech публичны в DNS


def s_dns(res, ctx):
    recs = (res or {}).get("records") if isinstance(res, dict) else None
    if not isinstance(recs, dict):
        return {"ответ": "без records"}
    types = {t: len(v) for t, v in recs.items() if v}
    a = [str(i.get("value") or i.get("address")) for i in recs.get("A") or [] if isinstance(i, dict)]
    return {"типы записей": types, "A корня = сервер Echo AI": a == [ECHO_SERVER_IP]}


VPS_FIELDS = ("status", "region", "rescue_mode", "host_unavailable", "archived", "restoring", "migrating",
              "manage_enabled", "beget_ssh_access_allowed", "disk_used", "disk_left")


def echo_vps(res):
    for v in _list(res, "vps") or []:
        if isinstance(v, dict) and v.get("ip_address") == ECHO_SERVER_IP:
            return v
    return None


def s_vps_list(res, ctx):
    items = _list(res, "vps") or []
    v = echo_vps(res)
    out = {"серверов": len(items), "сервер Echo AI найден": v is not None}
    if v:
        for k in VPS_FIELDS:  # значения только ожидаемого вида, иначе «скрыто»
            if k in v:
                out[k] = safe_value(k, v[k])
        c = v.get("configuration") if isinstance(v.get("configuration"), dict) else {}
        out.update({f"конфигурация.{k}": safe_value(k, c[k]) for k in ("cpu_count", "memory", "disk_size") if k in c})
    return out


REGION_RE = re.compile(r"^[a-z][a-z0-9-]{0,19}$")
SIZE_RE = re.compile(r"^[0-9]{1,9}(\.[0-9]{1,3})?( ?[KMGT]?i?B)?$")
CLOUD_STATUS_DETAILS = frozenset({"SUSPENDED_INSUFFICIENT_FUNDS", "SUSPENDED_SERVICE_MAINTENANCE"})  # из OpenAPI Beget


def safe_value(key, value):
    """Значение поля сервера печатается, только если оно ожидаемого вида: флаг, число, код статуса, регион, размер."""
    if isinstance(value, bool) or value is None:
        return value
    if key in ("cpu_count", "memory", "disk_size"):
        return value if isinstance(value, int) else "скрыто"
    if key == "status":
        return safe_code(value, "скрыто")
    if key == "region":
        return value if isinstance(value, str) and REGION_RE.match(value) else "скрыто"
    if key in ("disk_used", "disk_left"):
        if isinstance(value, (int, float)):
            return value
        return value if isinstance(value, str) and SIZE_RE.match(value) else "скрыто"
    return "скрыто"  # остальные поля VPS_FIELDS флаги: не флаг значит неожиданный вид


def s_cloud_services(res, ctx):
    items = _list(res, "service") or []
    by = {}
    for s in items:
        if isinstance(s, dict):
            # тип и статус только как коды; status_details только из известного набора OpenAPI, иначе не печатается
            key = f"{safe_code(s.get('type'), 'скрыто')}:{safe_code(s.get('status'), 'скрыто')}"
            if s.get("status_details") in CLOUD_STATUS_DETAILS:
                key += f":{s['status_details']}"
            by[key] = by.get(key, 0) + 1
    return {"служб": len(items), "тип:статус": by}


SERIES_KEYS = ("value", "ts", "time", "timestamp", "avg", "min", "max", "used", "total", "free", "percent", "in", "out")


def s_series(res, ctx):
    """Статистика: форма ответа и последняя точка, если она числовая (структура уточняется живым запуском)."""
    out = shape(res)
    if isinstance(res, dict):
        for v in res.values():
            pts = _list(v, "points", "values", "data", "series")
            if pts:
                out["точек"] = len(pts)
                last = pts[-1]
                if isinstance(last, dict):  # только числа под известными именами
                    nums = {k: last[k] for k in SERIES_KEYS if isinstance(last.get(k), (int, float))
                            and not isinstance(last.get(k), bool)}
                    if nums:
                        out["последняя точка"] = nums
                break
    return out


# ---------- реестр операций ----------

@dataclasses.dataclass(frozen=True)
class Op:
    name: str
    api: str          # hosting | cloud
    cls: str          # read | change | risky
    call: str         # метод хостинга или "GET /v1/..." облака ({id} = сервер Echo AI)
    note: str
    params: object = None
    summary: object = s_ok


OPS = [
    # хостинг, чтение
    Op("hosting.account", "hosting", READ, "user/getAccountInfo", "сведения аккаунта (в журнал только размер ответа)", None, s_keys),
    Op("hosting.domains", "hosting", READ, "domain/getList", "домены аккаунта", None, s_domains),
    Op("hosting.subdomains", "hosting", READ, "domain/getSubdomainList", "поддомены", None, s_subdomains),
    Op("hosting.dns", "hosting", READ, "dns/getData", "DNS-записи echo-ai.tech", {"fqdn": ECHO_ZONE}, s_dns),
    Op("hosting.sites", "hosting", READ, "site/getList", "сайты хостинга", None, s_count()),
    Op("hosting.backup_files", "hosting", READ, "backup/getFileBackupList", "копии файлов хостинга", None, s_count()),
    Op("hosting.backup_mysql", "hosting", READ, "backup/getMysqlBackupList", "копии баз хостинга", None, s_count()),
    Op("hosting.backup_log", "hosting", READ, "backup/getLog", "журнал заданий восстановления", None, s_count()),
    Op("hosting.cron", "hosting", READ, "cron/getList", "задания cron хостинга", None, s_count()),
    Op("hosting.mysql", "hosting", READ, "mysql/getList", "базы MySQL хостинга", None, s_count()),
    Op("hosting.ftp", "hosting", READ, "ftp/getList", "FTP-доступы (только количество)", None, s_count()),
    Op("hosting.mail", "hosting", READ, "mail/getMailboxList", "ящики echo-ai.tech (только количество)", {"domain": ECHO_ZONE}, s_count()),
    Op("hosting.load_sites", "hosting", READ, "stat/getSitesListLoad", "нагрузка сайтов", None, s_ok),
    Op("hosting.load_db", "hosting", READ, "stat/getDbListLoad", "нагрузка баз", None, s_ok),
    # облако, чтение
    Op("cloud.vps_list", "cloud", READ, "GET /v1/vps/server/list", "серверы VPS, состояние сервера Echo AI", None, s_vps_list),
    Op("cloud.vps_history", "cloud", READ, "GET /v1/vps/{id}/history", "история действий с сервером", None, s_count("history", "items", "events")),
    Op("cloud.vps_backups", "cloud", READ, "GET /v1/vps/backup", "копии VPS у Beget", None, s_count("copy")),
    Op("cloud.vps_snapshots", "cloud", READ, "GET /v1/vps/snapshot", "снимки VPS", None, s_count("snapshot")),
    Op("cloud.vps_ssh_keys", "cloud", READ, "GET /v1/vps/sshKey", "SSH-ключи в панели (только количество)", None, s_count("ssh_key", "ssh_keys", "keys")),
    Op("cloud.stat_cpu", "cloud", READ, "GET /v1/vps/statistic/cpu/{id}", "загрузка CPU", None, s_series),
    Op("cloud.stat_memory", "cloud", READ, "GET /v1/vps/statistic/memory/{id}", "память", None, s_series),
    Op("cloud.stat_disk_usage", "cloud", READ, "GET /v1/vps/statistic/disk-usage/{id}", "занятость диска", None, s_series),
    Op("cloud.stat_load", "cloud", READ, "GET /v1/vps/statistic/load-average/{id}", "load average", None, s_series),
    Op("cloud.stat_network", "cloud", READ, "GET /v1/vps/statistic/network/{id}", "сеть", None, s_series),
    Op("cloud.services", "cloud", READ, "GET /v1/cloud", "облачные службы (S3, базы): тип и статус", None, s_cloud_services),
    Op("cloud.s3_quota", "cloud", READ, "GET /v1/cloud/s3/quota", "квота S3", None, s_keys),
    # штатные изменения: только после отдельного разрешения владельца
    Op("hosting.dns_change", "hosting", CHANGE, "dns/changeRecords", "заменяет набор записей имени; DNS только через dns.yml"),
    Op("hosting.subdomain_add", "hosting", CHANGE, "domain/addSubdomainVirtual", "создать поддомен; только через dns.yml"),
    Op("cloud.vps_update_info", "cloud", CHANGE, "PUT /v1/vps/server/{id}/info", "имя и описание сервера"),
    # аварийные, платные, разрушительные, доступы
    Op("cloud.vps_reboot", "cloud", RISKY, "POST /v1/vps/server/{id}/reboot", "перезагрузка: простой"),
    Op("cloud.vps_stop", "cloud", RISKY, "POST /v1/vps/server/{id}/stop", "остановка: простой"),
    Op("cloud.vps_start", "cloud", RISKY, "POST /v1/vps/server/{id}/start", "запуск"),
    Op("cloud.vps_rescue", "cloud", RISKY, "POST /v1/vps/server/{id}/rescue", "режим восстановления: простой"),
    Op("cloud.snapshot_create", "cloud", RISKY, "POST /v1/vps/snapshot", "снимок: платно"),
    Op("cloud.snapshot_restore", "cloud", RISKY, "POST /v1/vps/snapshot/{sid}/restore", "откат диска: потеря данных"),
    Op("cloud.backup_restore", "cloud", RISKY, "POST /v1/vps/{id}/backup/{copy}/server", "откат сервера из копии: потеря данных"),
    Op("cloud.vps_configuration", "cloud", RISKY, "PUT /v1/vps/server/{id}/configuration", "смена тарифа: деньги"),
    Op("cloud.vps_reinstall", "cloud", RISKY, "POST /v1/vps/server/{id}/reinstall", "переустановка: потеря данных"),
    Op("cloud.vps_remove", "cloud", RISKY, "POST /v1/vps/server/{id}/remove", "удаление сервера"),
    Op("cloud.ssh_key_attach", "cloud", RISKY, "POST /v1/vps/{id}/sshKey/{key}", "доступ root: не трогаем (решение 60)"),
    Op("cloud.vps_password", "cloud", RISKY, "PUT /v1/vps/{id}/password", "сброс пароля root: не трогаем (решение 60)"),
    Op("cloud.ssh_access", "cloud", RISKY, "PUT /v1/vps/{id}/ssh/access", "доступ SSH Beget: не трогаем (решение 60)"),
    Op("hosting.backup_restore", "hosting", RISKY, "backup/restoreFile", "восстановление файлов хостинга поверх текущих"),
]
OPS_BY_NAME = {o.name: o for o in OPS}
READ_OPS = [o.name for o in OPS if o.cls == READ]


# ---------- исполнитель с журналом ----------

class Journal:
    def __init__(self, path=None):
        self.path = path
        self.entries = []

    def write(self, **e):
        e = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **e}
        e = _scrub_tree(e)
        self.entries.append(e)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return e


def _scrub_tree(v):
    if isinstance(v, dict):
        return {k: _scrub_tree(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_scrub_tree(x) for x in v]
    if isinstance(v, str):
        return scrub(v)
    return v


class Runner:
    def __init__(self, hosting, cloud, journal, sleep=time.sleep):
        self.hosting, self.cloud, self.journal, self.sleep = hosting, cloud, journal, sleep
        self.ctx = {}
        self.calls = 0

    def _pace(self):
        if self.calls:
            self.sleep(PAUSE)
        self.calls += 1

    def run(self, name, **extra):
        op = OPS_BY_NAME.get(name)
        if op is None:
            raise Forbidden("неизвестная операция", "UNKNOWN_OP")
        if op.cls not in ALLOWED_CLASSES:
            self.journal.write(api=op.api, op=op.name, cls=op.cls, outcome="forbidden", code="NOT_ALLOWED")
            raise Forbidden(f"{op.name}: класс {op.cls} запрещен (разрешено только чтение)", "NOT_ALLOWED")
        t0 = time.monotonic()
        try:
            res = self._exec(op)
            summary = op.summary(res, self.ctx)
            return self.journal.write(api=op.api, op=op.name, cls=op.cls, outcome="ok",
                                      ms=int((time.monotonic() - t0) * 1000), summary=summary, **extra)
        except Forbidden:
            raise
        except BegetError as e:
            return self.journal.write(api=op.api, op=op.name, cls=op.cls, outcome="error", code=e.code,
                                      http=e.http, ms=int((time.monotonic() - t0) * 1000),
                                      message=MESSAGES.get(e.code, ""), **extra)

    def _exec(self, op):
        if op.api == "hosting":
            self._pace()
            return self.hosting.call(op.call, op.params)
        verb, path = op.call.split(" ", 1)
        if verb != "GET":
            raise Forbidden(f"{op.name}: облако, разрешен только GET", "NOT_ALLOWED")
        if "{id}" in path:
            path = path.replace("{id}", urllib.parse.quote(self._echo_vps_id(), safe=""))
        if "{" in path:
            raise Forbidden(f"{op.name}: неизвестный параметр пути", "NOT_ALLOWED")
        self._pace()
        res = self.cloud.get(path, op.name)
        if op.name == "cloud.vps_list":
            self._remember_vps(res)
        return res

    def _remember_vps(self, res):
        v = echo_vps(res)
        self.ctx["vps_id"] = str(v.get("id")) if v and v.get("id") else None
        remember_sensitive(self.ctx["vps_id"])  # id не печатается, маскируется и вырезается

    def _echo_vps_id(self):
        if "vps_id" not in self.ctx:
            self._pace()
            self._remember_vps(self.cloud.get("/v1/vps/server/list", "cloud.vps_list"))
        if not self.ctx["vps_id"]:
            raise BegetError(f"сервер Echo AI ({ECHO_SERVER_IP}) не найден в списке VPS", "ECHO_VPS_NOT_FOUND")
        return self.ctx["vps_id"]


# ---------- сценарии ----------

SECRET_NAMES = ("BEGET_API_LOGIN", "BEGET_LOGIN", "BEGET_API_PASSWORD", "BEGET_CLOUD_PASSWORD")


def secrets_report():
    r = {n: ("задан" if _env(n) else "не задан") for n in SECRET_NAMES}
    if _env("BEGET_API_LOGIN") and _env("BEGET_LOGIN"):  # сравнение без вывода значений
        r["BEGET_API_LOGIN и BEGET_LOGIN"] = "совпадают" if _env("BEGET_API_LOGIN") == _env("BEGET_LOGIN") else "различаются"
    return r


def alt_login():
    """BEGET_LOGIN, если он задан и отличается от основного логина BEGET_API_LOGIN (одна запасная попытка входа)."""
    main, alt = _env("BEGET_API_LOGIN"), _env("BEGET_LOGIN")
    return alt if main and alt and alt != main else ""


def probe(runner, journal, ops=None, cloud_pw_source="BEGET_API_PASSWORD"):
    """Авторизация в обоих API раздельно и все операции чтения (или указанные)."""
    ops = ops or READ_OPS
    want_h = any(OPS_BY_NAME[o].api == "hosting" for o in ops)
    want_c = any(OPS_BY_NAME[o].api == "cloud" for o in ops)
    result = {"secrets": secrets_report(), "hosting_auth": None, "cloud_auth": None}
    done = set()
    if want_h:
        # Вход в хостинг проверяется на первых методах чтения. Не больше 2 неудачных входов (AUTH_ERROR)
        # за запуск, чтобы Beget не заблокировал адрес. При AUTH_ERROR та же операция повторяется с
        # BEGET_LOGIN, если он отличается от BEGET_API_LOGIN; при другой ошибке (метод выключен после
        # частичного восстановления API) проверяется следующий метод тем же логином.
        first = [o for o in ("hosting.account", "hosting.domains") if o in ops] or [next(o for o in ops if o.startswith("hosting."))]
        logins = [("основной", runner.hosting.login)] + ([("BEGET_LOGIN", alt_login())] if alt_login() else [])
        li, auth_failures, codes = 0, 0, []
        for name in first:
            while True:
                src, login = logins[li]
                runner.hosting.login = login
                e = runner.run(name, login=src)
                codes.append(e.get("code"))
                if e["outcome"] == "ok":
                    result["hosting_auth"] = "ok" if src == "основной" else f"ok (логин {src})"
                    break
                if e.get("code") != "AUTH_ERROR":
                    break  # метод не прошел, но не из-за входа: следующий метод тем же логином
                auth_failures += 1
                if li + 1 < len(logins) and auth_failures < 2:
                    li += 1  # повтор той же операции с запасным логином
                    continue
                break
            done.add(name)
            if result["hosting_auth"] or auth_failures >= 2:
                break
        if not result["hosting_auth"]:
            result["hosting_auth"] = next((c for c in codes if c), "ERROR")
    if want_c:
        attempts = [("основной", runner.cloud.login)]
        if alt_login():
            attempts.append(("BEGET_LOGIN", alt_login()))
        for src, login in attempts:
            t0 = time.monotonic()
            runner.cloud.login = login
            try:
                runner._pace()
                runner.cloud.auth()
                journal.write(api="cloud", op="cloud.auth", cls=READ, outcome="ok", password=cloud_pw_source,
                              login=src, ms=int((time.monotonic() - t0) * 1000))
                result["cloud_auth"] = "ok" if src == "основной" else "ok (логин BEGET_LOGIN)"
                break
            except BegetError as e:
                journal.write(api="cloud", op="cloud.auth", cls=READ, outcome="error", code=e.code, http=e.http,
                              password=cloud_pw_source, login=src, message=MESSAGES.get(e.code, ""))
                result["cloud_auth"] = e.code
                if e.code != "INCORRECT_CREDENTIALS":  # блокировка, двухфакторный вход: вторую попытку не делаем
                    break
    try:
        for name in ops:
            op = OPS_BY_NAME[name]
            if name in done:
                continue
            if op.api == "hosting" and not str(result["hosting_auth"]).startswith("ok"):
                journal.write(api="hosting", op=name, cls=op.cls, outcome="skipped", code="NO_AUTH")
                continue
            if op.api == "cloud" and not str(result["cloud_auth"]).startswith("ok"):
                journal.write(api="cloud", op=name, cls=op.cls, outcome="skipped", code="NO_AUTH")
                continue
            runner.run(name)
    finally:
        runner.cloud.logout()
    return result


def render(journal, result):
    lines = ["Секреты (только наличие): " + ", ".join(f"{k} {v}" for k, v in result["secrets"].items()),
             f"Авторизация хостинга: {result['hosting_auth'] or 'не проверялась'}",
             f"Авторизация облака: {result['cloud_auth'] or 'не проверялась'}", ""]
    for e in journal.entries:
        tail = e.get("summary") or " ".join(str(x) for x in (e.get("code"), e.get("message")) if x)
        if isinstance(tail, dict):
            tail = json.dumps(tail, ensure_ascii=False)
        lines.append(f"{e['api']:8} {e['op']:24} {e['outcome']:9} {tail}")
    return "\n".join(lines)


def render_md(journal, result):
    out = ["## Beget API: проверка (только чтение)", "",
           "| Секрет | Состояние |", "|---|---|"]
    out += [f"| `{k}` | {v} |" for k, v in result["secrets"].items()]
    out += ["", f"Авторизация хостинга: **{result['hosting_auth'] or 'не проверялась'}**; "
                f"облака: **{result['cloud_auth'] or 'не проверялась'}**", "",
            "| API | Операция | Итог | Код | HTTP | мс | Сводка |", "|---|---|---|---|---|---|---|"]
    for e in journal.entries:
        s = e.get("summary") or e.get("message") or ""
        if isinstance(s, dict):
            s = json.dumps(s, ensure_ascii=False)
        s = str(s).replace("|", "/")
        out.append(f"| {e['api']} | `{e['op']}` | {e['outcome']} | {e.get('code') or ''} | {e.get('http') or ''} | "
                   f"{e.get('ms', '')} | {s} |")
    return "\n".join(out) + "\n"


def main(argv=None, transport=None, sleep=time.sleep):
    ap = argparse.ArgumentParser(description="Beget API, только чтение (docs/BEGET-API.md)")
    ap.add_argument("--action", choices=["probe", "op", "matrix"], default="probe")
    ap.add_argument("--op", default="", help="операция чтения из реестра (для --action op)")
    ap.add_argument("--journal", default="", help="файл журнала JSON-строк")
    ap.add_argument("--summary-md", default="", help="файл, куда дописать таблицу Markdown (GITHUB_STEP_SUMMARY)")
    a = ap.parse_args(argv)

    if a.action == "matrix":
        for o in OPS:
            print(f"{o.name}\t{o.api}\t{o.cls}\t{o.call}\t{o.note}")
        return 0
    login, hosting_pw, cloud_pw, cloud_src = credentials()
    for v in (login, hosting_pw, cloud_pw):
        remember_sensitive(v)
    t = transport or Transport(sleep=sleep)
    journal = Journal(a.journal or None)
    runner = Runner(HostingClient(login, hosting_pw, t), CloudClient(login, cloud_pw, t), journal, sleep=sleep)
    if a.action == "op":
        op = OPS_BY_NAME.get(a.op)
        if op is None or op.cls != READ:
            print(f"::error::операция {a.op!r} не входит в список чтения; изменения выключены (docs/BEGET-API.md)")
            return 2
        ops = [a.op]
    else:
        ops = READ_OPS
    if not login or not (hosting_pw or cloud_pw):
        print("::error::не заданы секреты: нужен логин (BEGET_API_LOGIN или BEGET_LOGIN) и BEGET_API_PASSWORD")
        print(render(journal, {"secrets": secrets_report(), "hosting_auth": None, "cloud_auth": None}))
        return 1
    result = probe(runner, journal, ops, cloud_src)
    print(render(journal, result))
    if a.summary_md:
        with open(a.summary_md, "a", encoding="utf-8") as f:
            f.write(render_md(journal, result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
