#!/usr/bin/env bash
# Issue 857: echo-ctl metrika-probe (функция metrika_probe, проба контентной аналитики Метрики на счетчике разрешенного сайта): метка сайта, только текущий
# релиз и head миграций, ключ токена только в окружении python (не в аргументах), вывод в канал SSH (публичный журнал Actions) только из белого списка знаков
# без адресов, отказ запуска (код 3) печатает причину, ошибки python только в журнал сервера, временные файлы не остаются. Root не нужен: python и релиз заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
die() { echo "die: $*" >&2; exit 1; }
LOG=$T/ctl.log
log() { echo "log: $*" >> "$T/log"; }
eval "$(sed -n '/^schema_state() {/,/^}/p; /^schema_gate() {/,/^}/p; /^metrika_probe() {/,/^}/p' "$here/echo-ctl")"
[[ "$(type -t metrika_probe)" == function ]] || fail "функция metrika_probe не найдена в echo-ctl"

SHA=$(printf 'c%.0s' {1..40})
ROOT=$T/opt; VENVS=$T/venvs; ETC=$T/etc
mkdir -p "$ROOT/releases/$SHA/api" "$VENVS/vid/bin" "$ETC"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
printf 'TOKEN_ENC_KEY=%s\n' "$(printf 'A%.0s' {1..43})" > "$ETC/token.env"
release_api() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] || die "неверный идентификатор релиза"; echo "$1" >> "$T/rel"; printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
load_token_env() {  # как настоящая: массив TENV из файла
  TENV=(); local line
  while IFS= read -r line || [[ -n "$line" ]]; do [[ -z "$line" ]] || TENV+=("$line"); done < "$1"
  (( ${#TENV[@]} >= 1 )) || die "в token.env нет TOKEN_ENC_KEY"
}
MODE=ok
OK_OUT=$'metrika-probe: schema=1 site=lida days=90 to=2026-12-15\nm0: http=200 id_ok=1 tz=europe_moscow tz_min=180 pub_keys=0 pub_on=- pub_schema=-\np1: http=200 rows=3 sampled=0 rounded=0 query=1 cols=1 order=1\np2: http=400 etype=invalid_parameter\nv1g: skipped=no_goal\ndone: probes=4 ok=2'
REFUSED=$'metrika-probe: refused reason=token_expiring'
run_py_as_echo() {  # run_py_as_echo VID API args...
  shift 2
  echo "py: $* key=${TOKEN_ENC_KEY:+set} ro=${PGOPTIONS:-}" >> "$T/calls"
  case "$*" in
    "-m alembic current") echo "${HEADS:-0078 (head)}"; return 0 ;;
    "-m echo_api.metrika_probe "*)
      case "$MODE" in
        ok) printf '%s\n' "$OK_OUT" ;;
        refused) printf '%s\n' "$REFUSED"; return 3 ;;
        crash) echo "Traceback: postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; return 1 ;;
        partial) printf '%s\n' "$OK_OUT"; return 1 ;;
        leak) echo "postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; printf '%s\n' "$OK_OUT" ;;
        cyrillic) printf '%s\n' "$OK_OUT" "p0: Секретная страница" ;;
        url) printf '%s\n' "$OK_OUT" "p0: https://lida-ai.ru/blog/x/" ;;
        mail) printf '%s\n' "$OK_OUT" "p0: ivan@example.ru" ;;
        quote) printf '%s\n' "$OK_OUT" "p0: x=\"7654321\"" ;;
        nohead) echo 'something else' ;;
        text) echo 'Traceback (most recent call last)' ;;
        empty) : ;;
        big) awk 'BEGIN { print "metrika-probe: schema=1"; for (i = 0; i < 6000; i++) print "p0: http=200 rows=3 sampled=0" }' ;;
        long) printf 'metrika-probe: schema=1\n%s\n' "$(head -c 400 /dev/zero | tr '\0' a)" ;;
        refused_bad) printf 'metrika-probe: refused reason=x https://lida-ai.ru/\n'; return 3 ;;
      esac ;;
  esac
}
: > "$T/calls"; : > "$T/rel"; : > "$T/log"
tmp_before=$(find /var/tmp -maxdepth 1 -name 'echo-mprobe.*' 2>/dev/null | wc -l)
try() { set +e; ( set -e; "$@" ) >"$T/o" 2>"$T/e"; rc=$?; set -e; }

