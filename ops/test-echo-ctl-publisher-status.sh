#!/usr/bin/env bash
# Issue 621: echo-ctl publisher-status (publisher_queue) и publication-decide (publication_decide): только текущий релиз и head миграций,
# вывод в канал SSH (публичный журнал Actions) только из белого списка знаков и без адресов, ошибки python только в журнал сервера,
# аргументы решения строго проверяются до python. Root не нужен: python и релиз заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
LOG=$T/ctl.log
eval "$(grep -E '^log\(\) \{' "$here/echo-ctl")"   # настоящие log() и die(): log пишет и в stderr, то есть в канал SSH
eval "$(grep -E '^die\(\) \{' "$here/echo-ctl")"
[[ "$(type -t log)" == function && "$(type -t die)" == function ]] || fail "log и die не найдены в echo-ctl"
eval "$(sed -n '/^schema_state() {/,/^}/p; /^schema_gate() {/,/^}/p; /^publisher_queue() {/,/^}/p' "$here/echo-ctl")"
eval "$(sed -n '/^publication_decide() {/,/^}/p' "$here/echo-ctl")"
[[ "$(type -t publisher_queue)" == function && "$(type -t publication_decide)" == function ]] || fail "функции не найдены в echo-ctl"

SHA=$(printf 'c%.0s' {1..40})
ROOT=$T/opt; VENVS=$T/venvs
mkdir -p "$ROOT/releases/$SHA/api" "$VENVS/vid/bin"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
release_api() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] || die "неверный идентификатор релиза"; echo "$1" >> "$T/rel"; printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
MODE=ok
STATUS_OUT=$'pending 2\nunknown 1\nunknown_over_24h 0\nrestore_hold no\nrestore_check 0\nalerts_pending 1 oldest_age_s нет данных max_tries 3\nattention_unknown 1'
ATT_OUT=$'attention_unknown 1\npublication 11111111-1111-4111-8111-111111111111 client 22222222-2222-4222-8222-222222222222 channel site status unknown needs_human yes maybe_posted yes reason stale_publishing age_h 3 actions published,not_published,failed'
run_py_as_echo() {  # run_py_as_echo VID API args...
  shift 2
  echo "py: $*" >> "$T/calls"
  case "$*" in
    "-m alembic current") echo "${HEADS:-0054 (head)}"; return 0 ;;
    "-m echo_api.publishing status")
      [[ "${PGOPTIONS:-}" == '-c default_transaction_read_only=on' ]] || { echo "status без только чтения" >&2; return 9; }
      case "$MODE" in
        ok|attcrash) printf '%s\n' "$STATUS_OUT" ;;
        crash) echo "Traceback: postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; return 1 ;;
        url) printf '%s\n' "$STATUS_OUT" "note https://kuhni.ru/x" ;;
        cyrillic) printf '%s\n' "$STATUS_OUT" "клиент Кухни" ;;
        mail) printf '%s\n' "$STATUS_OUT" "x ivan@example.ru" ;;
        noalerts) echo "pending 1" ;;
        overdue) printf '%s\n' "${STATUS_OUT/oldest_age_s нет данных/oldest_age_s 3601}" ;;
        fresh) printf '%s\n' "${STATUS_OUT/oldest_age_s нет данных/oldest_age_s 3600}" ;;
        none) printf '%s\n' "${STATUS_OUT/alerts_pending 1 oldest_age_s нет данных/alerts_pending 0 oldest_age_s нет данных}" ;;
      esac ;;
    "-m echo_api.publishing attention")
      [[ "${PGOPTIONS:-}" == '-c default_transaction_read_only=on' ]] || { echo "attention без только чтения" >&2; return 9; }
      [[ "$MODE" == attcrash ]] && { echo "publication x https://kuhni.ru"; echo "postgresql://echo_app:TOPSECRET@h/echo" >&2; return 1; }
      printf '%s\n' "$ATT_OUT" ;;
    "-m echo_api.publishing decide "*|"-m echo_api.publishing retry "*)
      case "$MODE" in
        refused) echo "decide: not_waiting" >&2; return 3 ;;
        leak) echo 'Traceback postgresql+psycopg://echo_app:TOPSECRET@h/echo {"url": "https://kuhni.ru/x", "email": "ivan@kuhni.ru"} клиент Кухни Иванова' >&2; return 1 ;;
        *) echo "decide 11111111-1111-4111-8111-111111111111 status failed" ;;
      esac ;;
  esac
}
: > "$T/calls"; : > "$T/rel"; : > "$LOG"
try() { set +e; ( set -e; "$@" ) >"$T/o" 2>"$T/e"; rc=$?; set -e; }
tmp_before=$(find /var/tmp -maxdepth 1 -name 'echo-pq.*' 2>/dev/null | wc -l)

