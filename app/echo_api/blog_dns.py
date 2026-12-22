"""Проверка DNS для блога клиента на поддомене (Issue #323, решение 90). Только стандартная библиотека.

Модуль самостоятельный: его запускает и сервер (кабинет), и Actions перед привязкой имени
(`python3 -I app/echo_api/blog_dns.py check --host blog.example.ru --ip 159.194.252.11`).

Что проверяется для имени блога `host` (два пути, решение 129; первый основной, второй запасной и для уже подключенных):
- путь CNAME: одна запись `host CNAME <токен>.b.echo-ai.tech.`; владение значит, что цель CNAME равна
  `<токен клиента>.b.echo-ai.tech` буква в букву (ни один ответивший резолвер не показал другую цель), адрес нашему
  серверу дает подстановочная запись `*.b.echo-ai.tech A <адрес>` в нашей зоне;
- путь A и TXT: TXT `_echo-blog.<host>` со значением `echo-blog-verify=<токен клиента>` (токен выдан кабинетом) и у
  `host` только A на адрес нашего сервера;
- адрес: AAAA и CNAME любого другого вида сорвут выпуск сертификата или уведут посетителей на чужой адрес, поэтому это
  проблема, а не «лишнее». Единственный допустимый CNAME это одна ступень на цель в нашей зоне (у кабинета ровно своя
  цель);
- CAA по RFC 8659, раздел 3: у имени с CNAME смотрятся CAA самой цели, а если их нет, родительские имена `host`
  (родительские имена цели не смотрятся); без CNAME ближайший набор CAA вверх от `host` (сам host, его родитель и так до
  домена из двух меток). Набор обязан разрешать letsencrypt.org, иначе Caddy не получит сертификат.

Вопросы идут напрямую к открытым рекурсивным резолверам (1.1.1.1 и 8.8.8.8 по умолчанию), а не к резолверу сервера:
так проверка не зависит от локального кэша. Ответ резолвера, в котором нет нашего вопроса, не тот идентификатор или
не тот источник, отбрасывается. Если ни один резолвер не ответил на вопрос, это «нет данных» (None), а не «записи нет».
"""
import argparse
import json
import random
import re
import socket
import struct
import sys
from dataclasses import dataclass, field

DEFAULT_RESOLVERS = ("1.1.1.1", "8.8.8.8")
TYPES = {"A": 1, "NS": 2, "CNAME": 5, "TXT": 16, "AAAA": 28, "CAA": 257}
_TYPE_NAMES = {v: k for k, v in TYPES.items()}
OWNERSHIP_PREFIX = "_echo-blog."
OWNERSHIP_VALUE = "echo-blog-verify="
CNAME_ZONE = "b.echo-ai.tech"  # зона целей CNAME: в ней подстановочная запись `*` на адрес сервера
_TARGET_LABEL = re.compile(r"[a-z0-9]{1,63}")
ACME_CA = "letsencrypt.org"
MAX_NAME = 253
_MAX_JUMPS = 16
_MAX_RECORDS = 64  # ответ с тысячами записей не разбираем: нам нужны единицы