# 1. обычный ответ печатается без изменений; текущий релиз; метка передана модулю; ключ токена только в окружении python и только чтение базы
try metrika_probe lida
[[ $rc -eq 0 && "$(cat "$T/o")" == "$OK_OUT" ]] || fail "вывод изменен или код не 0 (rc=$rc): $(cat "$T/o" "$T/e")"
[[ "$(sort -u "$T/rel")" == "$SHA" ]] || fail "использован не текущий релиз: $(cat "$T/rel")"
grep -q 'py: -m echo_api.metrika_probe lida key=set ro=-c default_transaction_read_only=on$' "$T/calls" || fail "модуль пробы вызван без метки, ключа или режима только чтения: $(cat "$T/calls")"
[[ "$(cat "$T/o" "$T/e" "$LOG" "$T/log")" != *AAAAAAAAAA* ]] || fail "ключ токена в выводе или журнале"
# 2. отказ запуска (код 3): причина печатается, код выхода 3
MODE=refused; try metrika_probe lida
[[ $rc -eq 3 && "$(cat "$T/o")" == "$REFUSED" ]] || fail "отказ запуска: ожидались причина и код 3 (rc=$rc): $(cat "$T/o" "$T/e")"
MODE=refused_bad; try metrika_probe lida
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "отказ с адресом напечатан (rc=$rc): $(cat "$T/o")"
# 3. сбой python: отказ; в канал SSH ни текста ошибки, ни адреса базы; в журнал сервера без пароля
: > "$LOG"
MODE=crash; try metrika_probe lida
[[ $rc -ne 0 && $rc -ne 3 && ! -s "$T/o" ]] || fail "сбой python принят за успех (rc=$rc)"
[[ "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *Traceback* && "$(cat "$T/e")" != *postgresql* ]] || fail "текст ошибки python в канале SSH: $(cat "$T/e")"
[[ "$(cat "$LOG")" != *TOPSECRET* && "$(cat "$LOG")" == *'postgresql+psycopg://***'* ]] || fail "журнал сервера: пароль базы или нет записи: $(cat "$LOG")"
MODE=leak; : > "$LOG"; try metrika_probe lida
[[ $rc -eq 0 && "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/o")" != *TOPSECRET* && "$(cat "$LOG")" != *TOPSECRET* ]] || fail "пароль базы в сообщении успешной пробы"
MODE=partial; try metrika_probe lida
[[ $rc -ne 0 && $rc -ne 3 && ! -s "$T/o" ]] || fail "частичный вывод при падении python напечатан (rc=$rc)"
# 4. недопустимый вывод не печатается ни частично
for m in cyrillic url mail quote nohead text empty big long; do
  MODE=$m; try metrika_probe lida
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "режим $m: вывод принят (rc=$rc): $(head -c 200 "$T/o")"
done
# 5. неверная метка: отказ до python (заглавные, пробел, точка с запятой, пусто, слишком длинная)
MODE=ok; : > "$T/calls"
for bad in 'Lida' 'li da' 'lida;id' '' '-lida' "$(head -c 40 /dev/zero | tr '\0' a)"; do
  try metrika_probe "$bad"; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "метка «$bad» принята (rc=$rc)"
done
[[ ! -s "$T/calls" ]] || fail "python вызван с неверной меткой: $(cat "$T/calls")"
# 6. сбой mktemp: отказ даже в контексте `|| rc=$?`, пробы не идут
: > "$T/calls"
mktemp() { return 1; }
rc=0; ( metrika_probe lida ) >"$T/o" 2>"$T/e" || rc=$?
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой mktemp принят (rc=$rc)"
[[ "$(grep -c 'metrika_probe' "$T/calls")" == 0 ]] || fail "python вызван без рабочего каталога"
mktemp() { echo ""; }
rc=0; ( metrika_probe lida ) >"$T/o" 2>"$T/e" || rc=$?
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "пустой каталог mktemp принят (rc=$rc)"
unset -f mktemp
# 7. миграции не на head, нет окружения, нет релиза, нет token.env: отказ без вызова модуля
ctx() { rc=0; ( metrika_probe lida ) >"$T/o" 2>"$T/e" || rc=$?; }
: > "$T/calls"
HEADS="0024"; ctx; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "миграции не на head: принято"; unset HEADS
mv "$VENVS/vid" "$VENVS/vid.off"; ctx; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет окружения: принято"; mv "$VENVS/vid.off" "$VENVS/vid"
mv "$ETC/token.env" "$ETC/token.env.off"; : > "$ETC/token.env"; ctx; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "пустой token.env принят"; mv "$ETC/token.env.off" "$ETC/token.env"
grep -q 'metrika_probe' "$T/calls" && fail "модуль вызван при отказе подготовки: $(cat "$T/calls")"
: > "$T/calls"
rm "$ROOT/current"; ctx; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет текущего релиза: принято (rc=$rc)"
[[ ! -s "$T/calls" ]] || fail "python вызван без релиза: $(cat "$T/calls")"
ln -s "$ROOT/releases/$SHA" "$ROOT/current"
# 8. временные каталоги не остаются
[[ "$(find /var/tmp -maxdepth 1 -name 'echo-mprobe.*' 2>/dev/null | wc -l)" == "$tmp_before" ]] || fail "остался временный каталог в /var/tmp"
# 9. ветка в echo-ctl: один аргумент, вызов в контексте || rc=$?, команда в списке допустимых, очистка по EXIT и сигналу
grep -qE '^  metrika-probe\)' "$here/echo-ctl" || fail "в echo-ctl нет ветки metrika-probe"
branch=$(sed -n '/^  metrika-probe)/,/exit "\$rc" ;;/p' "$here/echo-ctl")
grep -q 'metrika_probe "\$2" || rc=\$?' <<< "$branch" || fail "вызов metrika_probe не в контексте || rc=\$?, как в echo-ctl (тест выше его моделирует)"
grep -q '\$# -eq 2' <<< "$branch" || fail "в ветке metrika-probe нет проверки числа аргументов"
grep -q "trap 'rm -rf -- \"\${mprobe_work:-}\"' EXIT" <<< "$branch" || fail "в ветке metrika-probe нет очистки временного каталога по EXIT"
grep -q "trap 'exit 1' HUP INT TERM" <<< "$branch" || fail "в ветке metrika-probe нет выхода по сигналу"
grep -q '^  \*) die "команды:.*| metrika-probe МЕТКА |' "$here/echo-ctl" || fail "metrika-probe нет в списке команд"
echo "OK: metrika-probe"