# 1. обычный ответ: status и attention подряд в режиме только чтения, «нет данных» заменено на «-», текущий релиз
try publisher_queue
[[ $rc -eq 0 ]] || fail "код не 0: $(cat "$T/o" "$T/e")"
grep -q '^alerts_pending 1 oldest_age_s - max_tries 3$' "$T/o" || fail "строка оповещений: $(cat "$T/o")"
grep -q '^publication 11111111-1111-4111-8111-111111111111 client ' "$T/o" || fail "нет строки очереди"
grep -qx 'alerts_overdue yes' "$T/o" || fail "возраст неизвестен, недоставленное есть: должно быть alerts_overdue yes"
[[ "$(sort -u "$T/rel")" == "$SHA" ]] || fail "использован не текущий релиз"
# 1а. итог оповещений: старше часа yes, ровно час no, нет недоставленных no
for c in overdue:yes fresh:no none:no; do
  MODE=${c%%:*}; try publisher_queue
  [[ $rc -eq 0 ]] && grep -qx "alerts_overdue ${c##*:}" "$T/o" || fail "режим ${c%%:*}: $(grep alerts_ "$T/o")"
done
# 2. сбой status: отказ без вывода; сбой attention: status печатается, attention_unavailable, частичный вывод attention не печатается
MODE=crash; : > "$LOG"; try publisher_queue
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой status принят (rc=$rc)"
[[ "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *postgresql* ]] || fail "ошибка python в канале: $(cat "$T/e")"
[[ "$(cat "$LOG")" != *TOPSECRET* && "$(cat "$LOG")" == *'://***'* ]] || fail "журнал сервера: $(cat "$LOG")"
MODE=attcrash; : > "$LOG"; try publisher_queue
[[ $rc -eq 0 ]] && grep -qx 'attention_unavailable 1' "$T/o" && grep -q '^alerts_pending 1 ' "$T/o" && grep -qx 'alerts_overdue yes' "$T/o" || fail "сбой attention: rc=$rc $(cat "$T/o")"
[[ "$(cat "$T/o" "$T/e")" != *kuhni* && "$(cat "$T/o" "$T/e")" != *TOPSECRET* && "$(cat "$LOG")" != *TOPSECRET* ]] || fail "сбой attention: утечка"
# 3. недопустимый вывод не печатается даже частично
for m in url cyrillic mail noalerts; do
  MODE=$m; try publisher_queue
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "режим $m: вывод принят (rc=$rc): $(head -c 200 "$T/o")"
done
# 4. миграции не на head, нет релиза: отказ без python
MODE=ok; HEADS=0024; rc=0; ( publisher_queue ) >"$T/o" 2>"$T/e" || rc=$?; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "не head: принято"; unset HEADS
# 4а. база новее кода (откат через миграцию): сама сводка идет, а для publisher-enable (refuse) ее нет, python не запускается (Issue 630)
eval "$(declare -f run_py_as_echo | sed '1s/^run_py_as_echo/run_py_ok/')"
run_py_as_echo() { [[ "$*" != *"-m alembic current" ]] || { echo "FAILED: Can't locate revision identified by '0999'"; return 255; }; : > "$T/python-called"; run_py_ok "$@"; }
rm -f "$T/python-called"; rc=0; ( publisher_queue ) >"$T/o" 2>"$T/e" || rc=$?; [[ $rc -eq 0 && -e $T/python-called ]] && grep -q '^alerts_overdue ' "$T/o" || fail "база новее кода: сводки нет (rc=$rc)"
rm -f "$T/python-called"; rc=0; ( publisher_queue refuse ) >"$T/o" 2>"$T/e" || rc=$?; [[ $rc -ne 0 && ! -s $T/o && ! -e $T/python-called ]] || fail "база новее кода: сводка для publisher-enable выдана"
eval "$(declare -f run_py_ok | sed '1s/^run_py_ok/run_py_as_echo/')"
[[ "$(find /var/tmp -maxdepth 1 -name 'echo-pq.*' 2>/dev/null | wc -l)" == "$tmp_before" ]] || fail "остался временный каталог"

# 5. решение: аргументы проверяются до python; «не вышла» и подтверждение недоступны
C=22222222-2222-4222-8222-222222222222; P=aaaaaaaa-1111-4111-8111-11111111111b; W=octocat-bot:123456
for bad in "x $P failed $W" "$C ${P^^} failed $W" "$C $P published $W" "$C $P not_published $W" "$C $P failed yes" "$C $P failed 'a b:1'" "$C $P failed 'x[bot]:1'" "$C $P 'failed;id' $W" "$C $P retry --confirm"; do
  : > "$T/calls"; eval "set -- $bad"; rc=0; ( publication_decide "$@" ) >"$T/o" 2>"$T/e" || rc=$?
  [[ $rc -ne 0 ]] || fail "аргументы приняты: $bad"
  ! grep -q 'echo_api.publishing' "$T/calls" || fail "python вызван при неверных аргументах: $bad"
done
MODE=ok; : > "$T/calls"; : > "$LOG"; rc=0; ( publication_decide "$C" "$P" failed "$W" ) >"$T/o" 2>"$T/e" || rc=$?
[[ $rc -eq 0 ]] && grep -q "py: -m echo_api.publishing decide $C $P failed$" "$T/calls" || fail "decide failed: $(cat "$T/calls" "$T/e")"
grep -q "by $W: код 0" "$LOG" || fail "кто решал не записан в журнал сервера: $(cat "$LOG")"
: > "$T/calls"; ( publication_decide "$C" "$P" retry "$W" ) >"$T/o" 2>"$T/e"
grep -q "py: -m echo_api.publishing retry $C $P$" "$T/calls" || fail "retry: $(cat "$T/calls")"
! grep -q -- '--confirm' "$T/calls" || fail "подтверждение передано"
# 6. отказ python: код наружу, текст только из белого списка; трассировка с адресом, почтой, именем и паролем не выходит ни в stdout, ни в stderr
MODE=refused; rc=0; ( publication_decide "$C" "$P" failed "$W" ) >"$T/o" 2>"$T/e" || rc=$?
[[ $rc -eq 3 && "$(cat "$T/o")" == "decide: not_waiting" ]] || fail "отказ: rc=$rc $(cat "$T/o")"
MODE=leak; : > "$LOG"; rc=0; ( publication_decide "$C" "$P" failed "$W" ) >"$T/o" 2>"$T/e" || rc=$?
both=$(cat "$T/o" "$T/e")
[[ $rc -ne 0 ]] || fail "сбой принят"
for w in TOPSECRET kuhni ivan@ Иванова postgresql; do [[ "$both" != *"$w"* ]] || fail "утечка в канал SSH ($w): $both"; done
[[ "$(cat "$LOG")" != *TOPSECRET* && "$(cat "$LOG")" == *kuhni* ]] || fail "журнал сервера: $(cat "$LOG")"
# 7. ветки и список команд в echo-ctl
grep -qE '^  publisher-status\)' "$here/echo-ctl" && grep -qE '^  publication-decide\)' "$here/echo-ctl" || fail "нет веток в echo-ctl"
grep -q 'publisher_queue || rc=\$?' "$here/echo-ctl" && grep -q 'publication_decide "\$2" "\$3" "\$4" "\$5" || rc=\$?' "$here/echo-ctl" || fail "вызовы не в контексте || rc=\$?"
grep -q '| publisher-status | publication-decide КЛИЕНТ ПУБЛИКАЦИЯ ИСХОД КТО |' "$here/echo-ctl" || fail "команд нет в списке"
echo "OK: publisher-status, publication-decide"