class DnsError(Exception):
    """Один резолвер не дал годного ответа (причина: короткий код, значения записей не попадают в текст)."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Record:
    rtype: str  # A, NS, AAAA, CNAME, TXT, CAA
    value: object  # A/AAAA: адрес строкой; NS и CNAME: имя; TXT: строка; CAA: (флаги, тег, значение)
    owner: str | None = field(default=None, compare=False)  # чье имя запись (у разобранного ответа всегда есть)


@dataclass(frozen=True)
class Answer:
    rcode: int  # 0 NOERROR, 3 NXDOMAIN
    records: tuple


# ---------- разбор и сборка сообщений ----------


def encode_name(name):
    name = name.rstrip(".").lower()
    if not name or len(name) > MAX_NAME:
        raise DnsError("bad_name")
    out = bytearray()
    for label in name.split("."):
        raw = label.encode("ascii", "strict") if label.isascii() else b""
        if not raw or len(raw) > 63:
            raise DnsError("bad_name")
        out.append(len(raw))
        out += raw
    out.append(0)
    return bytes(out)


def build_query(name, rtype, qid):
    header = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)  # RD: нужна рекурсия
    return header + encode_name(name) + struct.pack(">HH", TYPES[rtype], 1)


def _read_name(data, pos):
    """Имя с учетом сжатия: (имя, позиция после имени). Указатель только назад, переходов не больше _MAX_JUMPS."""
    labels = []
    end = None
    jumps = 0
    while True:
        if pos >= len(data):
            raise DnsError("bad_reply")
        length = data[pos]
        if length & 0xC0 == 0xC0:
            if pos + 1 >= len(data):
                raise DnsError("bad_reply")
            target = ((length & 0x3F) << 8) | data[pos + 1]
            if end is None:
                end = pos + 2
            jumps += 1
            if jumps > _MAX_JUMPS or target >= pos:
                raise DnsError("bad_reply")
            pos = target
            continue
        if length & 0xC0:
            raise DnsError("bad_reply")
        pos += 1
        if length == 0:
            break
        if pos + length > len(data):
            raise DnsError("bad_reply")
        label = data[pos:pos + length].decode("ascii", "replace").lower()
        if "." in label:
            raise DnsError("bad_reply")  # точка внутри метки при склейке в имя стала бы границей другой метки
        labels.append(label)
        pos += length
        if sum(len(x) + 1 for x in labels) > MAX_NAME + 1:
            raise DnsError("bad_reply")
    return ".".join(labels), (pos if end is None else end)


def parse_response(data, qid, name, rtype):
    """Разбор ответа на наш вопрос. TC (обрезан) = DnsError("truncated"): вызывающий повторит по TCP."""
    if len(data) < 12:
        raise DnsError("bad_reply")
    rid, flags, qd, an, _ns, _ar = struct.unpack(">HHHHHH", data[:12])
    if rid != qid or not flags & 0x8000 or flags & 0x7800:  # не ответ, не наш идентификатор или не обычный запрос
        raise DnsError("bad_reply")
    if flags & 0x0200:
        raise DnsError("truncated")
    rcode = flags & 0x000F
    if rcode not in (0, 3):
        raise DnsError("rcode_%d" % rcode)
    if qd != 1:
        raise DnsError("bad_reply")
    qname, pos = _read_name(data, 12)
    if pos + 4 > len(data):
        raise DnsError("bad_reply")
    qtype, qclass = struct.unpack(">HH", data[pos:pos + 4])
    pos += 4
    if qname != name.rstrip(".").lower() or qtype != TYPES[rtype] or qclass != 1:
        raise DnsError("bad_reply")  # ответ на другой вопрос (подмена или перепутанный ответ)
    if an > _MAX_RECORDS:
        raise DnsError("bad_reply")
    records = []
    for _ in range(an):
        owner, pos = _read_name(data, pos)
        if pos + 10 > len(data):
            raise DnsError("bad_reply")
        t, cls, _ttl, rdlen = struct.unpack(">HHIH", data[pos:pos + 10])
        pos += 10
        if pos + rdlen > len(data):
            raise DnsError("bad_reply")
        rdata_at, rdata = pos, data[pos:pos + rdlen]
        pos += rdlen
        kind = _TYPE_NAMES.get(t)
        if cls != 1 or kind is None:
            continue  # чужие типы (RRSIG и др.) не нужны
        records.append(Record(kind, _parse_rdata(kind, data, rdata_at, rdata), owner))
    return Answer(rcode, tuple(records))


def _parse_rdata(kind, data, at, rdata):
    if kind == "A":
        if len(rdata) != 4:
            raise DnsError("bad_reply")
        return socket.inet_ntop(socket.AF_INET, rdata)
    if kind == "AAAA":
        if len(rdata) != 16:
            raise DnsError("bad_reply")
        return socket.inet_ntop(socket.AF_INET6, rdata)
    if kind in ("CNAME", "NS"):  # NS нужен определению провайдера домена (echo_api.domain_info, Issue #496)
        return _read_name(data, at)[0]
    if kind == "TXT":
        parts, i = [], 0
        while i < len(rdata):
            n = rdata[i]
            if i + 1 + n > len(rdata):
                raise DnsError("bad_reply")
            parts.append(rdata[i + 1:i + 1 + n])
            i += 1 + n
        return b"".join(parts).decode("utf-8", "replace")
    # CAA: флаги (1 байт), длина тега (1 байт), тег, значение до конца
    if len(rdata) < 2 or 2 + rdata[1] > len(rdata):
        raise DnsError("bad_reply")
    taglen = rdata[1]
    tag = rdata[2:2 + taglen].decode("ascii", "replace").lower()
    return (rdata[0], tag, rdata[2 + taglen:].decode("utf-8", "replace"))


# ---------- транспорт ----------


def udp_exchange(server, payload, timeout):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.connect((server, 53))  # connect отбрасывает ответы с чужого адреса
        s.send(payload)
        return s.recv(4096)


def tcp_exchange(server, payload, timeout):
    with socket.create_connection((server, 53), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall(struct.pack(">H", len(payload)) + payload)
        head = _recv_exact(s, 2)
        return _recv_exact(s, struct.unpack(">H", head)[0])


def _recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise DnsError("closed")
        buf += chunk
    return buf


class Resolver:
    """lookup(name, rtype) -> {сервер: Answer или DnsError}. Транспорт подменяется в тестах."""

    def __init__(self, servers=DEFAULT_RESOLVERS, timeout=3.0, udp=udp_exchange, tcp=tcp_exchange, rng=None):
        self.servers = tuple(servers)
        self.timeout = timeout
        self._udp, self._tcp = udp, tcp
        self._rng = rng or random.SystemRandom()

    def _one(self, server, name, rtype):
        qid = self._rng.randrange(65536)
        try:
            query = build_query(name, rtype, qid)
            try:
                return parse_response(self._udp(server, query, self.timeout), qid, name, rtype)
            except DnsError as e:
                if e.code != "truncated":
                    raise
            return parse_response(self._tcp(server, query, self.timeout), qid, name, rtype)
        except DnsError as e:
            return e
        except OSError:  # таймаут, сеть недоступна, отказ в соединении
            return DnsError("network")

    def lookup(self, name, rtype):
        return {s: self._one(s, name, rtype) for s in self.servers}


# ---------- проверка блога ----------


@dataclass
class DnsCheck:
    """ownership: True (токен найден), False (резолверы ответили, токена нет), None (нет данных).
    method: путь подтверждения при ownership True.
    problems: коды проблем с адресом, CNAME, AAAA и CAA; None, если ответов для проверки адреса не было."""

    ownership: bool | None = None
    method: str | None = None  # чем подтверждено владение: "txt" или "cname" (None, если не подтверждено)
    problems: list | None = None
    detail: dict = field(default_factory=dict)

    @property
    def status(self):
        if self.problems is None:
            return None
        return "ok" if not self.problems else "problem"


def _answers(results):
    return [a for a in results.values() if isinstance(a, Answer)]


def caa_allows(records):
    """Набор CAA разрешает letsencrypt.org для обычного имени? Нет тегов issue = ограничений нет."""
    issue = [v for (_f, tag, v) in records if tag == "issue"]
    if not issue:
        return True
    for value in issue:
        if value.split(";", 1)[0].strip().lower() == ACME_CA:
            return True
    return False


CAA_KNOWN = ("issue", "issuewild", "iodef", "issuemail", "issuevmc")  # теги, которые понимает Let's Encrypt


# чинить нам, а не клиенту (решение 129): запись клиента на месте, а наше имя не готово
TEAM_PROBLEMS = frozenset({"cname_target_missing", "cname_target_wrong", "target_caa_blocks"})


def caa_problems(records):
    """Что в наборе CAA не даст выпустить сертификат. caa_critical: тег центру незнаком и помечен критическим, тогда он
    обязан отказать (RFC 8659, раздел 4.1). Кроме 128 Let's Encrypt считает пометкой и 1 (boulder, va/caa.go)."""
    critical = any(tag not in CAA_KNOWN and flags & (128 | 1) for flags, tag, _value in records)
    return ({"caa_critical"} if critical else set()) | (set() if caa_allows(records) else {"caa_blocks"})


