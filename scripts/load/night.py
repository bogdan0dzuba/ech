"""Суточный сбор чисел (служба echo-token-health) на локальной базе: успевает ли он обойти всех клиентов.

Запускается настоящий вход службы token_health.main(); подменены внешние сервисы (world.Net) и часы: сетевое ожидание
прибавляется к часам, работа процессора и базы считается по-настоящему. Каждая ночь это отдельный процесс с датой,
сдвинутой libfaketime. Отчет: сколько клиентов получил каждый шаг, куда ушло время."""
import argparse
import base64
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time

from cabinet import ROOT, clear_libpq_environment, guard_network, validate_url

KEY = base64.urlsafe_b64encode(b"load-test-key-not-a-secret-32byt").decode().rstrip("=")
STEPS = {"_collect_google_site_numbers": "google", "_collect_article_results": "article_results",
         "_collect_speed": "pagespeed", "_collect_days": "days", "_collect_contribution": "contribution",
         "_collect_fresh": "fresh", "_collect_reading": "reading", "_collect_pages": "page_watch",
         "_check_pages": "page_check", "_collect_posts": "posts",
         "_search_problems": "search_problems", "run": "tokens", "_repo_health": "repo"}


def environment(raw):
    return {"PATH": os.environ.get("PATH", ""), "DATABASE_URL": raw, "PYTHONPATH": str(ROOT / "app"),
            "TOKEN_ENC_KEY": KEY, "GOOGLE_CLIENT_ID": "load", "GOOGLE_CLIENT_SECRET": "load",
            "YANDEX_CLIENT_ID": "load", "YANDEX_CLIENT_SECRET": "load", "PSI_API_KEY": "load",
            "OAUTH_STATE_KEY": "load-test-state-key-not-a-secret-000", "ECHO_WM_QUERIES": "1",
            "ECHO_SUPERADMIN_YANDEX_LOGIN": "-"}


def night(latency):
    """Один прогон службы в этом процессе."""
    guard_network()
    import world

    from echo_api import token_health

    clock = world.VirtualClock()
    clock.install()
    net = world.Net(clock.sleep, latency)
    net.install()
    alerts, spent = [], {}
    token_health.alerts.send = lambda message: alerts.append(message) or True

    def timed(name, label):
        inner = getattr(token_health, name)

        def step(*args, **kwargs):
            started = time.monotonic()
            try:
                return inner(*args, **kwargs)
            finally:
                key = args[0] if name == "_collect_yandex" else label
                spent[key] = round(spent.get(key, 0) + time.monotonic() - started, 1)
        setattr(token_health, name, step)

    for name, label in {**STEPS, "_collect_yandex": None}.items():
        timed(name, label)
    out, started, real = io.StringIO(), time.monotonic(), clock.real()
    with contextlib.redirect_stdout(out):
        code = token_health.main()
    results = {}
    for title, counts in re.findall(r"^итог ?([^:]*): (.*)$", out.getvalue(), re.M):
        results[title or "подключения"] = counts
    late = {title: int(n) for title, counts in results.items()
            for n in re.findall(r"\b(?:not_collected|not_checked)=(\d+)", counts)}
    return {"exit": code, "minutes": round((time.monotonic() - started) / 60, 1),
            "not_reached": late, "own_work_seconds": round(clock.real() - real, 1), "step_seconds": spent,
            "metrika_accounts": accounts(net, results), "results": results,
            "calls": dict(net.calls), "alerts": len(alerts), "unknown_urls": dict(net.unknown)}


def accounts(net, results):
    """Самый занятый аккаунт Метрики: принято и отвергнуто запросов; without_numbers: скольким клиентам каждый сборщик
    не дал чисел из-за предела аккаунта."""
    return {"accounts": len(net.accepted), "requests_max": max(net.accepted.values(), default=0),
            "refused": sum(net.refused.values()),
            "without_numbers": {title: int(n) for title, counts in results.items()
                                for n in re.findall(r"\baccount_limit=(\d+)", counts)}}


def run():
    clear_libpq_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--nights", type=int, default=1)
    parser.add_argument("--per-account", type=int, default=1, help="клиентов на одном аккаунте Яндекса")
    parser.add_argument("--api", type=float, default=.3, help="секунд на вызов Яндекса, Google и сайта клиента")
    parser.add_argument("--pagespeed", type=float, default=20, help="секунд на замер PageSpeed")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    raw = os.environ.get("DATABASE_URL", "")
    validate_url(raw)
    sys.path.insert(0, str(ROOT / "app"))
    import world

    if args.child:
        latency = dict.fromkeys(("oauth", "metrika", "webmaster", "google", "inspect", "site"), args.api)
        print(json.dumps(night({**latency, "pagespeed": args.pagespeed}), ensure_ascii=False))
        return
    if not 1 <= args.clients <= world.CLIENTS_MAX or min(args.nights, args.per_account) < 1:
        parser.error("Клиентов от 1 до %d, ночей и клиентов на аккаунт не меньше одного" % world.CLIENTS_MAX)
    if args.nights > 1 and not shutil.which("faketime"):
        parser.error("Для нескольких ночей нужен libfaketime (команда faketime)")
    os.environ.update(environment(raw))
    from cabinet import empty_database

    with empty_database(raw) as db:
        world.seed(db, args.clients, args.per_account)
    for n in range(args.nights):
        shift = ["faketime", "-f", f"+{n}d"] if n else []
        command = [*shift, sys.executable, __file__, "--child", "--api", str(args.api), "--pagespeed",
                   str(args.pagespeed)]
        done = subprocess.run(command, env=environment(raw), stdout=subprocess.PIPE, text=True, check=False)
        if done.returncode:
            raise SystemExit("ночь %d: процесс завершился с кодом %d" % (n + 1, done.returncode))
        print(json.dumps({"night": n + 1, "clients": args.clients, "per_account": args.per_account,
                          **json.loads(done.stdout)}, ensure_ascii=False),
              flush=True)


if __name__ == "__main__":
    run()
