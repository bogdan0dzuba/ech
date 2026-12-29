"""Суточная проверка доступов к репозиторию сайта и сверка установок приложения GitHub (Issue #824, п. 1;
решение 895 (1), docs/SITE-REPO-ISOLATION.md, раздел 3; решение 131, docs/SITE-REPO.md).

Запускается из `echo-token-health` (раз в сутки) после проверки подключений Яндекса и Google.

1. **Доступы клиентов.** Для каждой строки `repo_access` в статусе `active` (клиент не остановлен полностью, решение
   140) вызывается та же проверка, что у кнопки «Проверить доступ» (`repo_access.recheck`, роль `system` в журнале):
   тот же предел частоты (одна проверка в 10 секунд на клиента: если клиент только что проверял сам, строка
   пропускается), временный сбой GitHub статус не меняет, постоянная причина (отозван ключ, удалено приложение,
   репозиторий перенесен или стал репозиторием продукта Echo AI) переводит доступ в `needs_action`. Без суточной
   проверки это было видно только при проходе публикатора, кнопке или предложении формата. Команде уходит одно
   оповещение с сайтом, кодом причины и ссылкой на клиента (без имен репозиториев).
2. **Состав установок приложения.** Сервер не может отклонить или изменить установку на GitHub, поэтому раз в сутки
   ключом приложения читает все установки (`GET /app/installations`) и состав каждой (`GET /installation/repositories`,
   ключ только с правом metadata, без содержимого): установка «All repositories» на аккаунте под охраной или
   репозиторий, который `gh_guard` не привязал бы (репозиторий продукта по номеру в любом аккаунте, репозиторий аккаунта
   под охраной вне разрешенного списка), дают оповещение команде с шагом владельцу. Привязка и запись в такие
   репозитории и так запрещены `gh_guard` перед каждой записью; сверка закрывает остаточный риск утечки закрытого ключа
   приложения (раздел 8). Имена и номера репозиториев в оповещение не пишутся, только номер установки и число.
3. **Дойдет ли правка до сайта** (`repo_reach`, Issue #1584): у кого подошел срок проверки.

Итог в строку «итог сверки репозиториев» `echo-ctl token-health-run`: только коды и числа.
"""
import logging
import time
from collections import Counter
from datetime import date, timedelta

from sqlalchemy import func, select, true

from echo_api import alert_sites, alerts, crypto, gh_guard, repo_access, repo_reach, service_hold
from echo_api import github_app as app_gh
from echo_api.models import Client, RepoAccess

log = logging.getLogger("echo.repo_health")

# сроки берутся из общего срока сборщиков чисел echo-token-health (METRICS_DEADLINE от начала прогона), поэтому малые
RECHECK_LIMIT = 120  # секунд на проверку доступов всех клиентов за прогон (одна проверка до 25 секунд)
SCAN_LIMIT = 60  # секунд на сверку установок
REACH_LIMIT = 120  # секунд, пока берем новых клиентов на проверку «дойдет ли правка до сайта» (один до 3 минут)
MAX_INSTALLATIONS = 200  # установок за прогон; больше: корзины по номеру установки, каждая раз в STALE_DAYS суток
# доступ, не проверенный дольше этого срока (а при росте числа клиентов проверка за прогон идет не по всем: обход по
# кругу от самых давних), значит, что предела RECHECK_LIMIT не хватает (Issue #1023)
STALE_DAYS = 3
# ошибки, после которых прогон считается неудачным (код 1 у echo-token-health). not_checked (не хватило времени
# прогона) сам по себе не сбой: обход по кругу, сбой это stale (доступ не проверялся дольше STALE_DAYS), корзина дня
# больше MAX_INSTALLATIONS (too_many_installations) или корзина не успела за SCAN_LIMIT (scan_timeout)
BAD = ("key_unavailable", "error", "client_failed", "alert_failed", "scan_failed", "stale",
       "too_many_installations", "scan_timeout")

STEP = ("GitHub, Settings, Applications, Echo-AI-clients, Configure: «Only select repositories» и только репозиторий "
        "статей")


