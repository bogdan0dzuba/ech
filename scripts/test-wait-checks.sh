#!/usr/bin/env bash
# Тест scripts/wait-checks.sh с поддельным gh (без сети). Подделка отдает JSON проверок из файла состояния и применяет
# к нему выражение --jq настоящим jq, поэтому проверяется и отбор по приложению github-actions.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
command -v jq >/dev/null || { echo "нужен jq" >&2; exit 1; }
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
mkdir -p "$W/bin"
cat > "$W/bin/gh" <<'GH'
#!/usr/bin/env bash
name="" expr="." runs="" sha="" event=""
while [ $# -gt 0 ]; do
  case "$1" in
    -f) case "$2" in check_name=*) name=${2#check_name=} ;; head_sha=*) sha=${2#head_sha=} ;; event=*) event=${2#event=} ;; esac; shift 2 ;;
    --jq) expr=$2; shift 2 ;;
    repos/o/r/actions/workflows/ci.yml/runs) runs=1; shift ;;
    *) shift ;;
  esac
done
if [ -n "$runs" ]; then  # запуски CI коммита: файл "run-<sha>-<событие>", нет файла: запусков нет
  body=$(cat "$STATE/run-$sha-$event" 2>/dev/null || echo '[]')
  [ "$body" = FAIL ] && { echo "HTTP 502" >&2; exit 1; }
  printf '{"workflow_runs":%s}' "$body" | jq -r "$expr"; exit