def parent_names(host):
    """host, его родитель и так далее, пока остается не меньше двух меток (домен вида example.ru, не зона ru)."""
    labels = host.split(".")
    return [".".join(labels[i:]) for i in range(len(labels) - 1)]


def cname_target(token):
    """Цель CNAME клиента: `<токен>.b.echo-ai.tech` (токен 128 бит строчными шестнадцатеричными, метка 32 знака)."""
    return "%s.%s" % (token, CNAME_ZONE)


def is_zone_target(value):
    """Цель одна метка внутри нашей зоны (проверка перед доставкой, где токена нет)."""
    label, _, rest = str(value).partition(".")
    return rest == CNAME_ZONE and bool(_TARGET_LABEL.fullmatch(label))


def _cname_state(records, host, allowed):
    """None: в ответе нет CNAME. "ok": ровно одна запись CNAME имени host на допустимую цель.
    "other": другая цель, цепочка из нескольких ступеней или запись чужого имени."""
    cnames = [r for r in records if r.rtype == "CNAME"]
    if not cnames:
        return None
    if len(cnames) == 1 and cnames[0].owner == host and allowed(cnames[0].value):
        return "ok"
    return "other"


def _ownership(host, token, resolver):
    """(владение, путь). Владение True: токен найден (TXT или CNAME), False: резолверы ответили на оба вопроса и токена
    нет, None: нет данных. Путь "txt" или "cname" только при True; TXT смотрится первым, при его совпадении CNAME
    не спрашивается.

    CNAME принимается только как точное совпадение цели с токеном этого клиента; если хоть один ответивший резолвер
    показал другую цель, запись не засчитывается (запись другого клиента, чужая цепочка или устаревший кэш)."""
    txt = _answers(resolver.lookup(OWNERSHIP_PREFIX + host, "TXT"))
    want = OWNERSHIP_VALUE + token
    if any(r.rtype == "TXT" and r.value.strip() == want for a in txt for r in a.records):
        return True, "txt"
    cname = _answers(resolver.lookup(host, "CNAME"))
    target = cname_target(token)
    seen = [r.value for a in cname for r in a.records if r.rtype == "CNAME" and r.owner == host]
    if target in seen and all(v == target for v in seen):
        return True, "cname"
    return (False if txt and cname else None), None