def recheck_all(factory, checker: repo_access.Checker, deadline: float, notify=alerts.send) -> Counter:
    """Проверка активных доступов (п. 1). Счетчики: ok, transient, needs_action, recent (клиент проверял сам меньше
    10 секунд назад), busy, gone (отключен во время прогона), reconnect_needed (ключ не расшифровался, статус не
    меняется), key_unavailable (нет ключа шифрования: остальные не проверяются), error, not_checked (не хватило
    времени: проверим в следующих прогонах, первыми идут самые давние), stale (после прогона доступов, не проверенных
    дольше STALE_DAYS: оповещение команде)."""
    counts: Counter = Counter()
    with factory() as db:
        rows = db.execute(select(RepoAccess.client_id, Client.slug).join(Client, Client.id == RepoAccess.client_id)
                          .where(RepoAccess.status == "active",
                                 service_hold.not_held(RepoAccess.client_id, service_hold.FULL))
                          .order_by(RepoAccess.checked_at.asc().nulls_first())).all()
    broken: list[tuple] = []  # (клиент, код причины)
    tried: list = []  # клиенты, которых этот прогон пробовал проверить (в том числе с отказом без отметки времени)
    for n, (client_id, slug) in enumerate(rows):
        if time.monotonic() > deadline:
            counts["not_checked"] += len(rows) - n
            break
        tried.append(client_id)
        with factory() as db:
            try:
                row, transient = repo_access.recheck(db, checker, client_id, None, role="system")
            except repo_access.ConnectError as e:
                code = {"rate_limited": "recent", "not_connected": "gone", "busy": "busy"}.get(e.code, e.code)
                counts[code] += 1
                if code == "reconnect_needed":
                    broken.append((client_id, code))
                continue
            except crypto.KeyUnavailable:
                counts["key_unavailable"] += 1
                counts["not_checked"] += len(rows) - n - 1
                break
            except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных
                log.error("Проверка доступа к репозиторию клиента %s упала: %s", slug, type(e).__name__)
                counts["error"] += 1
                continue
            if transient is not None:
                counts["transient"] += 1
            elif row.status == "needs_action":
                counts["needs_action"] += 1
                broken.append((client_id, row.reason))
            else:
                counts["ok"] += 1
    if broken and not _tell_broken(factory, notify, broken):
        counts["alert_failed"] += 1
    if counts["not_checked"]:
        with factory() as db:
            # пробованные в этом прогоне не считаются: reconnect_needed, busy, error времени проверки не ставят, но
            # причина у них не в нехватке времени (о reconnect_needed отдельное оповещение выше)
            stale = db.scalar(select(func.count()).select_from(RepoAccess).where(
                RepoAccess.status == "active", service_hold.not_held(RepoAccess.client_id, service_hold.FULL),
                RepoAccess.client_id.not_in(tried) if tried else true(),
                func.coalesce(RepoAccess.checked_at, RepoAccess.created_at)
                < func.now() - timedelta(days=STALE_DAYS)))
        if stale:
            counts["stale"] += stale
            if not notify("Echo AI, суточная проверка доступов к репозиторию сайта не успевает: %d доступов не "
                          "проверялись дольше %d суток (за прогон не проверено %d). Поднимите RECHECK_LIMIT в "
                          "echo_api/repo_health.py." % (stale, STALE_DAYS, counts["not_checked"])):
                counts["alert_failed"] += 1
    return counts


def _tell_broken(factory, notify, broken: list[tuple]) -> bool:
    with factory() as db:
        sites = alert_sites.site_names(db, [client_id for client_id, _ in broken])
    cards = [alert_sites.Card(client_id, sites[client_id], [("Доступ не годится", code)])
             for client_id, code in broken]
    intro = ("Доступ не годится у %d клиентов. Клиент видит причину на экране «Подключение блога»; статьи в "
             "репозиторий не уходят." % len(broken),)
    return all([notify(message) for message in alert_sites.listing(
        "Echo AI, суточная проверка доступов к репозиторию сайта", ("Что случилось", "Причина"), cards,
        intro=intro, line=lambda row: "- %s: %s." % row)])


