"""Служба echo-ai-bots: счет роботов нейросетей на блогах клиентов (Issue #611, решение 152 предв., docs/AI-BOTS.md).

`python -m echo_api.ai_bots_service`. Caddy шлет записи журнала доступа блогов (только запросы известных роботов, см.
ops/Caddyfile, log_skip) датаграммами UDP на 127.0.0.1:9124. Служба держит счет в памяти и раз в 5 минут:
проверяет адреса (диапазоны издателей, для Яндекса обратная запись DNS), сворачивает в агрегаты без адресов и
прибавляет их в базе (ai_bot_visit), пишет состояние (ai_bot_collector). Диапазоны загружаются раз в сутки и
хранятся в каталоге состояния (это адреса издателей, не посетителей). Смена релиза (/opt/echo/current) завершает
службу после записи, systemd запускает ее уже на новом коде.

В журнал службы (journald) пишутся только числа и коды ошибок: ни адреса, ни строки агента, ни пути.
Запись в базу не удалась: счет остается в памяти до следующей попытки (не больше предела ключей).
"""
from __future__ import annotations

import json
import logging
import os
import signal
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime

import httpx

from echo_api import ai_bots, ai_bots_store

log = logging.getLogger("echo_api.ai_bots_service")

FLUSH_SEC = 300
RANGES_SEC = 86400
RANGES_RETRY_SEC = 3600
MAX_RANGES_BYTES = 4 * 1024 * 1024
RDNS_TTL = 86400
RDNS_BUDGET_SEC = 20
RDNS_MAX_PER_FLUSH = 200


def _listen_addr() -> tuple[str, int]:
    host, _, port = os.getenv("ECHO_AI_BOTS_LISTEN", "127.0.0.1:9124").rpartition(":")
    if host not in ("127.0.0.1", "::1"):
        raise SystemExit("ECHO_AI_BOTS_LISTEN: только 127.0.0.1 или ::1")
    return host, int(port)


class RangeStore:
    """Диапазоны издателей: загрузка, кэш на диске, состояние для базы (без адресов посетителей)."""

    def __init__(self, state_dir: str, fetch=None):
        self.path = os.path.join(state_dir, "ranges.json")
        self.ranges = ai_bots.Ranges()
        self.status: dict = {}
        self.fetch = fetch or self._fetch

    def load_cache(self) -> None:
        try:
            with open(self.path, "rb") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        for key, item in (data if isinstance(data, dict) else {}).items():
            if key not in ai_bots.SOURCES or not isinstance(item, dict):
                continue
            try:
                prefixes = [{"ipv6Prefix" if ":" in str(n) else "ipv4Prefix": str(n)} for n in item["prefixes"]]
                nets = ai_bots.parse_ranges(json.dumps({"prefixes": prefixes}).encode())
                self.ranges.nets[key], self.ranges.loaded_at[key] = nets, float(item["loaded_at"])
                self.status[key] = {"ok": True, "loaded_at": _iso(float(item["loaded_at"])), "prefixes": len(nets),
                                    "from": "cache"}
            except (KeyError, TypeError, ValueError):
                continue

    @staticmethod
    def _fetch(url: str) -> bytes:
        with httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": "echo-ai-bots/1"}) as c:
            with c.stream("GET", url) as r:
                if r.status_code != 200 or r.url.scheme != "https":
                    raise ValueError("http_%d" % r.status_code)
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > MAX_RANGES_BYTES:
                        raise ValueError("too_big")
                return bytes(buf)

    def refresh(self, now: float) -> int:
        """Загрузить все источники. Сбой источника оставляет прежние (кэш) диапазоны; возвращает число сбоев."""
        failed = 0
        for key, url in ai_bots.SOURCES.items():
            try:
                nets = ai_bots.parse_ranges(self.fetch(url))
            except Exception as exc:  # сеть, формат, размер: код ошибки в состояние, адресов нет
                failed += 1
                prev = self.status.get(key, {})
                self.status[key] = {"ok": False, "error": _code(exc), "loaded_at": prev.get("loaded_at"),
                                    "prefixes": prev.get("prefixes", 0)}
                continue
            self.ranges.nets[key], self.ranges.loaded_at[key] = nets, now
            self.status[key] = {"ok": True, "loaded_at": _iso(now), "prefixes": len(nets)}
        self._save()
        return failed

    def _save(self) -> None:
        data = {k: {"loaded_at": self.ranges.loaded_at[k], "prefixes": [str(n) for n in self.ranges.nets[k]]}
                for k in self.ranges.nets}
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("кэш диапазонов не записан: %s", type(exc).__name__)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat()


