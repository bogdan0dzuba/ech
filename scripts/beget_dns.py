#!/usr/bin/env python3
"""Управление A-записями поддоменов через Beget API (только стандартная библиотека).

Секреты берутся только из окружения: BEGET_LOGIN, BEGET_API_PASSWORD.
Скрипт никогда не печатает логин, пароль и тела запросов.

Защита:
- работает только с зонами из ALLOWED_ZONES (по умолчанию echo-ai.tech);
- меняет только записи типа A одного поддомена; корень зоны (MX, TXT, NS) не трогает.
  Кроме одиночной метки допустимы только подстановочная запись `*.<метка>` (plan, apply, check; решение 129, Issue #497)
  и проверочное имя `<метка>.<метка>` (только check, только чтение), и обе формы лишь под родителями из
  WILDCARD_PARENTS (по умолчанию только `b`);
  Beget changeRecords заменяет набор записей, поэтому при любых других записях у поддомена скрипт останавливается;
- одна запись CNAME `blog.<зона>` на `<токен>.b.echo-ai.tech` (`--cname`, живое испытание блога клиента, Issue #497)
  и только в зонах из CNAME_ZONES; записи A и прочие имена этих зон скрипт не меняет, занятое имя не трогает;
- при конфликте (другой A, CNAME и т.п.) останавливается, ничего не меняя;
- plan и check ничего не меняют.
"""
import argparse
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# api.beget.com с 28.11.2026 отвечает 301 на самого себя; рабочий адрес: cp.beget.com/api
API = os.environ.get("BEGET_API_BASE", "https://cp.beget.com/api/").rstrip("/") + "/"
if not re.match(r"^https://[a-z0-9.-]+\.beget\.com/", API):
    raise SystemExit("BEGET_API_BASE должен быть https-адресом на beget.com")
COOKIE_RE = re.compile(r"document\.cookie\s*=\s*['\"]([^'\";]+)")
LABEL_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")  # только fullmatch: `$` пропускал бы перевод строки в конце
ZONE_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}$")
AUTH_NS = ["ns1.beget.com", "ns2.beget.com"]
PUBLIC_NS = ["1.1.1.1", "8.8.8.8"]
ZONE_NS = {*AUTH_NS, "ns1.beget.pro", "ns2.beget.pro", "ns1.beget.ru", "ns2.beget.ru"}  # как beget в echo_api.domain_info.NS_TABLE
# родители, под которыми допустимы `*.<родитель>` и (только check) `<проба>.<родитель>`; b.echo-ai.tech: цель CNAME блога клиента
WILDCARD_PARENTS = {p.strip() for p in os.environ.get("ALLOWED_WILDCARD_PARENTS", "b").split(",") if p.strip()}
# чужие для echo-ai.tech зоны нашего аккаунта Beget, где можно поставить только CNAME блога (тестовый домен владельца)
CNAME_ZONES = {z.strip() for z in os.environ.get("CNAME_ZONES", "chuikoff-partners.ru").split(",") if z.strip()}
CNAME_TARGET_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.b\.echo-ai\.tech")
BEGET_HOSTS = (".beget.com", ".beget.ru")


