#!/usr/bin/env bash
# Issue 2060: echo-ctl niche-reach (функция niche_reach, замер записей в каналах ниши): запрос из stdin проверяется ДО python и доходит до него
# файлом, база только на чтение, ключ шифрования только в окружении, вывод строго одна строка JSON нужного вида, ошибки python только в журнал
# сервера (канал SSH уходит в публичный журнал Actions), общая блокировка echo-ctl отпущена до долгого чтения, два замера разом не идут,
# временные файлы не остаются. Root не нужен: python, релиз и chgrp заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
die() { echo "die: $*" >&2; exit 1; }
LOG=$T/ctl.log; ETC=$T/etc; mkdir -p "$T/run" "$T/tmp" "$ETC"
log() { echo "log: $*" >> "$T/log"; }
eval "$(sed -n '/^schema_state() {/,/^}/p; /^schema_gate() {/,/^}/p; /^load_token_env() {/,/^}/p; /^niche_reach() {/,/^}/p' "$here/echo-ctl" | sed -e "s#/run/echo#$T/run#g" -e "s#/var/tmp#$T/tmp#g")"
[[ "$(type -t niche_reach)" == function ]] || fail "функция niche_reach не найдена в echo-ctl"

SHA=$(printf 'a%.0s' {1..40})
ROOT=$T/opt; VENVS=$T/venvs
mkdir -p "$ROOT/releases/$SHA/api" "$VENVS/vid/bin"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
release_api() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] || die "неверный идентификатор релиза"; echo "$1" >> "$T/rel"; printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
chgrp() { echo "chgrp $*" >> "$T/chgrp"; }   # группы echo в песочнице нет
KEY=$(printf 'k%.0s' {1..43}); printf 'TOKEN_ENC_KEY=%s\n' "$KEY" > "$ETC/token.env"
ASK='{"items":[{"slug":"shop-ru","sources":[["telegram","kotly_msk"],["vk","kotly.rf-1"]]}],"schema":1}'
GOOD='{"counts":{"clients":1,"posts":0},"items":[{"slug":"shop-ru"}],"schema":1}'
MODE=ok
run_py_as_echo() {  # run_py_as_echo VID API args...
  shift 2
  case "$*" in
    "-m alembic current") echo "${HEADS:-0076 (head)}"; return 0 ;;
    "-m echo_api.niche_reach run "*)
      echo "py: $* key=${TOKEN_ENC_KEY:-нет} ro=${PGOPTIONS:-нет}" >> "$T/calls"
      local mf=${*: -1}
      [[ -f $mf && -r $mf ]] || { echo "запроса нет" >&2; return 2; }
      cp "$mf" "$T/seen"
      echo "stdin: $(cat | wc -c)" >> "$T/stdin"
      if ( exec 6>"$T/run/echo-ctl.lock"; flock -n 6 ); then echo free > "$T/common"; else echo held > "$T/common"; fi
      if ( exec 6>"$T/run/niche-reach.lock"; flock -n 6 ); then echo free > "$T/own"; else echo held > "$T/own"; fi
      case "$MODE" in
        ok) echo "$GOOD" ;;
        two) printf '%s\n%s\n' "$GOOD" "$GOOD" ;;
        text) echo 'Traceback (most recent call last)' ;;
        shape) echo '{"items":[],"schema":1}' ;;
        schema2) echo '{"counts":{},"items":[],"schema":2}' ;;
        empty) : ;;
        big) printf '{"counts":{"x":"%s"},"items":[],"schema":1}\n' "$(head -c 2100000 /dev/zero | tr '\0' a)" ;;
        two_code) echo "$GOOD"; return 2 ;;
        crash) echo "Traceback: postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; return 1 ;;
        leak) echo "postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; echo "$GOOD" ;;
      esac ;;
  esac
}
: > "$T/calls"; : > "$T/rel"; : > "$T/log"; : > "$T/stdin"
# try КОМАНДА... < вход: как в echo-ctl, где действует set -e; код в rc, вывод в $T/o и $T/e
try() { set +e; ( set -e; "$@" ) >"$T/o" 2>"$T/e"; rc=$?; set -e; }
# как в echo-ctl: взята общая блокировка (fd 8), пустая переменная и очистка по EXIT
nr() { exec 8>"$T/run/echo-ctl.lock"; flock -n 8 || die "общая блокировка занята"; reach_work=""; trap 'rm -rf -- "${reach_work:-}"' EXIT; niche_reach; }
printf '%s\n' "$ASK" > "$T/ask"