def _code(exc: Exception) -> str:
    return (str(exc) if isinstance(exc, ValueError) and str(exc)[:5] in ("http_", "too_b", "no pr") else
            type(exc).__name__)[:40]


def rdns_check(ip: str, suffixes: tuple[str, ...]) -> bool | None:
    """Обратная запись DNS и прямая проверка (способ Яндекса). True/False ответ DNS, None: DNS не ответил."""
    try:
        name, aliases, _ = socket.gethostbyaddr(ip)
    except socket.herror as exc:
        return False if exc.errno in (1, 4) else None  # HOST_NOT_FOUND, NO_DATA: записи нет
    except OSError:
        return None
    names = [name, *aliases]
    if not ai_bots.rdns_matches(names, suffixes):
        return False
    for n in names:
        if not ai_bots.rdns_matches([n], suffixes):
            continue
        try:
            addrs = {str(ai[4][0]).split("%", 1)[0] for ai in socket.getaddrinfo(n, None)}
        except socket.gaierror as exc:
            if exc.errno in (socket.EAI_NONAME,):
                continue
            return None
        except OSError:
            return None
        if ip in addrs:
            return True
    return False


class Rdns:
    def __init__(self, check=rdns_check):
        self.check = check
        self.cache: dict = {}  # (ip, rdns-ключ) -> (итог, до какого времени); только в памяти

    def resolve(self, wanted: set, now: float) -> None:
        todo = [k for k in wanted if k not in self.cache or self.cache[k][1] < now][:RDNS_MAX_PER_FLUSH]
        for k in [k for k, (_, exp) in self.cache.items() if exp < now]:
            del self.cache[k]
        if not todo:
            return
        pool = ThreadPoolExecutor(max_workers=8)
        try:
            futs = {pool.submit(self.check, ip, ai_bots.RDNS[key]): (ip, key) for ip, key in todo}
            done, _ = wait(futs, timeout=RDNS_BUDGET_SEC)
            for f in done:
                try:
                    res = f.result()
                except Exception:  # noqa: BLE001 - сбой разбора DNS = «не ответил»
                    res = None
                if res is not None:
                    self.cache[futs[f]] = (res, now + RDNS_TTL)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def result(self, ip: str, key: str, now: float) -> bool | None:
        item = self.cache.get((ip, key))
        return item[0] if item and item[1] >= now else None


class Collector:
    def __init__(self, factory, ranges: RangeStore, rdns: Rdns | None = None, clock=time.time):
        self.factory = factory
        self.ranges = ranges
        self.rdns = rdns or Rdns()
        self.clock = clock
        self.pending = ai_bots.Pending()
        self.started_at = datetime.now(UTC)
        self.unknown_host = 0

    def feed(self, raw: bytes) -> None:
        v = ai_bots.parse_entry(raw)
        if v is not None:
            self.pending.add(v)

    def flush(self) -> dict:
        counts = self.pending.take()
        now = self.clock()
        wanted = set()
        for (_day, _host, fam, _path, ip, proxied) in counts:
            bot = ai_bots.FAMILIES.get(fam)
            if bot is not None and bot.rdns and not proxied:
                wanted.add((ip, bot.rdns))
        self.rdns.resolve(wanted, now)

        def status_of(bot, ip, proxied):
            ok = self.rdns.result(ip, bot.rdns, now) if bot.rdns else None
            return ai_bots.verify(bot, ip, proxied, self.ranges.ranges, now, ok)

        try:
            with self.factory() as db:
                hosts = ai_bots_store.host_map(db)
                pairs = {(hosts[h], d) for (d, h, *_rest) in counts if h in hosts}
                rows, unknown = ai_bots.roll_up(counts, hosts, status_of, ai_bots_store.known_paths(db, pairs))
                at = datetime.now(UTC)
                ai_bots_store.save(db, rows, at)
                self.unknown_host += unknown
                ai_bots_store.save_state(db, started_at=self.started_at, at=at, ranges=self.ranges.status,
                                         received=self.pending.received, dropped=self.pending.dropped,
                                         unknown_host=self.unknown_host)
                db.commit()
        except Exception as exc:  # база недоступна, миграция еще не применена: счет вернуть и повторить позже
            self.pending.give_back(counts)
            log.error("запись в базу не удалась (%s): счет оставлен в памяти, ключей %d",
                      type(exc).__name__, len(self.pending.counts))
            return {"saved": 0, "error": 1}
        return {"saved": len(rows), "visits": sum(counts.values()), "unknown_host": unknown}


