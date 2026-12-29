#!/usr/bin/env bash
# Ждет обязательные проверки CI коммита main перед выкатом (Issue 617, решение 143, docs/DEPLOY-SECURITY.md).
# Запуск: scripts/wait-checks.sh <полный sha>. Нужны gh и GH_TOKEN с правами checks: read и actions: read, GITHUB_REPOSITORY.
# Код 0: все проверки из REQUIRED завершились успехом; 1: проверка упала, отменена, не дождались или сбой API.
# Учитываются только проверки GitHub Actions (app github-actions): чужое приложение не может подставить «зеленую» проверку.
# Список = обязательные проверки набора правил main, которые запускаются и на push в main (bootstrap и check идут только в PR).
set -Eeuo pipefail
sha=${1:-}
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::нужен полный sha, получено '$sha'" >&2; exit 1; }
[ -n "${GITHUB_REPOSITORY:-}" ] || { echo "::error::нет GITHUB_REPOSITORY" >&2; exit 1; }
REQUIRED=("backend" "frontend" "Кабинет в браузере (демо-API)" "Нет содержимого внешних клиентов")
wait_s=${WAIT_SECONDS:-2400}
# если за это время не началась ни одна обязательная проверка (коммит без CI), отказ сразу, а не по общему сроку
grace_s=${NONE_GRACE_SECONDS:-900}
delay=${DELAY:-30}
start=$(date +%s)
deadline=$(( start + wait_s ))
api_fail=0
while :; do
  pending=()
  absent=0
  round_fail=0
  for name in "${REQUIRED[@]}"; do
    if ! out=$(gh api -X GET "repos/${GITHUB_REPOSITORY}/commits/${sha}/check-runs" -f check_name="$name" -f filter=latest -f per_page=100 \
        --jq '[.check_runs[] | select(.app.slug == "github-actions")] | sort_by(.started_at) | last | if . == null then "none" else "\(.status) \(.conclusion)" end'); then
      round_fail=1; pending+=("$name"); continue
    fi
    case "$out" in
      "completed success") ;;
      none) absent=$((absent + 1)); pending+=("$name") ;;
      "queued "*|"in_progress "*|"waiting "*|"pending "*|"requested "*) pending+=("$name") ;;
      "completed "*) echo "::error::проверка «$name» коммита $sha: ${out#completed }; выкат отклонен" >&2; exit 1 ;;
      *) echo "::error::неожиданный ответ о проверке «$name»: $out" >&2; exit 1 ;;
    esac
  done
  # сбой API в 5 кругах подряд: отказ (не ждать весь срок)
  if [ "$round_fail" = 1 ]; then
    api_fail=$((api_fail + 1))
    [ "$api_fail" -lt 5 ] || { echo "::error::API GitHub не ответил в 5 кругах подряд: выкат отклонен" >&2; exit 1; }
  else
    api_fail=0
  fi
  if [ "${#pending[@]}" -eq 0 ]; then
    echo "обязательные проверки $sha прошли: ${REQUIRED[*]}"
    exit 0
  fi
  # запуск CI отменен до первой проверки (его вытеснило следующее слияние): проверок уже не будет, отказ сразу, а не через
  # grace_s. Ответ только ускоряет отказ: при сбое запроса или любом другом состоянии ждем как раньше
  if [ "$round_fail" = 0 ] && [ "$absent" -eq "${#REQUIRED[@]}" ]; then
    ci=$(gh api -X GET "repos/${GITHUB_REPOSITORY}/actions/workflows/ci.yml/runs" -f head_sha="$sha" -f event=push -f per_page=100 \
      --jq '.workflow_runs | sort_by(.id) | last | if . == null then "none" else "\(.status) \(.conclusion)" end') || ci=""
    if [ "$ci" = "completed cancelled" ]; then
      echo "::error::CI коммита $sha отменен до начала проверок (обычно его вытесняет следующее слияние): выкат отклонен. Возьмите более новый коммит main с зелеными проверками, а если это вершина main, перезапустите ее CI" >&2
      exit 1
    fi
  fi
  if [ "$round_fail" = 0 ] && [ "$absent" -eq "${#REQUIRED[@]}" ] && [ "$(date +%s)" -ge $(( start + grace_s )) ]; then
    echo "::error::за ${grace_s} с у коммита $sha не началась ни одна обязательная проверка (CI не запускался?): выкат отклонен" >&2
    exit 1
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "::error::за ${wait_s} с не завершились проверки: ${pending[*]}; выкат отклонен" >&2
    exit 1
  fi
  echo "ждем проверки: ${pending[*]}"
  sleep "$delay"
done