# 1. обычный ответ: запрос доходит до python файлом без изменений, stdin python пуст, текущий релиз, база только на чтение, ключ в окружении
try nr < "$T/ask"
[[ $rc -eq 0 && "$(cat "$T/o")" == "$GOOD" ]] || fail "обычный ответ: rc=$rc вывод=$(cat "$T/o") ошибка=$(cat "$T/e")"
cmp -s "$T/ask" "$T/seen" || fail "запрос изменен по дороге"
[[ "$(cat "$T/stdin")" == "stdin: 0" ]] || fail "python читает stdin: $(cat "$T/stdin")"
[[ "$(sort -u "$T/rel")" == "$SHA" ]] || fail "использован не текущий релиз: $(cat "$T/rel")"
grep -qE "^py: -m echo_api.niche_reach run $T/tmp/echo-reach\.[A-Za-z0-9]+/ask key=$KEY ro=-c default_transaction_read_only=on\$" "$T/calls" || fail "модуль вызван без ключа, без режима чтения или не с файлом: $(cat "$T/calls")"
grep -q 'chgrp echo ' "$T/chgrp" || fail "группа echo не выдана каталогу и запросу"
# 2. пока идет чтение, общая блокировка свободна (выкат не ждет), а своя занята: второй замер отказывает сразу и python не зовет
[[ "$(cat "$T/common")" == free ]] || fail "общая блокировка echo-ctl удерживается на все время замера"
[[ "$(cat "$T/own")" == held ]] || fail "своей блокировки нет: два замера пошли бы разом"
: > "$T/calls"
( exec 6>"$T/run/niche-reach.lock"; flock -n 6; try nr < "$T/ask"; [[ $rc -ne 0 && ! -s "$T/o" ]] && grep -q 'другой замер' "$T/e" ) || fail "второй замер разом принят"
[[ ! -s "$T/calls" ]] || fail "python вызван при идущем замере"
# 3. плохой запрос отвергается до python
bad() {  # bad ОПИСАНИЕ СОДЕРЖИМОЕ: файл подается как есть
  printf '%b' "$2" > "$T/abad"; : > "$T/calls"
  try nr < "$T/abad"
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "$1: принят (rc=$rc)"
  [[ ! -s "$T/calls" ]] || fail "$1: python вызван"
}
bad "пустой" ""
bad "нет перевода строки" "$ASK"
bad "две строки" "$ASK\n$ASK\n"
bad "другая схема" '{"items":[],"schema":2}\n'
bad "без списка" '{"items":{},"schema":1}\n'
bad "заглавные" '{"items":[{"slug":"Shop","sources":[]}],"schema":1}\n'
bad "пробелы" '{"items": [],"schema":1}\n'
bad "адрес" '{"items":["https://a/b"],"schema":1}\n'
bad "кириллица" '{"items":["канал"],"schema":1}\n'
bad "знак оболочки" '{"items":["$(id)"],"schema":1}\n'
bad "хвост после объекта" "$ASK;\n"
{ printf '{"items":["'; head -c 66000 /dev/zero | tr '\0' a; printf '"],"schema":1}\n'; } > "$T/abig"
: > "$T/calls"; try nr < "$T/abig"; [[ $rc -ne 0 && ! -s "$T/o" && ! -s "$T/calls" ]] || fail "запрос больше 64 КиБ принят (rc=$rc)"
# 4. любой код python кроме 0 это отказ; текст ошибки и адрес базы в канал SSH не идут, в журнал сервера без пароля
: > "$LOG"
MODE=crash; try nr < "$T/ask"
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой python принят за успех (rc=$rc)"
[[ "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *Traceback* && "$(cat "$T/e")" != *postgresql* ]] || fail "текст ошибки python в канале SSH: $(cat "$T/e")"
[[ "$(cat "$LOG")" != *TOPSECRET* && "$(cat "$LOG")" == *'postgresql+psycopg://***'* ]] || fail "журнал сервера: адрес базы с паролем или нет записи: $(cat "$LOG")"
MODE=two_code; try nr < "$T/ask"; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "код 2 принят (rc=$rc)"
MODE=leak; : > "$LOG"; try nr < "$T/ask"
[[ $rc -eq 0 && "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *postgresql* && "$(cat "$LOG")" != *TOPSECRET* ]] || fail "пароль базы в сообщении успешного замера"
# 5. вывод не того вида: не одна строка, не JSON со счетчиками и схемой 1, пустой, больше 2 МиБ
for m in two text shape schema2 empty big; do
  MODE=$m; try nr < "$T/ask"
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "режим $m: вывод принят (rc=$rc)"
done
MODE=ok
# 6. сбой подготовки в контексте `|| rc=$?`: python не вызывается
: > "$T/calls"
for stub in 'return 1' 'echo ""'; do
  eval "mktemp() { $stub; }"
  rc=0; ( nr < "$T/ask" ) >"$T/o" 2>"$T/e" || rc=$?
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой mktemp ($stub) принят (rc=$rc)"
  unset -f mktemp
done
refused() { rc=0; ( nr < "$T/ask" ) >"$T/o" 2>"$T/e" || rc=$?; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "$1: принято"; }
HEADS="0024"; refused "миграции не на head"; unset HEADS
mv "$ETC/token.env" "$ETC/token.off"; refused "нет ключа шифрования"; mv "$ETC/token.off" "$ETC/token.env"
mv "$VENVS/vid" "$VENVS/vid.off"; refused "нет окружения"; mv "$VENVS/vid.off" "$VENVS/vid"
rm "$ROOT/current"; refused "нет текущего релиза"
[[ ! -s "$T/calls" ]] || fail "python вызван при отказе подготовки: $(cat "$T/calls")"
# 7. временные каталоги не остаются
[[ -z "$(ls -A "$T/tmp")" ]] || fail "остался временный каталог: $(ls "$T/tmp")"
# 8. ветка в echo-ctl: без аргументов, вызов в контексте || rc=$?, очистка по ловушке, команда в списке, ключ не в аргументах
grep -qE '^  niche-reach\)' "$here/echo-ctl" && grep -q 'niche-reach без аргументов' "$here/echo-ctl" || fail "в echo-ctl нет ветки niche-reach"
branch=$(sed -n '/^  niche-reach)/,/exit "\$rc" ;;/p' "$here/echo-ctl")
grep -q 'niche_reach || rc=\$?' <<< "$branch" || fail "вызов niche_reach не в контексте || rc=\$?, как в echo-ctl (тест выше его моделирует)"
grep -q "trap 'rm -rf -- \"\${reach_work:-}\"' EXIT" <<< "$branch" || fail "нет очистки временного каталога по EXIT"
grep -q "trap 'exit 1' HUP INT TERM" <<< "$branch" || fail "нет выхода по сигналу"
grep -q '| content-input | niche-reach |' "$here/echo-ctl" || fail "команды нет в списке сообщения об ошибке"
echo "OK: niche-reach"
