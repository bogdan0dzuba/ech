#!/usr/bin/env python3
"""Автовыкат без человека или нет (Issue 728, решение 739, docs/research/pr-to-deploy-2026-12.md).

Вызывается в deploy.yml только при запуске от push в main, дважды:
  --stage verify: в задании verify после scripts/wait-checks.sh; текущий релиз из публичного version.txt;
  --stage deploy: в задании «Выкат на сервер» уже в очереди deploy-production; текущий релиз (--prev) из deploy-switch
                  status, то есть по факту сервера. Повтор закрывает гонки: откат, ручной выкат или стоп-кран между
                  заданиями, перезапуск упавших заданий со старым go=true.
Запуск: python3 scripts/deploy_auto_gate.py --stage verify|deploy [--prev SHA] SHA. Нужны gh и GH_TOKEN (contents,
actions и issues: read), GITHUB_REPOSITORY; GITHUB_RUN_ID исключает свой запуск из поиска отката.

Итог (go=... в GITHUB_OUTPUT, причина в GITHUB_STEP_SUMMARY и в аннотации):
  go=true, код 0:  выкатывать;
  go=false, код 0: выкатывать нечего или выкатит другой запуск (этот или более новый релиз уже на сервере; в main есть
                   более новый коммит с путями релиза, его запуск идет следом);
  go=false, код 1: нужен человек, запуск красный: стоп-кран (открытая Issue с меткой deploy-freeze), последним на
                   сервере был ручной откат, с текущего релиза менялись миграции, зависимости, alembic.ini или ops/,
                   либо решить нельзя (нет версии, сбой API, история расходится, список файлов неполный).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FREEZE_LABEL = "deploy-freeze"
# Пути, изменение которых с текущего релиза требует человека: миграции базы, окружение python, настройка alembic
# (script_location), root-части сервера (их доставляет sysupdate.yml отдельно, выкат его не ждет).
MANUAL_RE = re.compile(r"^(app/migrations/|app/requirements\.lock$|app/alembic\.ini$|ops/)")
# Те же пути, что on.push.paths в deploy.yml (сверяет scripts/test_deploy_auto_gate.py); ! исключает.
RELEASE_PATHS = [
    "site/**",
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
# compare отдает не больше 300 файлов: при 300 и больше список может быть неполным
MAX_FILES = 300
# Сколько последних запусков «Выкат» смотреть, чтобы найти последнее действие на сервере (выкат или откат)
RUNS_LOOKBACK = 100
DEPLOY_JOB = "Выкат на сервер"
SWITCH_STEP = "Переключить релиз"
ROLLBACK_JOB = "Ручной откат"


class Stop(Exception):
    def __init__(self, go, code, msg):
        super().__init__(msg)
        self.go, self.code, self.msg = go, code, msg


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


def last_server_action(api, repo, own_run):
    """Последнее действие на сервере по запускам «Выкат»: ('deploy'|'rollback', номер запуска) или (None, None)."""
    runs = api("repos/%s/actions/workflows/deploy.yml/runs?per_page=%d" % (repo, RUNS_LOOKBACK)).get("workflow_runs") or []
    for run in runs:  # от новых к старым
        rid = run.get("id")
        if str(rid) == str(own_run):
            continue
        jobs = api("repos/%s/actions/runs/%s/jobs?per_page=50" % (repo, rid)).get("jobs") or []
        for job in jobs:
            if job.get("name") == ROLLBACK_JOB and job.get("conclusion") != "skipped":
                # идет, ждет очереди или закончился как угодно, кроме пропуска: откат мог произойти
                return "rollback", rid
        for job in jobs:
            # Выкат засчитывается, если шаг «Переключить релиз» прошел, а задание закончилось успешно или еще идет
            # (проверка здоровья, журнал после переключения): идущий ручной выкат, уже переключивший релиз, и есть тот,
            # кого надо назвать при «уже на сервере» (приемка PR 797, С1). Задание с failure не засчитывается: после
            # сбоя deploy-recover вернул прежний релиз. Перезапуск (re-run) старого запуска стоит в списке по времени
            # создания и может оказаться ниже более нового выката: тогда назван будет тот (известное ограничение).
            if job.get("name") == DEPLOY_JOB and job.get("conclusion") in ("success", None):
                for st in job.get("steps") or []:
                    if st.get("name") == SWITCH_STEP and st.get("conclusion") == "success":
                        return "deploy", rid
    return None, None


def check_rollback(api, repo, own_run):
    try:
        kind, rid = last_server_action(api, repo, own_run)
    except Exception as e:  # noqa: BLE001
        raise Stop("false", 1, "не удалось прочитать прошлые запуски «Выкат»: %s" % e)
    if kind == "rollback":
        raise Stop("false", 1, "последним на сервере был ручной откат (запуск %s). Автовыкат вернул бы откаченный код: "
                   "сначала revert-коммит в main, затем ручной выкат main" % rid)
    if kind is None:
        raise Stop("false", 1, "среди %d последних запусков «Выкат» нет ни выката, ни отката" % RUNS_LOOKBACK)
    return rid


def compare(api, repo, a, b):
    c = api("repos/%s/compare/%s...%s" % (repo, a, b))
    files = c.get("files") or []
    return c.get("status"), files


def decide(sha, prev, api, repo, own_run, stage):
    if not SHA_RE.match(sha or ""):
        raise Stop("false", 1, "нужен полный sha, получено '%s'" % sha)
    check_freeze(api, repo)
    last_run = check_rollback(api, repo, own_run)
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
    manual = sorted({n for f in files for n in (f.get("filename"), f.get("previous_filename")) if n and MANUAL_RE.match(n)})
    if manual:
        raise Stop("false", 1, "с релиза %s изменены миграции, зависимости, alembic.ini или ops/, нужен ручной выкат: %s"
                   % (prev, ", ".join(manual[:20])))
    # Более новый коммит main с путями релиза: его запуск идет следом и выкатит и этот код (очередь FIFO, queue: max)
    try:
        st2, newer = compare(api, repo, sha, "main")
    except Exception as e:  # noqa: BLE001
        raise Stop("false", 1, "не удалось сравнить %s с вершиной main: %s" % (sha, e))
    if st2 == "ahead" and len(newer) < MAX_FILES:
        rel = [f.get("filename") for f in newer if is_release_path(f.get("filename") or "")]
        if rel:
            raise Stop("false", 0, "в main после %s есть коммиты с путями релиза (%s): выкатит запуск вершины main"
                       % (sha[:12], ", ".join(rel[:5])))
    return "%s после %s, миграций, зависимостей и ops/ нет (этап %s)" % (sha, prev, stage)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("sha")
    ap.add_argument("--stage", choices=("verify", "deploy"), required=True)
    ap.add_argument("--prev", default=None, help="текущий релиз; без него читается BASE_URL/version.txt")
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
        text = decide(a.sha, prev, gh_api, repo, os.environ.get("GITHUB_RUN_ID", ""), a.stage)
    except Stop as s:
        if s.code:
            print("::error title=Нужен ручной выкат::%s. Выкатите вручную (Actions > Выкат, ref = main) "
                  "или устраните причину (docs/COORDINATION.md §5)" % s.msg)
        else:
            print("::notice title=Автовыкат пропущен::%s" % s.msg)
        emit(s.go, s.msg)
        return s.code
    emit("true", text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
