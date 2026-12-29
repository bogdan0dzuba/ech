#!/usr/bin/env python3
"""Автовыкат без человека или нет (Issue 728, решение 739; событийный запуск: решение 932, Issue 931).

Вызывается в deploy.yml только при автовыкате (событие workflow_run после «Проверки приложения» на main), трижды:
  --stage pick:   в задании verify первым: какой коммит выкатывать. От вершины main (SHA) по первым родителям назад
                  до текущего релиза (version.txt) первый коммит, у которого запуск «Проверки приложения» от push в
                  main этого репозитория прошел все обязательные задания. Пишет sha=... в GITHUB_OUTPUT; если нового
                  проверенного коммита нет, sha пустой и запуск зеленый; если узнать нельзя, красный (решение 932 (3));
  --stage verify: в задании verify после scripts/wait-checks.sh; текущий релиз из публичного version.txt;
  --stage deploy: в задании «Выкат на сервер» уже в очереди deploy-production; текущий релиз (--prev) из deploy-switch
                  status, то есть по факту сервера; еще пропуск, если в main есть более новый проверенный коммит с
                  путями релиза (его ожидающий запуск выкатит вершину, решение 932 (4)). Повтор закрывает гонки: откат, ручной выкат или стоп-кран между
                  заданиями, перезапуск упавших заданий со старым go=true.
Запуск: python3 scripts/deploy_auto_gate.py --stage pick|verify|deploy [--prev SHA] SHA. Четвертый вызов,
--stage manual, только у ручного выката перед переключением: он останавливается, если после его запуска был откат. Нужны gh и GH_TOKEN
(contents, checks, actions и issues: read), GITHUB_REPOSITORY; GITHUB_RUN_ID исключает свой запуск из поиска отката.

Итог verify и deploy (go=... в GITHUB_OUTPUT, причина в GITHUB_STEP_SUMMARY и в аннотации):
  go=true, код 0:  выкатывать;
  go=false, код 0: выкатывать нечего (этот или более новый релиз уже на сервере; с текущего релиза не менялся ни один
                   путь релиза; перед переключением: есть более новый проверенный коммит, его выкатит следующий запуск);
  go=false, код 1: нужен человек, запуск красный: стоп-кран (открытая Issue с меткой deploy-freeze), последним на
                   сервере был ручной откат, с текущего релиза менялись зависимости, alembic.ini, ops/ или миграции
                   (кроме новых файлов только с добавляющими операциями; кроме файлов ops/, которые sysupdate.yml уже
                   успешно применил на сервере, docs/SYSUPDATE.md), либо решить нельзя (нет версии, сбой API,
                   история расходится, список файлов неполный).
Новые миграции (решение 1250): каждый файл читается из выкатываемого коммита и разбирается
scripts/migration_gate.py; хоть одна операция не из списка добавляющих, и весь выкат ждет человека.
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

import migration_gate

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FREEZE_LABEL = "deploy-freeze"
# Пути, изменение которых с текущего релиза требует человека: миграции базы (кроме новых файлов только с добавляющими
# операциями, см. manual_changes), окружение python, настройка alembic (script_location), root-части сервера (их
# доставляет sysupdate.yml отдельно, выкат его не ждет).
MANUAL_RE = re.compile(r"^(app/migrations/|app/requirements\.lock$|app/alembic\.ini$|ops/)")
# Пути релиза (до решения 932 это был фильтр on.push.paths в deploy.yml; теперь фильтра события нет, и если с текущего
# релиза не менялся ни один из этих путей, выкатывать нечего); ! исключает.
RELEASE_PATHS = [
    "site/**",
    # текстовые страницы выкладывает site-blog-sync.yml без выката продукта (docs/REVIEW-TIERS.md, раздел 1в)
    "!site/pages/**",
    "content/echo-ai/**",
    "web/**",
    "!web/e2e/**",
    "!web/**/*.test.ts",
    "!web/**/*.test.tsx",
    "app/echo_api/**",
    "app/migrations/**",
    "app/alembic.ini",
    "app/requirements.lock",
]
# Что из ops/ sysupdate.yml ставит на сервер сам после слияния (docs/SYSUPDATE.md): изменение этих файлов автовыкат не держит,
# если последний коммит с правкой ops/ уже успешно применен. Состав сверяет с ops/root-apply.sh scripts/test_deploy_auto_gate.py.
# Остальное (sudoers, fix-sudoers.sh, bootstrap.sh, launch-setup.sh, политика доверия, скрипты выката) sysupdate.yml не
# ставит или не должен ставить без человека: по-прежнему ручной выкат. echo-api.service он только кладет: первым с новым
# файлом запустит API сам выкат, а откат релиза файл не вернет, поэтому и здесь нужен человек.
OPS_UNITS = ("echo-notify.service", "echo-notify.timer", "echo-token-health.service", "echo-token-health.timer",
             "echo-audit-retention.service", "echo-audit-retention.timer", "echo-ai-probe.service", "echo-ai-probe.timer",
             "echo-publisher.service", "echo-publisher.timer",
             "echo-ai-bots.service", "echo-ai-bots.socket", "echo-watch.service", "echo-watch.timer",
             "echo-upkeep.service", "echo-upkeep.timer")
OPS_APPLIED = {"ops/" + f for f in ("root-apply.sh", "deploy-switch", "echo-ctl", "echo-backup", "echo-watch", "echo-upkeep",
                                    "echo-backup.service", "echo-backup.timer", "Caddyfile", "echo-sysupdate", "sysupdate_verify.py")
               } | {"ops/systemd/" + f for f in (*OPS_UNITS, "caddy-echo.conf")}
# На сервер не попадают вовсе (их нет в архиве ops/pack-ops.sh): тесты, описание и то, что исполняет сам sysupdate.yml в Actions
OPS_GITHUB_RE = re.compile(r"^ops/(test-[\w-]+\.sh|test_\w+\.py|README\.md|pack-ops\.sh|redact-status\.sh)$")
SYSUPDATE_WORKFLOW = "sysupdate.yml"
SYSUPDATE_JOB = "apply"
SYSUPDATE_STEP = "Применить или проверить на сервере"
# Применение идет рядом с CI main (медиана 41 с) и может еще не закончиться: --stage verify ждет столько, дальше решает
# человек. --stage deploy не ждет: он держит очередь, в которой стоит и ручной откат, а стоп-кран и откат уже проверил
OPS_WAIT_TRIES, OPS_WAIT_DELAY = 20, 15.0
# compare отдает не больше 300 файлов: при 300 и больше список может быть неполным
MAX_FILES = 300
# Сколько коммитов main от вершины смотреть при выборе последнего проверенного (решение 932 (2))
PICK_LIMIT = 30
# Обязательные задания CI (те же, что REQUIRED в scripts/wait-checks.sh; сверяет scripts/test_deploy_auto_gate.py)
REQUIRED = ("backend", "frontend", "Кабинет в браузере (демо-API)", "Нет содержимого внешних клиентов")
CI_WORKFLOW = "ci.yml"
# Сколько последних запусков «Выкат» смотреть, чтобы найти последнее действие на сервере (выкат или откат): с решения
# 932 запуск создается на каждое завершение CI main (и CI из форка с веткой main), поэтому 3 страницы по 100
RUNS_LOOKBACK = 300
RUNS_PAGE = 100
DEPLOY_JOB = "Выкат на сервер"
SWITCH_STEP = "Переключить релиз"
# Этот шаг проходит, только если перезапускается релиз, на который ушли ручным откатом (сервер печатает rolledback=)
RESTART_STEP = "Перезапуск после отката (откат остается в силе)"
ROLLBACK_JOB = "Ручной откат"


class Stop(Exception):
    def __init__(self, go, code, msg, ref=None):
        super().__init__(msg)
        # ref: полный SHA для ручного выката; только там, где этот коммит можно выкатить без нового коммита
        # (ручные пути). При откате, стоп-кране, сбоях SHA не называется: после отката он вернул бы откаченный код.
        self.go, self.code, self.msg, self.ref = go, code, msg, ref


def glob_re(pat):
    """Шаблон фильтра путей GitHub (*, **) в регулярное выражение."""
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out += "(?:.*/)?"; i += 3
        elif pat.startswith("**", i):
            out += ".*"; i += 2
        elif pat[i] == "*":
            out += "[^/]*"; i += 1
        else:
            out += re.escape(pat[i]); i += 1
    return re.compile("^" + out + "$")


_RELEASE = [(p.startswith("!"), glob_re(p.lstrip("!"))) for p in RELEASE_PATHS]


def is_release_path(path):
    hit = False
    for neg, rx in _RELEASE:  # как у GitHub: последний совпавший шаблон решает
        if rx.match(path):
            hit = not neg
    return hit


def gh_api(path):
    r = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("gh api %s: %s" % (path.split("?")[0], (r.stderr or "").strip()[:200]))
    return json.loads(r.stdout)


def read_version(base, tries=3, delay=5.0):
    for i in range(tries):
        try:
            with urllib.request.urlopen(base.rstrip("/") + "/version.txt", timeout=20) as resp:
                v = resp.read(200).decode("utf-8", "replace").strip()
            if SHA_RE.match(v):
                return v
        except Exception:  # noqa: BLE001 - любая ошибка сети = повтор, потом «не решен»
            pass
        if i < tries - 1:
            time.sleep(delay)
    return ""


def check_freeze(api, repo):
    try:
        items = api("repos/%s/issues?labels=%s&state=open&per_page=5" % (repo, FREEZE_LABEL))
    except Exception as e:  # noqa: BLE001
        raise Stop("false", 1, "не удалось проверить стоп-кран (метка %s): %s" % (FREEZE_LABEL, e))
    if items:
        raise Stop("false", 1, "стоп-кран: открыта Issue #%s с меткой %s. Автовыкат стоит, пока ее не закроют"
                   % (items[0].get("number"), FREEZE_LABEL))


NOT_YET = "9"  # больше любого времени ISO 8601: откат еще ждет очереди, идет или его время не прочитано


def deploy_runs(api, repo):
    """Запуски «Выкат» на main от недавно менявшихся к старым.

    Ручные запуски читаются еще и отдельным списком: откат бывает только ручным, повторить его можно 30 дней, а в общий
    список за эти дни его вытеснят автозапуски (300 запусков это около 6 дней)."""
    runs = {}
    for query, pages in (("", RUNS_LOOKBACK // RUNS_PAGE), ("&event=workflow_dispatch", RUNS_LOOKBACK // RUNS_PAGE)):
        for page in range(1, pages + 1):
            got = api("repos/%s/actions/workflows/deploy.yml/runs?branch=main%s&per_page=%d&page=%d" % (
                repo, query, RUNS_PAGE, page)).get("workflow_runs") or []
            for run in got:
                runs.setdefault(run.get("id"), run)
            if len(got) < RUNS_PAGE:
                break
    return sorted(runs.values(), key=lambda r: r.get("updated_at") or "", reverse=True)


def server_action(jobs):
    """Что запуск сделал на сервере и когда начал: ('deploy'|'rollback', время) или None."""
    for job in jobs:
        if job.get("name") == ROLLBACK_JOB and job.get("conclusion") != "skipped":
            # идет, ждет очереди или закончился как угодно, кроме пропуска: откат мог произойти
            return "rollback", job.get("conclusion") and job.get("started_at") or NOT_YET
    for job in jobs:
        # Выкат засчитывается, если шаг «Переключить релиз» прошел, а задание закончилось успешно или еще идет
        # (проверка здоровья, журнал после переключения): идущий ручной выкат, уже переключивший релиз, и есть тот,
        # кого надо назвать при «уже на сервере» (приемка PR 797, С1). Задание с failure не засчитывается: после
        # сбоя сервер или deploy-recover вернул прежний релиз. Такой автоматический возврат откатом не считается:
        # следующее слияние выкатывается, потому что исправление приходит им же (решение 1867, #745 С-Ж4).
        if job.get("name") == DEPLOY_JOB and job.get("conclusion") in ("success", None):
            passed = {st.get("name") for st in job.get("steps") or [] if st.get("conclusion") == "success"}
            if SWITCH_STEP in passed and RESTART_STEP not in passed:
                return "deploy", job.get("started_at") or ""
    return None


def last_action(api, repo, own_run):
    """Последнее действие на сервере по запускам «Выкат»: ('deploy'|'rollback', номер запуска, время) или три None.

    Сравнивается время самого задания (#745 С-Ж1). У повтора старого отката created_at запуска прежнее, а у повтора одних
    упавших заданий run_started_at новое, хотя выкат в нем старый: GitHub переносит прошедшие задания с их временем."""
    best = (None, None, None)
    for run in deploy_runs(api, repo):
        # запуск не менялся после найденного действия, значит и действовал раньше; дальше только более старые
        if best[0] and (run.get("updated_at") or "") <= best[2]:
            break
        if run.get("conclusion") == "skipped":
            continue  # все задания пропущены (CI из форка, отмененный CI): на сервере ничего не делалось
        rid = run.get("id")
        if str(rid) == str(own_run):
            continue
        found = server_action(api("repos/%s/actions/runs/%s/jobs?per_page=50" % (repo, rid)).get("jobs") or [])
        if found and (not best[0] or found[1] > best[2]):
            best = (found[0], rid, found[1])
    return best


def last_server_action(api, repo, own_run):
    """Последнее действие на сервере: ('deploy'|'rollback', номер запуска) или (None, None)."""
    return last_action(api, repo, own_run)[:2]


def check_rollback(api, repo, own_run):
    try:
        kind, rid = last_server_action(api, repo, own_run)
    except Exception as e:  # noqa: BLE001
        raise Stop("false", 1, "не удалось прочитать прошлые запуски «Выкат»: %s" % e)
    if kind == "rollback":
        raise Stop("false", 1, "последним на сервере был ручной откат (запуск %s). Автовыкат вернул бы откаченный код: "
                   "сначала revert-коммит в main, затем ручной выкат полным SHA revert-коммита (или более нового) "
                   "с прошедшим CI main" % rid)
    if kind is None:
        raise Stop("false", 1, "среди %d последних запусков «Выкат» нет ни выката, ни отката" % RUNS_LOOKBACK)
    return rid


def check_manual(sha, prev, api, repo, own_run):
    """Ручной выкат идет, только если его запустили после последнего отката (#630, #745).

    Повтор (Re-run) старого запуска и запуск, вставший в очередь до отката, вернули бы откаченный код: человек, который их
    запускал, об откате не знал. Откат, который еще ждет очереди, тоже останавливает: его запросили, когда наш релиз еще не
    был на сервере, то есть из-за нынешнего. Новый ручной запуск после начала отката не ограничен."""
    if sha == prev:
        return "%s уже на сервере: повтор только перезапускает его" % sha
    try:
        kind, rid, when = last_action(api, repo, own_run)
        if kind != "rollback":
            return "последним на сервере был не откат"
        own = api("repos/%s/actions/runs/%s" % (repo, own_run)).get("created_at") or ""
    except Exception as e:  # noqa: BLE001
        raise Stop("false", 1, "не удалось узнать, был ли откат после запуска этого выката: %s" % e)
    if own <= when:
        raise Stop("false", 1, "этот выкат запущен до начала ручного отката (запуск %s) и вернул бы откаченный код. Если версия "
                   "выбрана уже после отката, запустите «Выкат» заново, а не повтором старого запуска" % rid)
    return "запущен после отката (запуск %s)" % rid


def compare(api, repo, a, b):
    c = api("repos/%s/compare/%s...%s" % (repo, a, b))
    files = c.get("files") or []
    return c.get("status"), files


def read_file(api, repo, path, sha):
    """Байты файла из выкатываемого коммита (не из вершины main: выкатывается именно sha)."""
    d = api("repos/%s/contents/%s?ref=%s" % (repo, path, sha))
    if not isinstance(d, dict) or d.get("type") != "file" or d.get("encoding") != "base64" or not d.get("content"):
        raise RuntimeError("неожиданный ответ")
    return base64.b64decode(d["content"])


def edited_after_merge(api, repo, path, sha):
    """Новый файл миграции в истории main больше чем в одном коммите: его правили после слияния.

    Если прошлый выкат упал после миграции, прежний текст уже применен и alembic не повторит его с правкой."""
    commits = api("repos/%s/commits?path=%s&sha=%s&per_page=2" % (repo, path, sha))
    if not isinstance(commits, list) or not commits:
        raise RuntimeError("неожиданный ответ")
    return len(commits) > 1


def sysupdate_state(api, repo, query):
    """(состояние, коммит) самого нового запуска sysupdate.yml от push в main: 'ok' применено, 'wait' идет или нет запуска."""
    data = api("repos/%s/actions/workflows/%s/runs?%sevent=push&branch=main&per_page=20" % (repo, SYSUPDATE_WORKFLOW, query))
    runs = [r for r in data["workflow_runs"] if r["event"] == "push" and r["head_branch"] == "main"
            and r["head_repository"]["full_name"] == repo]
    if not runs:
        return "wait", ""
    run = max(runs, key=lambda r: r["run_number"])
    if run["status"] != "completed":
        return "wait", run["head_sha"]
    if run["conclusion"] != "success":
        return "bad", run["head_sha"]
    jobs = api("repos/%s/actions/runs/%s/jobs?per_page=50" % (repo, run["id"]))["jobs"]
    steps = [(j["name"], j["conclusion"], s["conclusion"]) for j in jobs for s in j["steps"] if s["name"] == SYSUPDATE_STEP]
    return "ok" if steps == [(SYSUPDATE_JOB, "success", "success")] else "bad", run["head_sha"]


def ops_not_applied(api, repo, sha, tries):
    """Почему нельзя считать, что ops/ коммита sha уже стоит на сервере; пустая строка: стоит (docs/SYSUPDATE.md).

    Архив ops/ полный, поэтому хватает последнего коммита истории sha, менявшего ops/: его запуск sysupdate.yml от push в
    main должен закончиться успешно вместе с шагом применения. echo-sysupdate отвечает успехом только после применения и
    проверки сервера; отказ, откат и выключатель владельца дают ошибку. То же требуется от самого нового запуска в main:
    более новое обновление могло упасть и оставить сервер в неизвестном состоянии."""
    try:
        last = api("repos/%s/commits?path=ops&sha=%s&per_page=1" % (repo, sha))[0]["sha"]
        if not SHA_RE.match(last):
            raise RuntimeError("неожиданный ответ")
        for query in ("head_sha=%s&" % last, ""):
            for left in reversed(range(tries)):
                state, commit = sysupdate_state(api, repo, query)
                if query and commit not in ("", last):
                    raise RuntimeError("неожиданный ответ")
                if state != "wait":
                    break
                if left:
                    time.sleep(OPS_WAIT_DELAY)
            if state != "ok":
                return "обновление сервера (sysupdate.yml) по коммиту %s %s" % (
                    (commit or last)[:12], "не прошло" if state == "bad" else "не закончилось или не найдено")
    except Exception as e:  # noqa: BLE001 - не узнали: решает человек
        return "не удалось узнать, применены ли ops/: %s" % migration_gate.clean(str(e))
    return ""


def manual_changes(api, repo, sha, files, ops_tries=1):
    """(ручные пути с причинами, новые миграции только с добавляющими операциями, примененные ops/) от релиза до sha."""
    manual, additive, ops = {}, [], []
    for f in files:
        name = f.get("filename") or ""
        hit = sorted({n for n in (name, f.get("previous_filename")) if n and MANUAL_RE.match(n)})
        if not hit:
            continue
        # Удаление и перенос файла сервера sysupdate.yml не выполняет: только новый или измененный
        if all(OPS_GITHUB_RE.match(n) or (n in OPS_APPLIED and f.get("status") in ("added", "modified")) for n in hit):
            ops.extend(hit)
            continue
        # Без человека только НОВЫЙ файл миграции: правка, удаление и перенос прежних всегда ручные (status от compare)
        if f.get("status") != "added" or not migration_gate.VERSION_RE.match(name):
            manual.update((n, "") for n in hit)
            continue
        try:
            why = migration_gate.reasons(read_file(api, repo, name, sha))
            if not why and edited_after_merge(api, repo, name, sha):
                why = ["файл правили после слияния, прежний текст мог быть уже применен"]
        except Exception as e:  # noqa: BLE001 - не прочитали: решает человек
            why = ["не удалось прочитать файл: %s" % migration_gate.clean(str(e))]
        if why:
            manual[name] = why[0]
        else:
            additive.append(name)
    if ops and not manual:  # при другой ручной причине ждать применения незачем
        why = ops_not_applied(api, repo, sha, ops_tries)
        if why:
            manual.update((n, why) for n in ops)
    return manual, sorted(additive), sorted(ops)


def decide(sha, prev, api, repo, own_run, stage, rolledback=""):
    if not SHA_RE.match(sha or ""):
        raise Stop("false", 1, "нужен полный sha, получено '%s'" % sha)
    check_freeze(api, repo)
    last_run = check_rollback(api, repo, own_run)
    if rolledback:
        # Сервер знает об откате, даже если по запускам его не видно: перезапуск текущего релиза повтором запуска, созданного
        # до решения 1867 (в нем нет шага RESTART_STEP), выглядит обычным выкатом
        raise Stop("false", 1, "на сервере стоит релиз, на который ушли ручным откатом. Автовыкат вернул бы откаченный код: "
                   "сначала revert-коммит в main, затем ручной выкат полным SHA revert-коммита (или более нового) "
                   "с прошедшим CI main")
    if not prev:
        raise Stop("false", 1, "не удалось прочитать текущий релиз")
    if not SHA_RE.match(prev):
        raise Stop("false", 1, "текущий релиз '%s' не sha коммита" % prev[:60])
    if prev == sha:
        # Называем запуск, который переключил релиз последним: без этого пропуск читается как сбой автовыката
        # (17.12: ручной запуск через 17 с после слияния занял очередь раньше push-запуска того же коммита)
        raise Stop("false", 0, "%s уже на сервере: последним релиз переключил запуск «Выкат» %s, этот запуск "
                   "ничего не меняет" % (sha, last_run))
    try:
        status, files = compare(api, repo, prev, sha)
    except Exception as e:  # noqa: BLE001
        raise Stop("false", 1, "не удалось сравнить текущий релиз %s с %s: %s" % (prev, sha, e))
    if status in ("behind", "identical"):
        raise Stop("false", 0, "на сервере уже более новый релиз %s" % prev)
    if status != "ahead":
        raise Stop("false", 1, "текущий релиз %s и %s: сравнение '%s'" % (prev, sha, status))
    if len(files) >= MAX_FILES:
        raise Stop("false", 1, "с релиза %s изменено %d файлов и больше, список неполный" % (prev, len(files)))
    names = {n for f in files for n in (f.get("filename"), f.get("previous_filename")) if n}
    # Ни одного пути релиза с текущего релиза (только документы, тесты, ops/ и т.п.): выкатывать нечего. Раньше это делал
    # фильтр путей события push; ops/ без путей релиза доставляет sysupdate.yml, выкат его не ждет (решение 932 (3)).
    if not any(is_release_path(n) for n in names):
        raise Stop("false", 0, "с релиза %s не менялся ни один путь релиза: выкатывать нечего" % prev)
    manual, additive, ops = manual_changes(api, repo, sha, files, OPS_WAIT_TRIES if stage == "verify" else 1)
    if manual:
        raise Stop("false", 1, "с релиза %s изменены зависимости, alembic.ini, ops/ или миграции не только с добавляющими "
                   "операциями, нужен ручной выкат: %s" % (prev, ", ".join(
                       n + (" (%s)" % why if why else "") for n, why in sorted(manual.items())[:20])), ref=sha)
    # На выборе коммита правила «в main есть более новый коммит» нет (решение 932 (4)): более новый может быть не проверен.
    # Перед переключением (stage deploy) пропуск, если в main уже есть более новый ПРОВЕРЕННЫЙ коммит с путями релиза:
    # его событие поставило ожидающий запуск в группе deploy-auto, он выкатит вершину; без этого запуск, ждавший в
    # очереди deploy-production, переключил бы устаревший коммит перед новым.
    if stage == "deploy":
        try:
            tip = (api("repos/%s/commits/main" % repo) or {}).get("sha") or ""
        except Exception as e:  # noqa: BLE001
            raise Stop("false", 1, "не удалось прочитать вершину main: %s" % e)
        if tip != sha:
            try:
                newer, _ = pick(tip, sha, api, repo)
            except Stop as s:
                if s.code:
                    raise
                newer = None  # более новых проверенных нет
            if newer:
                try:
                    st2, files2 = compare(api, repo, sha, newer)
                except Exception as e:  # noqa: BLE001
                    raise Stop("false", 1, "не удалось сравнить %s с более новым проверенным %s: %s" % (sha, newer, e))
                rel = [f.get("filename") for f in files2 if is_release_path(f.get("filename") or "")]
                if st2 != "ahead" or len(files2) >= MAX_FILES or rel:
                    raise Stop("false", 0, "в main есть более новый проверенный коммит %s%s: его ожидающий запуск "
                               "выкатит вершину" % (newer[:12], " с путями релиза (%s)" % ", ".join(rel[:5]) if rel else ""))
    if additive or ops:
        return "%s после %s, %s; зависимостей нет (этап %s)" % (sha, prev, "; ".join(
            (["миграции только добавляющие: " + ", ".join(n.rsplit("/", 1)[1] for n in additive)] if additive else [])
            + (["ops/ уже применены на сервере: " + ", ".join(ops[:20])] if ops else [])), stage)
    return "%s после %s, миграций, зависимостей и ops/ нет (этап %s)" % (sha, prev, stage)


class Unknown(Exception):
    """Проверенность коммита узнать нельзя (сбой API, неожиданный ответ): запуск красный, а не пропуск (решение 932 (3))."""


def ci_main_state(api, repo, sha):
    """Состояние CI main коммита по запуску «Проверки приложения» от push в main этого репозитория (решение 932 (3)).

    'green': последний такой запуск завершен и не отменен, в его последней попытке все обязательные задания success;
    'not': упали, идут, отменены (весь запуск или задание), пропущены, нет задания или нет запуска. Отмененный запуск
    не проверен, даже если обязательные задания успели пройти: такой запуск и не будит выкат (решение 932 (1)), иначе
    перепроверка перед переключением пропустила бы ожидающий выкат ради коммита, для которого запуска нет.
    Отметки проверок от pull_request не смотрятся. Сбой API: Unknown.
    """
    try:
        data = api("repos/%s/actions/workflows/%s/runs?head_sha=%s&event=push&branch=main&per_page=20"
                   % (repo, CI_WORKFLOW, sha))
    except Exception as e:  # noqa: BLE001
        raise Unknown("запуски CI коммита %s: %s" % (sha[:12], e))
    runs = (data or {}).get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        raise Unknown("запуски CI коммита %s: неожиданный ответ" % sha[:12])
    own = [r for r in runs if isinstance(r, dict) and r.get("head_sha") == sha and r.get("event") == "push"
           and r.get("head_branch") == "main" and ((r.get("head_repository") or {}).get("full_name") == repo)]
    if not own:
        return "not"
    run = max(own, key=lambda r: (r.get("run_number") or 0, r.get("created_at") or ""))
    if run.get("status") != "completed" or run.get("conclusion") == "cancelled":
        return "not"
    try:
        jobs = api("repos/%s/actions/runs/%s/jobs?per_page=100" % (repo, run.get("id"))).get("jobs")
    except Exception as e:  # noqa: BLE001
        raise Unknown("задания запуска CI %s: %s" % (run.get("id"), e))
    if not isinstance(jobs, list):
        raise Unknown("задания запуска CI %s: неожиданный ответ" % run.get("id"))
    for name in REQUIRED:
        found = [j for j in jobs if isinstance(j, dict) and j.get("name") == name]
        if len(found) != 1 or found[0].get("conclusion") != "success":
            return "not"
    return "green"


def first_parents(api, repo, tip, limit=PICK_LIMIT):
    """Коммиты main от tip по первым родителям (не по всем предкам: коммиты веток PR при merge-слиянии не кандидаты).

    Генератор: родителя коммита читает только после того, как вызывающий взял коммит (на текущем релизе поиск
    останавливается без лишнего запроса)."""
    sha, n = tip, 0
    while sha and n < limit:
        if not SHA_RE.match(sha):
            raise Unknown("в истории main не sha: '%s'" % str(sha)[:60])
        yield sha
        n += 1
        if n >= limit:
            return
        try:
            c = api("repos/%s/commits/%s" % (repo, sha))
        except Exception as e:  # noqa: BLE001
            raise Unknown("коммит %s: %s" % (sha[:12], e))
        parents = (c or {}).get("parents") if isinstance(c, dict) else None
        if not isinstance(parents, list):
            raise Unknown("коммит %s: неожиданный ответ" % sha[:12])
        sha = (parents[0] or {}).get("sha") if parents else None


def pick(tip, prev, api, repo, limit=PICK_LIMIT):
    """Последний проверенный коммит main: от вершины tip по первым родителям назад до prev (решение 932 (3)).

    Возвращает (sha, пропущенные); Stop(go=false, 0), если до prev нет проверенного коммита; Stop(go=false, 1), если
    проверенность узнать нельзя или среди limit коммитов нет ни prev, ни проверенного.
    """
    if not SHA_RE.match(tip or ""):
        raise Stop("false", 1, "нужен полный sha вершины main, получено '%s'" % tip)
    skipped = []
    try:
        for sha in first_parents(api, repo, tip, limit):
            if prev and sha == prev:
                raise Stop("false", 0, "новых проверенных коммитов после текущего релиза %s нет%s" % (
                    prev, " (CI main не прошел или еще идет: %s)" % ", ".join(x[:12] for x in skipped) if skipped else ""))
            if ci_main_state(api, repo, sha) == "green":
                return sha, skipped
            skipped.append(sha)
    except Unknown as e:
        raise Stop("false", 1, "не удалось узнать, проверен ли коммит main (%s): выбор коммита не сделан" % e)
    raise Stop("false", 1, "среди %d коммитов main по первым родителям нет ни текущего релиза %s, ни коммита с "
               "прошедшим CI main" % (limit, prev or "(не прочитан)"))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("sha")
    ap.add_argument("--stage", choices=("pick", "verify", "deploy", "manual"), required=True)
    ap.add_argument("--prev", default=None, help="текущий релиз; без него читается BASE_URL/version.txt")
    ap.add_argument("--rolledback", default="", help="строка rolledback= из deploy-switch status (только --stage deploy)")
    a = ap.parse_args(argv)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    out_file, summary = os.environ.get("GITHUB_OUTPUT"), os.environ.get("GITHUB_STEP_SUMMARY")

    def emit(go, text):
        if out_file:
            with open(out_file, "a", encoding="utf-8") as f:
                f.write("go=%s\n" % go)
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write("Автовыкат (%s): %s\n" % (a.stage, text))
        print("go=%s" % go)

    try:
        if not repo:
            raise Stop("false", 1, "нет GITHUB_REPOSITORY")
        prev = a.prev
        if prev is None:
            prev = read_version(os.environ.get("BASE_URL", "https://echo-ai.tech"),
                                delay=float(os.environ.get("GATE_DELAY", "5")))
        if a.stage == "pick":
            # prev здесь только граница поиска: пустой или не sha не мешает выбору, его отклонит --stage verify
            sha, skipped = pick(a.sha, prev if SHA_RE.match(prev or "") else "", gh_api, repo)
            if out_file:
                with open(out_file, "a", encoding="utf-8") as f:
                    f.write("sha=%s\n" % sha)
            text = "выбран %s (вершина main %s%s)" % (sha, a.sha[:12], "; без зеленых проверок пропущены: %s" % ", ".join(
                x[:12] for x in skipped) if skipped else "")
            if summary:
                with open(summary, "a", encoding="utf-8") as f:
                    f.write("Автовыкат (pick): %s\n" % text)
            print("sha=%s" % sha)
            return 0
        if a.stage == "manual":
            print("Ручной выкат: " + check_manual(a.sha, prev, gh_api, repo, os.environ.get("GITHUB_RUN_ID", "")))
            return 0
        text = decide(a.sha, prev, gh_api, repo, os.environ.get("GITHUB_RUN_ID", ""), a.stage, a.rolledback)
    except Stop as s:
        if a.stage == "manual":
            print("::error title=Ручной выкат остановлен::%s" % s.msg)
            if summary:
                with open(summary, "a", encoding="utf-8") as f:
                    f.write("### Ручной выкат остановлен: %s\n" % s.msg)
            return 1
        if s.code:
            # после шага 3 #931 у промежуточных коммитов main нет своего CI: SHA называем только при остановке по
            # ручным путям (коммит проверен и выкатывается как есть); иначе общий текст (после отката нужен revert)
            ref = s.ref if s.ref and SHA_RE.match(s.ref) else "полный SHA коммита main с прошедшим CI main"
            print("::error title=Нужен ручной выкат::%s. Выкатите вручную (Actions > Выкат, ref = %s) "
                  "или устраните причину (docs/COORDINATION.md §5)" % (s.msg, ref))
        else:
            print("::notice title=Автовыкат пропущен::%s" % s.msg)
        emit(s.go, s.msg)
        return s.code
    emit("true", text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