def _caa_walk(resolver, names):
    """Первый непустой набор CAA среди names по порядку: (известно, набор найден, его проблемы `caa_problems`).
    Известно False, если на вопрос об очередном имени не ответил ни один резолвер."""
    for name in names:
        got = _answers(resolver.lookup(name, "CAA"))
        if not got:
            return False, False, set()
        found = [r.value for a in got for r in a.records if r.rtype == "CAA"]
        if found:
            return True, True, caa_problems(found)
    return True, False, set()


def check_dns(host, ip, token, resolver):
    """Проверка по правилам модуля. token=None: владение не проверяется, а CNAME допускается на любую цель нашей зоны
    (проверка перед привязкой имени в Actions, где токена нет: владение уже подтвердил кабинет)."""
    res = DnsCheck()
    if token is not None:
        own = cname_target(token)
        allowed = lambda v: v == own  # noqa: E731 - у кабинета допустима только цель этого клиента
        res.ownership, res.method = _ownership(host, token, resolver)
    else:
        allowed = is_zone_target
    # адрес: A и CNAME одним вопросом (резолвер сам идет по CNAME и отдает всю цепочку), AAAA отдельно
    a_res = _answers(resolver.lookup(host, "A"))
    aaaa_res = _answers(resolver.lookup(host, "AAAA"))
    if not a_res or not aaaa_res:
        return res
    problems = set()
    target = None  # цель CNAME, если имя блога направлено нашей записью
    for a in a_res:
        addrs = {r.value for r in a.records if r.rtype == "A"}
        state = _cname_state(a.records, host, allowed)
        if state == "other":
            problems.add("cname_present")
        elif state == "ok":
            target = next(r.value for r in a.records if r.rtype == "CNAME")
        if not addrs:
            # CNAME наш, а адреса нет: подстановочной записи нашей зоны нет, это не вина клиента
            problems.add("cname_target_missing" if state == "ok" else "a_missing")
        elif addrs != {ip}:
            # CNAME наш, а подстановочная запись нашей зоны ведет не на наш адрес: сменился адрес сервера, а зона нет
            problems.add("cname_target_wrong" if state == "ok" else "a_wrong")
    for a in aaaa_res:
        if _cname_state(a.records, host, allowed) == "other":
            problems.add("cname_present")
        if any(r.rtype == "AAAA" for r in a.records):
            problems.add("aaaa_present")
    # CAA (RFC 8659, раздел 3): у имени с CNAME сначала CAA цели, при пустом наборе родители имени host (родители
    # цели не смотрятся); у имени без CNAME первый непустой набор вверх от host. Недоступность запроса = нет данных
    # о CAA (проверка адреса остается).
    names = parent_names(host)
    if target is not None:
        caa_known, found, blocked = _caa_walk(resolver, [target])
        if caa_known and found:
            if blocked:
                problems.add("target_caa_blocks")
        elif caa_known:
            # у цели набора CAA нет: вопрос идет к родителям имени host (сам host со своим CNAME набора иметь не может)
            caa_known, _found, blocked = _caa_walk(resolver, names[1:])
            problems |= blocked
    else:
        caa_known, _found, blocked = _caa_walk(resolver, names)
        problems |= blocked
    res.detail["caa_checked"] = caa_known
    if not caa_known and not problems:
        return res  # адрес проверен, CAA нет данных: общий итог «нет данных», а не «все в порядке»
    res.problems = sorted(problems)
    return res


def _main(argv):
    ap = argparse.ArgumentParser(prog="blog_dns.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="проверить адрес, CNAME, AAAA и CAA имени блога (без владения)")
    c.add_argument("--host", required=True)
    c.add_argument("--ip", required=True)
    c.add_argument("--resolvers", default=",".join(DEFAULT_RESOLVERS))
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    res = check_dns(args.host, args.ip, None, Resolver(tuple(x for x in args.resolvers.split(",") if x)))
    print(json.dumps({"status": res.status, "problems": res.problems}, ensure_ascii=False))
    return {"ok": 0, "problem": 1, None: 3}[res.status]  # 3: нет данных, привязывать имя нельзя


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