fi
f="$STATE/$(printf '%s' "$name" | md5sum | cut -c1-12)"
if [ ! -f "$f" ]; then body='[]'; else
  v=$(cat "$f")
  if [[ "$v" == seq:* ]]; then  # "seq:A;;B;;C": по очереди, последний повторяется
    mapfile -t parts < <(printf '%s' "${v#seq:}" | sed 's/;;/\n/g'); n=$(cat "$f.n" 2>/dev/null || echo 0)
    i=$(( n < ${#parts[@]} ? n : ${#parts[@]} - 1 )); echo $((n + 1)) > "$f.n"; v=${parts[$i]}
  fi
  [ "$v" = FAIL ] && { echo "HTTP 502" >&2; exit 1; }
  body=$v
fi
printf '{"total_count":0,"check_runs":%s}' "$body" | jq -r "$expr"
GH
chmod +x "$W/bin/gh"
export PATH="$W/bin:$PATH" STATE="$W/state" GITHUB_REPOSITORY=o/r DELAY=0
A=$(printf 'a%.0s' {1..40})
NAMES=("backend" "frontend" "Кабинет в браузере (демо-API)" "Нет содержимого внешних клиентов")
key() { printf '%s' "$1" | md5sum | cut -c1-12; }
cr() { printf '{"status":"%s","conclusion":%s,"started_at":"%s","app":{"slug":"%s"}}' "$1" "$2" "${4:-2026-12-16T10:00:00Z}" "${3:-github-actions}"; }
OK="[$(cr completed '"success"')]"
set_all() { rm -rf "$STATE"; mkdir -p "$STATE"; for n in "${NAMES[@]}"; do printf '%s' "$1" > "$STATE/$(key "$n")"; done; }
set_one() { printf '%s' "$2" > "$STATE/$(key "$1")"; rm -f "$STATE/$(key "$1").n"; }
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
run() { WAIT_SECONDS=${WS:-5} timeout 20 "$here/wait-checks.sh" "$@" >/dev/null 2>&1; }

set_all "$OK"; run "$A" || fail "все зеленые не приняты"
run "abc" && fail "короткий sha принят"
run "$(printf 'A%.0s' {1..40})" && fail "sha в верхнем регистре принят"
run "${A}0" && fail "sha длиннее 40 принят"
set_one frontend "[$(cr completed '"failure"')]"; run "$A" && fail "упавшая проверка принята"
set_all "$OK"; set_one backend "[$(cr completed '"cancelled"')]"; run "$A" && fail "отмененная проверка принята"
set_all "$OK"; set_one backend "[$(cr completed '"skipped"')]"; run "$A" && fail "пропущенная проверка принята"
set_all "$OK"; set_one backend "[$(cr completed '"neutral"')]"; run "$A" && fail "нейтральная проверка принята"
set_all "$OK"; set_one backend "[]"; WS=0 run "$A" && fail "нет проверки, а принято"
set_all "$OK"; set_one backend "seq:[];;[$(cr in_progress null)];;$OK"; run "$A" || fail "проверка, которая еще не началась, а потом прошла, не дождались"
set_all "$OK"; set_one "Нет содержимого внешних клиентов" "[$(cr in_progress null)]"; WS=0 run "$A" && fail "незавершенная проверка принята по сроку"
s=$(date +%s); WS=1 run "$A" || true; [ $(( $(date +%s) - s )) -lt 8 ] || fail "срок ожидания не соблюден"
set_all "$OK"; set_one backend "seq:[$(cr queued null)];;[$(cr completed '"failure"')]"; run "$A" && fail "падение после ожидания принято"
set_all "$OK"; set_one backend "[$(cr completed '"success"' other-app)]"; WS=0 run "$A" && fail "зеленая проверка чужого приложения принята"
set_all "$OK"; set_one backend "[$(cr completed '"success"' github-actions 2026-12-16T09:00:00Z),$(cr completed '"failure"' github-actions 2026-12-16T11:00:00Z)]"
run "$A" && fail "принята старая зеленая при новой упавшей"
set_all "$OK"; set_one frontend FAIL; WS=600 run "$A" && fail "постоянный сбой API принят"
set_all "$OK"; set_one frontend FAIL; s=$(date +%s); WS=600 run "$A" || true; [ $(( $(date +%s) - s )) -lt 10 ] || fail "постоянный сбой API ждет весь срок"
set_all "$OK"; set_one frontend "seq:FAIL;;FAIL;;$OK"; run "$A" || fail "два сбоя API подряд не пережиты"
P="[$(cr in_progress null)]"; set_all "$OK"; set_one frontend "seq:FAIL;;FAIL;;FAIL;;FAIL;;$P;;FAIL;;FAIL;;FAIL;;FAIL;;$OK"; run "$A" || fail "счетчик сбоев API не сбрасывается после удачного круга"
# упавшая проверка: отказ сразу, не по сроку
set_all "$OK"; set_one frontend "[$(cr completed '"failure"')]"; s=$(date +%s); WS=600 run "$A" && fail "упавшая принята"
[ $(( $(date +%s) - s )) -lt 8 ] || fail "упавшая проверка ждет срок вместо отказа"
# порядок в ответе API не важен: решает самая поздняя по started_at
set_all "$OK"; set_one backend "[$(cr completed '"failure"' github-actions 2026-12-16T11:00:00Z),$(cr completed '"success"' github-actions 2026-12-16T09:00:00Z)]"
run "$A" && fail "принята старая зеленая при новой упавшей (обратный порядок)"
set_all "$OK"; set_one backend "[$(cr completed '"success"' github-actions 2026-12-16T11:00:00Z),$(cr completed '"failure"' github-actions 2026-12-16T09:00:00Z)]"
run "$A" || fail "не принята новая зеленая при старой упавшей"
# ни одной проверки (коммит без CI): отказ после NONE_GRACE_SECONDS, а не по общему сроку
rm -rf "$STATE"; mkdir -p "$STATE"; s=$(date +%s); WS=600 NONE_GRACE_SECONDS=1 run "$A" && fail "коммит без проверок принят"
[ $(( $(date +%s) - s )) -lt 8 ] || fail "коммит без проверок ждет весь срок"
# CI отменен до первой проверки: отказ сразу и с понятной причиной, не через NONE_GRACE_SECONDS
runs() { printf '%s' "$1" > "$STATE/run-$A-push"; }
C='{"id":7,"status":"completed","conclusion":"cancelled"}'
set_all "[]"; runs "[$C]"; s=$(date +%s)
out=$(WAIT_SECONDS=600 timeout 20 "$here/wait-checks.sh" "$A" 2>&1) && fail "коммит с отмененным CI принят"
[ $(( $(date +%s) - s )) -lt 8 ] || fail "отмененный CI ждет срок вместо отказа"
grep -q "CI коммита $A отменен" <<<"$out" || fail "причина отказа не названа: $out"
# отказ только по последнему запуску: перезапуск или новый запуск ждем (в ответе API порядок любой)
later() { for n in "${NAMES[@]}"; do set_one "$n" "seq:[];;[];;$OK"; done; }
for r in "[$C,{\"id\":9,\"status\":\"queued\",\"conclusion\":null}]" "[{\"id\":9,\"status\":\"in_progress\",\"conclusion\":null},$C]" \
  '[{"id":7,"status":"completed","conclusion":"success"}]' '[]' FAIL; do
  set_all "[]"; later; runs "$r"; run "$A" || fail "проверки еще начнутся, а выкат отклонен: запуски $r"
done
# хотя бы одна проверка есть: решают проверки, а не состояние запуска
set_all "$OK"; runs "[$C]"; set_one backend "seq:[$(cr in_progress null)];;$OK"
run "$A" || fail "идущая проверка отклонена из-за отмененного запуска"
# часть проверок уже идет: короткий срок «ни одной» не срабатывает
set_all "[]"; set_one backend "seq:[$(cr in_progress null)];;[$(cr in_progress null)];;$OK"
for n in frontend "Кабинет в браузере (демо-API)" "Нет содержимого внешних клиентов"; do set_one "$n" "seq:[];;[];;$OK"; done
NONE_GRACE_SECONDS=0 run "$A" || fail "срок «ни одной» сработал, хотя проверка уже шла"
GITHUB_REPOSITORY='' run "$A" && fail "без GITHUB_REPOSITORY принято"
echo "wait-checks: все проверки прошли"