def scan_installations(gateway: app_gh.Gateway, deadline: float, notify=alerts.send,
                       today: date | None = None) -> Counter:
    """Сверка состава установок (п. 2). Счетчики: installations, guarded (на аккаунтах под охраной), whole_guarded
    (там «All repositories»), outside (репозиториев вне правил gh_guard), suspended, gone (удалена во время прогона),
    not_configured (у сервера нет ключа приложения: сверка не нужна), scan_failed, not_checked (не разобраны в этот
    прогон; не сбой сам по себе), too_many_installations (корзина дня больше MAX_INSTALLATIONS), scan_timeout
    (SCAN_LIMIT кончился раньше корзины). Установок больше MAX_INSTALLATIONS: в прогон берется корзина дня,
    `installation_id % STALE_DAYS == номер дня % STALE_DAYS`: корзина установки не зависит от их числа, порядка и
    ухода соседей, поэтому каждая разбирается раз в STALE_DAYS суток. Две последние находки уходят команде отдельным
    оповещением (шаг поднять предел), владельцу установки делать нечего."""
    counts: Counter = Counter()
    if not app_gh.configured():
        counts["not_configured"] += 1
        return counts
    try:
        items = gateway.installations()
    except app_gh.AppError as e:
        log.error("Сверка установок: список установок не прочитан (%s)", e.code)
        counts["scan_failed"] += 1
        if not notify("Echo AI, сверка установок приложения GitHub не прошла: список установок не прочитан (%s). "
                      "Повтор в следующем суточном прогоне." % e.code):
            counts["alert_failed"] += 1
        return counts
    guarded = gh_guard.guarded_accounts()
    findings: list[str] = []
    lag: list[str] = []  # отставание самой сверки: шаг у команды, не у владельца установки
    if len(items) > MAX_INSTALLATIONS:
        day = (today or date.today()).toordinal() % STALE_DAYS
        bucket = [i for i in items if i.installation_id % STALE_DAYS == day]
        counts["not_checked"] += len(items) - len(bucket)  # их корзины в другие сутки
        items = bucket
        if len(items) > MAX_INSTALLATIONS:
            counts["too_many_installations"] += 1
            counts["not_checked"] += len(items) - MAX_INSTALLATIONS
            lag.append("в корзине дня %d установок при пределе %d за прогон: поднимите MAX_INSTALLATIONS"
                       % (len(items), MAX_INSTALLATIONS))
            items = items[:MAX_INSTALLATIONS]
    for n, inst in enumerate(items):
        if time.monotonic() > deadline:
            counts["scan_timeout"] += 1
            counts["not_checked"] += len(items) - n
            lag.append("не хватило времени (SCAN_LIMIT): не разобрано установок %d" % (len(items) - n))
            break
        counts["installations"] += 1
        on_guarded = inst.account_id in guarded
        if on_guarded:
            counts["guarded"] += 1
        problems = []
        if on_guarded and inst.whole_account:
            counts["whole_guarded"] += 1
            problems.append("все репозитории аккаунта")
        if inst.suspended:
            counts["suspended"] += 1  # ключ приостановленной установки не выпускается: доступа нет
        else:
            try:
                repos = gateway.installation_repos(inst.installation_id)
            except app_gh.AppError as e:
                if e.code == app_gh.APP_REMOVED:
                    counts["gone"] += 1
                elif e.code == "too_many" and not on_guarded:
                    counts["too_many"] += 1  # клиент дал «All repositories» большого аккаунта; продукт не там
                else:
                    counts["scan_failed"] += 1
                    problems.append("состав не прочитан (%s)" % e.code)
                repos = []
            outside = sum(1 for rid, oid in repos if gh_guard.verdict(rid, oid) is not None)
            if outside:
                counts["outside"] += outside
                problems.append("репозиториев продукта или вне разрешенного списка: %d" % outside)
        if problems:
            findings.append("установка %d: %s" % (inst.installation_id, ", ".join(problems)))
    if findings and not notify("Echo AI, сверка установок приложения GitHub: %s. Шаг владельцу аккаунта: %s. Запись "
                               "в эти репозитории сервер и так не делает (gh_guard), сверка о лишнем доступе ключа "
                               "приложения." % ("; ".join(findings[:10]), STEP)):
        counts["alert_failed"] += 1
    if lag and not notify("Echo AI, сверка установок приложения GitHub не успевает: %s. Шаг команде: поднять предел в "
                          "echo_api/repo_health.py; владельцам установок делать ничего не нужно." % "; ".join(lag)):
        counts["alert_failed"] += 1
    return counts


def run(factory, checker: repo_access.Checker | None = None, gateway: app_gh.Gateway | None = None,
        notify=alerts.send, reach_until: float | None = None) -> Counter:
    """Все проверки, каждая под своим try и своим сроком. reach_until: позже этого времени проверку пути правок не
    начинаем (срок службы общий с проверкой подключений и сборщиками чисел). Счетчики сверки установок с приставкой
    app_, проверки пути правок с приставкой reach_."""
    gateway = gateway or app_gh.get_gateway()
    checker = checker or repo_access.Checker(app=gateway)
    counts: Counter = Counter()
    try:
        counts.update(recheck_all(factory, checker, time.monotonic() + RECHECK_LIMIT, notify))
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("Проверка доступов к репозиторию упала: %s", type(e).__name__)
        counts["error"] += 1
    try:
        scan = scan_installations(gateway, time.monotonic() + SCAN_LIMIT, notify)
    except Exception as e:  # noqa: BLE001
        log.error("Сверка установок упала: %s", type(e).__name__)
        scan = Counter({"scan_failed": 1})
    counts.update({"app_" + k: v for k, v in scan.items()})
    try:
        until = time.monotonic() + REACH_LIMIT
        reach = repo_reach.run_all(until if reach_until is None else min(until, reach_until),
                                   repo_reach.Deps(gateway), notify)
    except Exception as e:  # noqa: BLE001
        log.error("Проверка пути правок упала: %s", type(e).__name__)
        reach = Counter({"error": 1})
    counts.update({"reach_" + k: v for k, v in reach.items()})
    return counts


def failed(counts) -> bool:
    return any(counts.get(k) or counts.get("app_" + k) or counts.get("reach_" + k) for k in BAD)