class DnsError(Exception):
    def __init__(self, text, code=""):
        super().__init__(text)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Редиректы не следуем: пароль не должен уйти на другой адрес; код и Location покажем в ошибке."""
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(_NoRedirect)


def secrets():
    login = os.environ.get("BEGET_LOGIN", "").strip()
    pw = os.environ.get("BEGET_API_PASSWORD", "").strip()
    if not login or not pw:
        raise DnsError("Не заданы секреты BEGET_LOGIN и BEGET_API_PASSWORD")
    return login, pw


def scrub(text):
    for v in (os.environ.get("BEGET_LOGIN", ""), os.environ.get("BEGET_API_PASSWORD", "")):
        if v:
            text = text.replace(v, "***")
    return text


def _post_direct(method, body):
    """POST; перед API стоит проверка Beget: страница ставит cookie через JS, повторяем с ней (до 3 раз). Одобрено владельцем 08.12.2026."""
    cookie = ""
    for _ in range(3):
        headers = {"User-Agent": "echo-ai-dns/1.0"}
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(API + method, data=body, headers=headers)
        try:
            with OPENER.open(req, timeout=30) as r:
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            snippet = ""
            try:
                snippet = scrub(e.read(300).decode("utf-8", "replace")).replace("\n", " ")
            except Exception:
                pass
            loc = e.headers.get("Location") if getattr(e, "headers", None) else None
            loc = f"; Location: {scrub(loc)}" if loc else ""
            raise DnsError(f"{method}: HTTP {e.code} {scrub(str(e.reason))}{loc}; ответ: {snippet or 'пусто'}")
        except urllib.error.URLError as e:
            raise DnsError(scrub(f"{method}: нет соединения ({type(e.reason).__name__}: {e.reason})"))
        except Exception as e:
            raise DnsError(scrub(f"{method}: запрос не удался ({type(e).__name__})"))
        try:
            return json.loads(raw)
        except ValueError:
            m = COOKIE_RE.search(raw)
            if not m:
                raise DnsError(scrub(f"{method}: ответ не JSON: {raw[:200]!r}"))
            cookie = m.group(1)
    raise DnsError(f"{method}: проверка Beget не пройдена за 3 попытки")


def call(method, data=None):
    """POST-запрос к Beget API, возвращает result."""
    login, pw = secrets()
    body = urllib.parse.urlencode({
        "login": login, "passwd": pw,
        "input_format": "json", "output_format": "json",
        "input_data": json.dumps(data or {}),
    }).encode()
    resp = _post_direct(method, body)
    if resp.get("status") != "success":
        raise DnsError(scrub(f"{method}: ошибка API: {resp.get('error_text') or resp.get('error_code')}"))
    ans = resp.get("answer", {})
    if ans.get("status") != "success":
        errs = ans.get("errors") or [{"error_text": "неизвестно"}]
        text = "; ".join(str(e.get("error_text", e)) for e in errs)
        first = errs[0] if isinstance(errs[0], dict) else {}
        raise DnsError(scrub(f"{method}: {text}"), str(first.get("error_code") or ""))
    return ans.get("result")


def is_wildcard(name):
    return name.startswith("*.")


def parent_of(name):
    """Одиночная метка -> сама; `*.b` и `проба.b` -> `b` (поддомен, который Beget должен знать)."""
    return name.split(".", 1)[1] if "." in name else name


def check_name(n, action):
    """Допустимые формы имени (без зоны): метка; `*.p` для plan/apply/check; `проба.p` только для check."""
    if LABEL_RE.fullmatch(n):
        return
    head, dot, parent = n.partition(".")
    if dot and parent in WILDCARD_PARENTS and LABEL_RE.fullmatch(parent):
        if head == "*":
            return
        if action == "check" and LABEL_RE.fullmatch(head):
            return
    raise DnsError(f"Недопустимое имя поддомена {n!r}: нужна одна метка a-z, 0-9, дефис; "
                   f"допустимо также `*.<родитель>` ({', '.join(sorted(WILDCARD_PARENTS))}) и для check `<проба>.<родитель>`; "
                   "корень зоны менять нельзя")


def validate(zone, names, ip, allowed, action="plan"):
    if not ZONE_RE.match(zone) or zone not in allowed:
        raise DnsError(f"Зона {zone!r} не входит в разрешенные: {', '.join(sorted(allowed))}")
    try:
        if ipaddress.ip_address(ip).version != 4:
            raise ValueError
    except ValueError:
        raise DnsError(f"Некорректный IPv4: {ip!r}")
    if not names:
        raise DnsError("Не указаны поддомены")
    for n in names:
        check_name(n, action)
    for n in names:  # родитель и его `*` в одном запуске: план считается до записи, узел создавался бы дважды
        if is_wildcard(n) and parent_of(n) in names:
            raise DnsError(f"В одном запуске нельзя указывать {n!r} и его родителя {parent_of(n)!r}: запустите по отдельности")
    return [f"{n}.{zone}" for n in names]


def validate_cname(zone, names, target):
    """Режим CNAME: только имя blog в тестовой зоне, цель только `<токен>.b.echo-ai.tech`."""
    if not ZONE_RE.fullmatch(zone) or zone not in CNAME_ZONES:
        raise DnsError(f"Зона {zone!r} не входит в зоны для CNAME: {', '.join(sorted(CNAME_ZONES))}")
    if names != ["blog"]:
        raise DnsError("В режиме CNAME разрешено только имя blog; корень и прочие имена зоны менять нельзя")
    if not CNAME_TARGET_RE.fullmatch(target):
        raise DnsError("Цель CNAME должна иметь вид <токен>.b.echo-ai.tech")
    return f"{names[0]}.{zone}"


def _value(item):
    for key in ("value", "txtdata", "exchange", "cname", "address", "nsdname", "data"):
        if isinstance(item, dict) and item.get(key):
            return str(item[key])
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


def norm_records(result):
    """-> {'A': ['ip', ...], 'other': ['CNAME', ...], 'values': {'MX': [...]}} по ответу getData. values: прежние
    значения записей не типа A (все это публичные записи DNS), чтобы их можно было вернуть руками."""
    recs = (result or {}).get("records") or {}
    a, other, values = [], [], {}
    for typ, items in recs.items():
        if not items:
            continue
        if typ == "A":
            a += [str(i.get("value") or i.get("address")) for i in items]
        else:
            other.append(typ)
            values[typ] = sorted(_value(i) for i in items)
    return {"A": sorted(a), "other": sorted(other), "values": values}


def get_state(fqdn):
    """Состояние имени. None только если имени нет ни в списке поддоменов, ни в DNS Beget, ни в ответе ns1/ns2.beget.com.

    Имя может жить в DNS без сущности «поддомен» (так владелец добавил app и api 08.12.2026: getSubdomainList
    их не возвращает, а записи отвечают). Тогда state помечается outside=True и скрипт его не меняет.
    """
    subs = call("domain/getSubdomainList") or []
    if any(d.get("fqdn") == fqdn for d in subs):
        st = norm_records(call("dns/getData", {"fqdn": fqdn}))
        st["outside"] = False
        return st
    try:
        st = norm_records(call("dns/getData", {"fqdn": fqdn}))
    except DnsError as e:
        if e.code != "METHOD_FAILED":  # сбой, лимит, неверные данные: не считать имя отсутствующим
            raise
        st = None
    if st is not None and (st["A"] or st["other"]):
        st["outside"] = True
        return st
    auth = auth_answers(fqdn)
    if auth:
        return {"A": auth, "other": [], "values": {}, "outside": True}
    return None


def auth_answers(fqdn):
    """A-записи имени по ns1/ns2.beget.com; пустой список только если оба сервера авторитетно (флаг aa) ответили
    NXDOMAIN. Нет dig, таймаут, иной статус, ответ без aa или непонятный ответ: DnsError (план останавливается,
    ничего не создается). NOERROR без записи A (NODATA: у имени есть записи других типов) и запись не типа A
    (CNAME и т.п.) возвращаются как «?» и дают конфликт."""
    if not shutil.which("dig"):
        raise DnsError("нет dig: не проверить, существует ли имя на ns1/ns2.beget.com; план остановлен")
    found = set()
    for server in AUTH_NS:
        try:
            r = subprocess.run(["dig", "+time=5", "+tries=2", "+noall", "+comments", "+answer", f"@{server}", fqdn, "A"],
                               capture_output=True, text=True, timeout=30)
        except Exception as e:  # noqa: BLE001 - таймаут, нет процесса
            raise DnsError(f"dig @{server} {fqdn}: не выполнен ({type(e).__name__}); план остановлен")
        m = re.search(r"status: ([A-Z]+)", r.stdout)
        if r.returncode != 0 or not m:
            raise DnsError(f"dig @{server} {fqdn}: нет ответа (код {r.returncode}); план остановлен")
        fl = re.search(r"^;; flags:([a-z ]*);", r.stdout, re.M)  # только строка заголовка dig
        if not fl or "aa" not in fl.group(1).split():
            raise DnsError(f"dig @{server} {fqdn}: ответ не авторитетный (нет флага aa); план остановлен")
        if m.group(1) == "NXDOMAIN":
            continue
        if m.group(1) != "NOERROR":
            raise DnsError(f"dig @{server} {fqdn}: статус {m.group(1)}; план остановлен")
        answered = False
        for line in r.stdout.splitlines():
            if not line.strip() or line.startswith(";"):
                continue
            answered = True
            parts = line.split()
            if len(parts) >= 5 and parts[3] == "A" and re.match(r"^\d+\.\d+\.\d+\.\d+$", parts[4]):
                found.add(parts[4])
            else:
                found.add("?")  # CNAME или иная запись: имя существует
        if not answered:
            found.add("?")  # NODATA: имя существует с записями других типов
    return sorted(found)


def create_subdomain(zone, name):
    domains = call("domain/getList") or []
    dom = next((d for d in domains if d.get("fqdn") == zone), None)
    if not dom:
        raise DnsError(f"Зона {zone} не найдена в аккаунте Beget")
    call("domain/addSubdomainVirtual", {"subdomain": name, "domain_id": dom["id"]})


def plan_one(zone, name, ip):
    plan = _plan_one(zone, name, ip)
    if is_wildcard(name):  # только чтение: у `*.b` смотрим и узел-родитель, apply создаст его, если нет
        pf = f"{parent_of(name)}.{zone}"
        pst = get_state(pf)
        plan["parent"] = f"{pf}: " + ("нет, apply создаст узел" if pst is None else
                                      f"есть, {describe_state(pst)}" + (f" ({describe_values(pst)})" if pst["other"] else "")
                                      + ("; apply остановится (конфликт родителя)" if parent_conflict(pst) else ""))
    return plan


def _plan_one(zone, name, ip):
    fqdn = f"{name}.{zone}"
    st = get_state(fqdn)
    if st is None:
        return {"fqdn": fqdn, "action": "create", "state": None}
    if st.get("outside"):  # имя есть в DNS, но не поддоменом Beget: скрипт такие имена не меняет
        ok = st["A"] == [ip] and not st["other"]
        return {"fqdn": fqdn, "action": "ok" if ok else "conflict", "state": st}
    if st["A"] == [ip] and not st["other"]:
        return {"fqdn": fqdn, "action": "ok", "state": st}
    if st["A"] == [ip]:
        return {"fqdn": fqdn, "action": "conflict", "state": st}
    if not st["A"] and not st["other"]:
        return {"fqdn": fqdn, "action": "set", "state": st}
    return {"fqdn": fqdn, "action": "conflict", "state": st}


def describe_state(st):
    cur = f"A={st['A'] or '-'} другие={st['other'] or '-'}"
    if st.get("outside"):
        cur += ", вне списка поддоменов Beget"
    return cur


def beget_default(typ, value):
    """Значение, которое Beget сам кладет на новый узел: MX на свои почтовые серверы и SPF со ссылкой на них."""
    v = value.strip().strip('"').lower()
    if typ == "MX":
        return v.rstrip(".").endswith(BEGET_HOSTS)
    if typ == "TXT":
        return re.fullmatch(r"v=spf1 (redirect=|include:)([a-z0-9-]+\.)*beget\.(com|ru)( [~-]all)?", v) is not None
    return False


def parent_conflict(st):
    """Узел-родитель, который `*.b` не должна задеть: имя вне списка поддоменов Beget или записи кроме A и тех MX и
    TXT, что Beget сам добавляет при создании узла (запуск dns.yml 51061149996). Любая иная запись останавливает."""
    if st.get("outside"):
        return True
    values = st.get("values", {})
    return any(not values.get(t) or not all(beget_default(t, v) for v in values[t]) for t in st["other"])


def describe_values(st):
    return "; ".join(f"{t}={v}" for t, v in sorted(st.get("values", {}).items()))


def describe(p):
    st = p["state"]
    cur = "нет записей/поддомена" if st is None else describe_state(st)
    return f"{p['fqdn']}: {p['action']} (сейчас: {cur})" + (f"; родитель {p['parent']}" if p.get("parent") else "")


def apply_one(zone, name, ip, p):
    fqdn = p["fqdn"]
    if p["action"] == "ok":
        return
    if p["action"] == "conflict":
        raise DnsError(f"Конфликт: {describe(p)}. Ничего не изменено, нужно решение человека")
    wild = is_wildcard(name)
    before = None
    if wild:
        # узел-родитель (b) должен существовать у Beget; его записи не меняем. Beget может трактовать `*.b` как `b`
        # (поддержка не доказана): поэтому родитель читается до записи, с чужими записями apply не идет, а после записи
        # родитель сверяется со снимком и при изменении ошибка называет прежние значения для ручного восстановления
        parent = f"{parent_of(name)}.{zone}"
        before = get_state(parent)
        if before is None:
            create_subdomain(zone, parent_of(name))
            before = get_state(parent) or {"A": [], "other": []}
            print(f"{parent}: узел создан (записи по умолчанию Beget: {describe_state(before)})")
        if parent_conflict(before):
            raise DnsError(f"{parent}: у родителя {describe_state(before)} ({describe_values(before)}); запись {fqdn} "
                           "могла бы их заменить. "
                           "Ничего не изменено, нужно решение человека")
        if before["other"]:  # прежние значения в журнале до записи: по ним узел восстанавливают вручную
            print(f"{parent}: записи до изменения: A={before['A']}; {describe_values(before)}")
    elif p["action"] == "create":
        create_subdomain(zone, name)
        st = get_state(fqdn) or {"A": [], "other": []}
        # у только что созданного поддомена допустима запись по умолчанию Beget
        if st["other"]:
            raise DnsError(f"{fqdn}: после создания найдены записи {st['other']}, остановка")
    call("dns/changeRecords", {"fqdn": fqdn, "records": {"A": [{"priority": 10, "value": ip}]}})
    readerr = ""
    try:
        st = get_state(fqdn)
    except DnsError as e:
        if not wild:
            raise  # настоящая причина (лимит, нет dig) не прячется за «запись не совпала»
        st, readerr = None, scrub(str(e))
    if wild:
        after = get_state(f"{parent_of(name)}.{zone}")
        same = lambda st: (st["A"], st["other"], st.get("values", {}))  # noqa: E731 - MX и TXT сверяются по значениям
        if after is None or same(after) != same(before):
            raise DnsError(f"{parent_of(name)}.{zone}: после записи {fqdn} родитель изменился: было {describe_state(before)} ({describe_values(before)}), "
                           f"стало {'нет записей' if after is None else describe_state(after)}. Нужно восстановить вручную")
    if not st or st["A"] != [ip]:
        if wild:  # Beget мог принять запись, но не отдать ее по имени с `*`: решает check по DNS, а не чтение API
            raise DnsError(f"{fqdn}: запись отправлена, но чтение через API ее не подтвердило" + (f" ({readerr})" if readerr else "") +
                           "; запустите check с проверочным именем")
        raise DnsError(f"{fqdn}: после изменения запись не совпала с ожидаемой")


def cname_matches(st, target):
    """У имени ровно одна запись, и это нужный CNAME (Beget может вернуть цель с точкой в конце)."""
    return (st is not None and not st["A"] and st["other"] == ["CNAME"]
            and [v.rstrip(".").lower() for v in st["values"]["CNAME"]] == [target])


def plan_cname(fqdn, target):
    """create: имени нет нигде; ok: нужная запись уже стоит; иначе conflict, такое имя скрипт не меняет."""
    st = get_state(fqdn)
    action = "create" if st is None else "ok" if cname_matches(st, target) else "conflict"
    return {"fqdn": fqdn, "action": action, "state": st}


def apply_cname(zone, name, target, p):
    fqdn = p["fqdn"]
    if p["action"] == "ok":
        return
    if p["action"] == "conflict":
        raise DnsError(f"Конфликт: {describe(p)}. Ничего не изменено, нужно решение человека")
    create_subdomain(zone, name)
    print(f"{fqdn}: узел создан; если запуск остановится дальше, владелец удаляет поддомен в панели Beget, затем повтор")
    st = get_state(fqdn) or {"A": [], "other": []}
    if parent_conflict(st):  # на новом узле допустимы только записи, которые Beget кладет сам: их и заменяем
        raise DnsError(f"{fqdn}: после создания найдены записи {describe_state(st)} ({describe_values(st)}), остановка")
    call("dns/changeRecords", {"fqdn": fqdn, "records": {"CNAME": [{"priority": 10, "value": target}]}})
    st = get_state(fqdn)
    if not cname_matches(st, target):
        raise DnsError(f"{fqdn}: после изменения запись не совпала с ожидаемой: "
                       + ("нет записей" if st is None else f"{describe_state(st)} ({describe_values(st)})"))


def dig_cname(server, fqdn, rtype="CNAME"):
    """Цели CNAME (или имена NS) имени; [] записи нет; None нет ответа."""
    try:
        r = subprocess.run(["dig", "+short", "+time=5", "+tries=1", f"@{server}", fqdn, rtype],
                           capture_output=True, text=True, timeout=20)
    except Exception:  # noqa: BLE001 - таймаут, нет процесса
        return None
    if r.returncode != 0:
        return None
    return sorted(x.strip().rstrip(".").lower() for x in r.stdout.splitlines() if x.strip() and not x.startswith(";"))


def zone_ns(server, zone):
    return dig_cname(server, zone, "NS")


def require_beget_ns(zone):
    """Домен может быть в аккаунте Beget, но управляться другой службой: тогда запись в Beget никто не увидит."""
    if not shutil.which("dig"):
        raise DnsError("На раннере нет dig: не проверить, кто управляет доменом")
    for server in PUBLIC_NS:
        ns = zone_ns(server, zone)
        if not ns:
            raise DnsError(f"{zone}: {server} не назвал серверы имен домена, повторите позже. Ничего не изменено")
        if not set(ns) <= ZONE_NS:
            raise DnsError(f"{zone}: доменом управляет не Beget (серверы имен: {', '.join(ns)}), запись в Beget не "
                           "подействует. Ничего не изменено")


def show_zone(zone):
    """План: кто управляет доменом и что на нем живет сейчас (публичный DNS, значения нужны для отката смены серверов
    имен). TXT только числом: там бывают коды подтверждения. Флаги Beget: может ли аккаунт сам менять эти серверы."""
    server = PUBLIC_NS[0]
    for rtype, fqdn in (("NS", zone), ("MX", zone), ("A", zone), ("A", f"www.{zone}"), ("TXT", zone)):
        got = dig_cname(server, fqdn, rtype)
        shown = "нет ответа" if got is None else len(got) if rtype == "TXT" else ", ".join(got) or "нет записей"
        print(f"  сейчас в интернете {fqdn} {rtype}: {shown}")
    data = call("dns/getData", {"fqdn": zone}) or {}
    print("  Beget: " + ", ".join(f"{k}={data.get(k)}" for k in ("is_under_control", "is_beget_dns", "set_type")))


def check_cname(fqdn, target, wait):
    if not shutil.which("dig"):
        raise DnsError("На раннере нет dig: проверка невозможна (это не ошибка DNS)")
    deadline = time.time() + wait
    while True:
        res = {s: dig_cname(s, fqdn) for s in AUTH_NS + PUBLIC_NS}
        bad = [s for s, v in res.items() if v != [target]]
        if not bad or time.time() >= deadline:
            break
        time.sleep(20)
    for s, v in res.items():
        print(f"  dig @{s} {fqdn} CNAME: {v if v is not None else 'нет ответа'}")
    print(f"НЕ ПРОШЛО: {fqdn} не совпал на {', '.join(bad)}" if bad else f"ПРОШЛО: {fqdn} -> {target} на всех резолверах")
    return not bad


def main_cname(a, names):
    fqdn = validate_cname(a.zone, names, a.cname)
    if a.action == "check":
        return 0 if check_cname(fqdn, a.cname, a.wait) else 1
    if not any(d.get("fqdn") == a.zone for d in call("domain/getList") or []):
        raise DnsError(f"Зона {a.zone} не найдена в аккаунте Beget")
    if a.action == "plan":
        show_zone(a.zone)
    require_beget_ns(a.zone)
    p = plan_cname(fqdn, a.cname)
    print(describe(p) + (f" ({describe_values(p['state'])})" if p["state"] and p["state"]["other"] else ""))
    if a.action == "apply":
        apply_cname(a.zone, names[0], a.cname, p)
        print(f"{fqdn}: готово")
    return 0


def dig(server, fqdn):
    try:
        out = subprocess.run(["dig", "+short", "+time=5", "+tries=1", f"@{server}", fqdn, "A"],
                             capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return None
    return sorted(l.strip() for l in out.splitlines() if re.match(r"^\d+\.\d+\.\d+\.\d+$", l.strip()))


def check_dns(fqdns, ip, wait):
    if not shutil.which("dig"):
        raise DnsError("На раннере нет dig: проверка невозможна (это не ошибка DNS)")
    ok_all = True
    deadline = time.time() + wait  # один общий срок на все имена
    for fqdn in fqdns:
        while True:
            res = {s: dig(s, fqdn) for s in AUTH_NS + PUBLIC_NS}
            bad = [s for s, v in res.items() if v != [ip]]
            if not bad or time.time() >= deadline:
                break
            time.sleep(20)
        for s, v in res.items():
            print(f"  dig @{s} {fqdn}: {v if v is not None else 'нет ответа'}")
        if bad:
            ok_all = False
            print(f"НЕ ПРОШЛО: {fqdn} не совпал на {', '.join(bad)}")
        else:
            print(f"ПРОШЛО: {fqdn} -> {ip} на всех резолверах")
    return ok_all


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", choices=["plan", "apply", "check"], required=True)
    ap.add_argument("--names", required=True, help="поддомены через запятую, без зоны")
    ap.add_argument("--ip", default="159.194.252.11")
    ap.add_argument("--zone", default="echo-ai.tech")
    ap.add_argument("--wait", type=int, default=0, help="сколько секунд ждать публичные резолверы (check)")
    ap.add_argument("--cname", default="", help="цель CNAME <токен>.b.echo-ai.tech: вместо A ставится эта запись, только в CNAME_ZONES")
    a = ap.parse_args(argv)
    allowed = {z.strip() for z in os.environ.get("ALLOWED_ZONES", "echo-ai.tech").split(",") if z.strip()}
    try:
        names = list(dict.fromkeys(n.strip().lower() for n in a.names.split(",") if n.strip()))
        if a.cname:
            return main_cname(a, names)
        fqdns = validate(a.zone, names, a.ip, allowed, a.action)
        if a.action == "check":
            return 0 if check_dns(fqdns, a.ip, a.wait) else 1
        domains = call("domain/getList") or []  # предпроверка: секреты верны, зона есть
        if not any(d.get("fqdn") == a.zone for d in domains):
            raise DnsError(f"Зона {a.zone} не найдена в аккаунте Beget")
        plans = [plan_one(a.zone, n, a.ip) for n in names]
        for p in plans:
            print(describe(p))
        if a.action == "apply":
            if any(p["action"] == "conflict" for p in plans):
                raise DnsError("Есть конфликты, изменения не применялись")
            for n, p in zip(names, plans):
                apply_one(a.zone, n, a.ip, p)
                print(f"{p['fqdn']}: готово")
        return 0
    except DnsError as e:
        print(f"::error::{scrub(str(e))}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