def _release(link: str) -> str | None:
    try:
        return os.path.realpath(link, strict=True)
    except OSError:
        return None


FAIL_PAUSE_SEC = 10
SD_LISTEN_FDS_START = 3  # первый дескриптор, который передает systemd (sd_listen_fds)


def open_socket() -> socket.socket:
    """Сокет приема: готовый от systemd (echo-ai-bots.socket, LISTEN_FDS), иначе свой на ECHO_AI_BOTS_LISTEN.

    На сервере адрес держит echo-ai-bots.socket всегда, даже когда служба остановлена: датаграммы Caddy тогда копятся
    в буфере сокета или молча отбрасываются ядром. Без держателя ядро отвечает на датаграмму отказом (ECONNREFUSED), и
    Caddy при параллельных запросах пишет запись журнала целиком в свой stderr, то есть в journald (приемка PR 684).
    """
    if os.getenv("LISTEN_PID") == str(os.getpid()) and os.getenv("LISTEN_FDS") == "1":
        for k in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
            os.environ.pop(k, None)
        sock = socket.socket(fileno=SD_LISTEN_FDS_START)
        if sock.type != socket.SOCK_DGRAM:
            raise RuntimeError("сокет от systemd не UDP")
        return sock
    host, port = _listen_addr()
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    sock.bind((host, port))
    return sock


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    state_dir = os.getenv("ECHO_AI_BOTS_STATE", "/var/lib/echo-ai-bots")
    release_link = os.getenv("ECHO_AI_BOTS_RELEASE", "/opt/echo/current")
    release = _release(release_link)
    store = RangeStore(state_dir)
    store.load_cache()
    col = Collector(session_factory(), store)
    stop = {"flag": False}

    def on_term(*_):
        stop["flag"] = True

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    sock = open_socket()
    sock.settimeout(1.0)
    log.info("слушаю %s (UDP), источников диапазонов %d", "%s:%d" % sock.getsockname()[:2], len(ai_bots.SOURCES))
    next_flush = time.monotonic() + FLUSH_SEC
    fresh = [t for t in store.ranges.loaded_at.values()]
    next_ranges = time.monotonic() + (60 if len(fresh) < len(ai_bots.SOURCES) or
                                      time.time() - min(fresh) > RANGES_SEC else RANGES_SEC)
    code = 0
    while not stop["flag"]:
        try:
            raw, addr = sock.recvfrom(ai_bots.MAX_DATAGRAM + 1)
            if addr[0] in ("127.0.0.1", "::1"):
                col.feed(raw)
        except TimeoutError:
            pass
        except OSError as exc:
            log.error("прием остановлен: %s", type(exc).__name__)
            code = 1
            break
        mono = time.monotonic()
        if mono >= next_ranges:
            failed = store.refresh(time.time())
            log.info("диапазоны издателей: загружено %d из %d", len(ai_bots.SOURCES) - failed, len(ai_bots.SOURCES))
            next_ranges = mono + (RANGES_RETRY_SEC if failed else RANGES_SEC)
        if mono >= next_flush:
            r = col.flush()
            log.info("запись: %s", ", ".join("%s=%d" % kv for kv in sorted(r.items())))
            next_flush = mono + FLUSH_SEC
            if _release(release_link) != release:
                log.info("релиз сменился: перезапуск на новом коде")
                break
    r = col.flush()
    log.info("остановка, запись: %s", ", ".join("%s=%d" % kv for kv in sorted(r.items())))
    sock.close()
    return code


def run() -> int:
    """Сбой не дает частых перезапусков.

    Службу, запущенную сокетом, первая же датаграмма после выхода запускает снова (пауза RestartSec тогда не
    действует); частые срабатывания закрыли бы сокет systemd и освободили адрес.
    """
    try:
        code = main()
    except Exception as exc:  # noqa: BLE001 - любой сбой: запись в журнал службы без данных и пауза
        log.error("сбой службы: %s", type(exc).__name__)
        code = 1
    if code:
        time.sleep(FAIL_PAUSE_SEC)
    return code


if __name__ == "__main__":
    sys.exit(run())
