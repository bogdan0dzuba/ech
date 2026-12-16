#!/usr/bin/env bash
# Issue 553: echo-ctl numbers (функция numbers_summary, сводка чисел клиентов без входа): только текущий релиз и head миграций, вывод в канал SSH
# (публичный журнал Actions) только из белого списка знаков и без адресов, ошибки python только в журнал сервера, временные файлы не остаются.
# Root не нужен: python и релиз заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
die() { echo "die: $*" >&2; exit 1; }
LOG=$T/ctl.log
log() { echo "log: $*" >> "$T/log"; }
eval "$(sed -n '/^numbers_summary() {/,/^}/p' "$here/echo-ctl")"
[[ "$(type -t numbers_summary)" == function ]] || fail "функция numbers_summary не найдена в echo-ctl"

SHA=$(printf 'b%.0s' {1..40})
ROOT=$T/opt; VENVS=$T/venvs
mkdir -p "$ROOT/releases/$SHA/api" "$VENVS/vid/bin"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
release_api() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] || die "неверный идентификатор релиза"; echo "$1" >> "$T/rel"; printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
MODE=ok
OK_OUT=$'numbers: schema=1 generated=2026-12-16T07:00Z clients=1\nclient 1 internal=lida account=- site=yes selected: counter=yes webmaster=yes gsc=yes ga4=yes wm_state=VERIFIED\n  metrika/goals: status=ok reason=- values=2/2 data=2026-12-15 period=2026-11-15..2026-12-14 attempt=2026-12-16T03:39Z result=ok\ntotals (first source of each group: goals, indexing, google_search, google_traffic):\n  metrika: ok=1'
run_py_as_echo() {  # run_py_as_echo VID API args...
  shift 2
  echo "py: $*" >> "$T/calls"
  case "$*" in
    "-m alembic current") echo "${HEADS:-0046 (head)}"; return 0 ;;
    "-m echo_api.numbers_summary")
      case "$MODE" in
        ok) printf '%s\n' "$OK_OUT" ;;
        crash) echo "Traceback: postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; return 1 ;;
        leak) echo "postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; printf '%s\n' "$OK_OUT" ;;
        cyrillic) printf '%s\n' "$OK_OUT" "client 2: Секретное Имя" ;;
        url) printf '%s\n' "$OK_OUT" "  note: https://example.ru/page" ;;
        mail) printf '%s\n' "$OK_OUT" "  login ivan@example.ru" ;;
        quote) printf '%s\n' "$OK_OUT" "  x=\"7654321\"" ;;
        nohead) echo 'something else' ;;
        text) echo 'Traceback (most recent call last)' ;;
        empty) : ;;
        big) awk 'BEGIN { print "numbers: schema=1"; for (i = 0; i < 30000; i++) print "client 1 internal=no account=- site=yes" }' ;;  # короткие допустимые строки, но больше 1 МБ
        long) printf 'numbers: schema=1\n%s\n' "$(head -c 400 /dev/zero | tr '\0' a)" ;;
      esac ;;
  esac
}
: > "$T/calls"; : > "$T/rel"; : > "$T/log"
tmp_before=$(find /var/tmp -maxdepth 1 -name 'echo-numbers.*' 2>/dev/null | wc -l)
# try КОМАНДА...: как в echo-ctl, где действует set -e; код в rc, вывод в $T/o и $T/e
try() { set +e; ( set -e; "$@" ) >"$T/o" 2>"$T/e"; rc=$?; set -e; }

# 1. обычный ответ: печатается без изменений, использован текущий релиз
try numbers_summary
[[ $rc -eq 0 && "$(cat "$T/o")" == "$OK_OUT" ]] || fail "вывод изменен или код не 0 (rc=$rc): $(cat "$T/o" "$T/e")"
[[ "$(sort -u "$T/rel")" == "$SHA" ]] || fail "использован не текущий релиз: $(cat "$T/rel")"
grep -q 'py: -m echo_api.numbers_summary$' "$T/calls" || fail "модуль сводки не вызван"
# 2. сбой python: отказ; в канал SSH ни текста ошибки, ни адреса базы; в журнал сервера без пароля
: > "$LOG"
MODE=crash; try numbers_summary
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой python принят за успех (rc=$rc)"
[[ "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *Traceback* && "$(cat "$T/e")" != *postgresql* ]] || fail "текст ошибки python в канале SSH: $(cat "$T/e")"
[[ "$(cat "$LOG")" != *TOPSECRET* && "$(cat "$LOG")" == *'postgresql+psycopg://***'* ]] || fail "журнал сервера: пароль базы или нет записи: $(cat "$LOG")"
MODE=leak; : > "$LOG"; try numbers_summary
[[ $rc -eq 0 && "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/o")" != *TOPSECRET* && "$(cat "$LOG")" != *TOPSECRET* ]] || fail "пароль базы в сообщении успешной сводки"
# 3. недопустимый вывод не печатается ни частично: кириллица, адрес, почта, кавычки, не тот заголовок, пусто, слишком много, слишком длинная строка
for m in cyrillic url mail quote nohead text empty big long; do
  MODE=$m; try numbers_summary
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "режим $m: вывод принят (rc=$rc): $(head -c 200 "$T/o")"
done
# 4. сбой mktemp: отказ даже в контексте `|| rc=$?` (там set -e не действует), python не вызывается
MODE=ok; : > "$T/calls"
mktemp() { return 1; }
rc=0; ( numbers_summary ) >"$T/o" 2>"$T/e" || rc=$?
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой mktemp принят (rc=$rc)"
[[ "$(grep -c 'numbers_summary' "$T/calls")" == 0 ]] || fail "python вызван без рабочего каталога"
mktemp() { echo ""; }
rc=0; ( numbers_summary ) >"$T/o" 2>"$T/e" || rc=$?
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "пустой каталог mktemp принят (rc=$rc)"
unset -f mktemp
# 5. миграции не на head, нет окружения, нет релиза: отказ
HEADS="0024"; try numbers_summary; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "миграции не на head: принято"; unset HEADS
mv "$VENVS/vid" "$VENVS/vid.off"; try numbers_summary; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет окружения: принято"; mv "$VENVS/vid.off" "$VENVS/vid"
rm "$ROOT/current"; try numbers_summary; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет текущего релиза: принято"
# 6. временные каталоги не остаются
[[ "$(find /var/tmp -maxdepth 1 -name 'echo-numbers.*' 2>/dev/null | wc -l)" == "$tmp_before" ]] || fail "остался временный каталог в /var/tmp"
# 7. ветка в echo-ctl: аргументы, вызов в контексте || rc=$?, команда в списке допустимых и в справке
grep -qE '^  numbers\)' "$here/echo-ctl" && grep -q 'numbers без аргументов' "$here/echo-ctl" || fail "в echo-ctl нет ветки numbers"
branch=$(sed -n '/^  numbers)/,/exit "\$rc" ;;/p' "$here/echo-ctl")
grep -q 'numbers_summary || rc=\$?' <<< "$branch" || fail "вызов numbers_summary не в контексте || rc=\$?, как в echo-ctl (тест выше его моделирует)"
grep -q '^\*) \|^  \*) die "команды:.*| numbers |' "$here/echo-ctl" || fail "numbers нет в списке команд"
echo "OK: numbers"
