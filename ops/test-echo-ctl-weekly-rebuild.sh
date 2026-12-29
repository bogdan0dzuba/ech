#!/usr/bin/env bash
# Issue 747: echo-ctl weekly-rebuild: аргументы проверяются до python, причина это код из списка, наружу (публичный журнал Actions)
# идет только код итога, остальное в журнал сервера. Root не нужен: python и релиз заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
LOG=$T/ctl.log
eval "$(grep -E '^(log|die)\(\) \{' "$here/echo-ctl")"   # настоящие: log пишет и в stderr, то есть в канал SSH
eval "$(sed -n '/^schema_state() {/,/^}/p; /^schema_gate() {/,/^}/p; /^weekly_rebuild() {/,/^}/p; /^load_token_env() {/,/^}/p' "$here/echo-ctl")"
KEY=$(printf 'k%.0s' {1..43}); ETC=$T/etc; mkdir "$ETC"; printf 'TOKEN_ENC_KEY=%s\n' "$KEY" > "$ETC/token.env"
[[ "$(type -t log)$(type -t die)$(type -t weekly_rebuild)" == functionfunctionfunction ]] || fail "функции не найдены в echo-ctl"

SHA=$(printf 'c%.0s' {1..40})
ROOT=$T/opt; VENVS=$T/venvs
mkdir -p "$ROOT/releases/$SHA/api" "$VENVS/vid/bin"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
release_api() { [[ "$1" == "$SHA" ]] || die "не текущий релиз"; printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
MODE=built
run_py_as_echo() {
  shift 2
  if [[ "$*" == "-m alembic current" ]]; then echo "${HEADS:-0154 (head)}"; return 0; fi
  printf '%s\n' "$@" > "$T/args"
  [[ "${TOKEN_ENC_KEY:-}" == "$KEY" ]] || { echo "отказ: key_unavailable"; return 2; }
  case "$MODE" in
    built) echo "итог: built" ;;
    busy) echo "итог: busy"; return 1 ;;
    refused) echo "отказ: not_built" >&2; return 2 ;;
    leak) echo 'Traceback postgresql+psycopg://echo_app:TOPSECRET@h/echo клиент kuhni ivan@kuhni.ru' >&2; return 1 ;;
    mixed) echo "итог: built для kuhni"; return 0 ;;
  esac
}
W=octocat-bot:123456
try() { rm -f "$T/args"; : > "$LOG"; rc=0; ( weekly_rebuild "$@" ) >"$T/o" 2>&1 || rc=$?; }

# 1. удача: точные аргументы python, код итога и кто запускал в журнале
try 3 2026-12-21 source_corrected "$W"
[[ $rc == 0 ]] || fail "код $rc: $(cat "$T/o")"
printf '%s\n' -m echo_api.weekly_report rebuild --client-number 3 --week 2026-12-21 --reason "Источник уточнил числа ($W)" | cmp -s - "$T/args" || fail "аргументы: $(cat "$T/args")"
grep -q "weekly-rebuild: клиент 3, неделя 2026-12-21, source_corrected, $W: итог: built, код 0$" "$T/o" || fail "вывод: $(cat "$T/o")"
try 3 2026-12-21 late_data "$W"; grep -qx "Данные пришли после сборки ($W)" "$T/args" || fail "причина late_data"
try 3 2026-12-21 bug_fixed "$W"; grep -qx "Исправлена ошибка расчета ($W)" "$T/args" || fail "причина bug_fixed"
# 2. неверные аргументы до python не доходят
for bad in "0 2026-12-21 bug_fixed $W" "kuhni 2026-12-21 bug_fixed $W" "123456 2026-12-21 bug_fixed $W" "3 21.12.2026 bug_fixed $W" "3 2026-12-21; bug_fixed $W" \
  "3 2026-12-21 other $W" "3 2026-12-21 bug_fixed octocat" "3 2026-12-21 bug_fixed -x:1"; do
  # shellcheck disable=SC2086  # слова намеренно разделяются
  try $bad; [[ $rc != 0 && ! -e "$T/args" ]] || fail "аргументы приняты: $bad"
done
# 3. коды python доходят, посторонний вывод наружу нет
MODE=busy; try 3 2026-12-21 bug_fixed "$W"; [[ $rc == 1 ]] && grep -q 'итог: busy, код 1$' "$T/o" || fail "busy: $rc $(cat "$T/o")"
MODE=refused; try 3 2026-12-21 bug_fixed "$W"; [[ $rc == 2 ]] && grep -q 'отказ: not_built, код 2$' "$T/o" || fail "отказ: $rc $(cat "$T/o")"
MODE=leak; try 3 2026-12-21 bug_fixed "$W"; [[ $rc == 1 ]] && grep -q 'ответа нет' "$T/o" || fail "сбой: $rc $(cat "$T/o")"
for w in TOPSECRET kuhni ivan@ postgresql Traceback; do ! grep -q -- "$w" "$T/o" || fail "утечка в канал SSH: $w"; done
grep -q 'kuhni' "$LOG" && ! grep -q TOPSECRET "$LOG" || fail "журнал сервера: $(cat "$LOG")"
# ключ платформы доходит до python только окружением: ни в аргументах, ни в выводе, ни в журнале его нет; без token.env отказ
MODE=built; try 3 2026-12-21 bug_fixed "$W"; [[ $rc == 0 ]] && ! grep -q "$KEY" "$T/args" "$T/o" "$LOG" || fail "ключ платформы: код $rc"
[[ -z "${TOKEN_ENC_KEY:-}" ]] || fail "ключ остался в окружении echo-ctl"
mv "$ETC/token.env" "$ETC/off"; try 3 2026-12-21 bug_fixed "$W"; [[ $rc != 0 && ! -e "$T/args" ]] || fail "без token.env принято"; mv "$ETC/off" "$ETC/token.env"
MODE=mixed; try 3 2026-12-21 bug_fixed "$W"; ! grep -q kuhni "$T/o" || fail "лишний текст в строке итога вышел наружу"
# 4. миграции не на head: python отчета не запускается
MODE=built HEADS=0024; try 3 2026-12-21 bug_fixed "$W"; [[ $rc != 0 && ! -e "$T/args" ]] || fail "не head: принято"
# 5. ветка и список команд; workflow передает те же причины
grep -q 'weekly_rebuild "\$2" "\$3" "\$4" "\$5" || rc=\$?' "$here/echo-ctl" && grep -q '| weekly-rebuild НОМЕР НЕДЕЛЯ ПРИЧИНА КТО |' "$here/echo-ctl" || fail "нет ветки или команды в списке"
wf=$here/../.github/workflows/launch-api.yml
grep -q 'options: \[не выбрана, source_corrected, late_data, bug_fixed\]' "$wf" && grep -qF '"$ctl weekly-rebuild $WEEK_CLIENT $WEEK_START $WEEK_REASON $who"' "$wf" || fail "launch-api.yml не передает weekly-rebuild"
echo "OK: weekly-rebuild"
