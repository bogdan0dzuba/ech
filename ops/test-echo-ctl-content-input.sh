#!/usr/bin/env bash
# PR 829: echo-ctl content-input (функция content_input, вход для тредов в ech-content): манифест из stdin проверяется строго ДО
# python, python получает его файлом и не читает stdin, только текущий релиз, вывод строго одна строка JSON нужного вида, ошибки python
# только в журнал сервера (канал SSH уходит в публичный журнал Actions), сбой mktemp в контексте `|| rc=$?`, временные файлы не
# остаются. Root не нужен: python, релиз и chgrp заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
die() { echo "die: $*" >&2; exit 1; }
LOG=$T/ctl.log
log() { echo "log: $*" >> "$T/log"; }
eval "$(sed -n '/^schema_state() {/,/^}/p; /^schema_gate() {/,/^}/p; /^content_input() {/,/^}/p' "$here/echo-ctl")"
[[ "$(type -t content_input)" == function ]] || fail "функция content_input не найдена в echo-ctl"

SHA=$(printf 'a%.0s' {1..40})
ROOT=$T/opt; VENVS=$T/venvs
mkdir -p "$ROOT/releases/$SHA/api" "$VENVS/vid/bin"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
release_api() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] || die "неверный идентификатор релиза"; echo "$1" >> "$T/rel"; printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
chgrp() { echo "chgrp $*" >> "$T/chgrp"; }   # группы echo в песочнице нет
GOOD='{"counts":{"clients":1,"items":1},"items":[{"files":{"brief-public.md":"# Бриф\n"},"slug":"shop-ru"}],"schema":1}'
MODE=ok
run_py_as_echo() {  # run_py_as_echo VID API args...
  shift 2
  echo "py: $*" >> "$T/calls"
  case "$*" in
    "-m alembic current") echo "${HEADS:-0076 (head)}"; return 0 ;;
    "-m echo_api.content_input run "*)
      local mf=${*: -1}
      [[ -f $mf && -r $mf ]] || { echo "манифеста нет" >&2; return 2; }
      cp "$mf" "$T/seen-manifest"
      echo "stdin: $(cat | wc -c)" >> "$T/stdin"
      case "$MODE" in
        ok) echo "$GOOD" ;;
        two) printf '%s\n%s\n' "$GOOD" "$GOOD" ;;
        text) echo 'Traceback (most recent call last)' ;;
        shape) echo '{"items":[],"schema":1}' ;;
        schema2) echo '{"counts":{},"items":[],"schema":2}' ;;
        empty) : ;;
        big) printf '{"counts":{"x":"%s"},"items":[],"schema":1}\n' "$(head -c 9000000 /dev/zero | tr '\0' a)" ;;
        two_code) echo "$GOOD"; return 2 ;;
        crash) echo "Traceback: postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; return 1 ;;
        leak) echo "postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; echo "$GOOD" ;;
      esac ;;
  esac
}
: > "$T/calls"; : > "$T/rel"; : > "$T/log"; : > "$T/stdin"
tmp_before=$(find /var/tmp -maxdepth 1 -name 'echo-cinput.*' 2>/dev/null | wc -l)
H64=$(printf 'b%.0s' {1..64})
TAB=$'\t'
# try КОМАНДА... < вход: как в echo-ctl, где действует set -e; код в rc, вывод в $T/o и $T/e
try() { set +e; ( set -e; "$@" ) >"$T/o" 2>"$T/e"; rc=$?; set -e; }
# как ветка echo-ctl: перед вызовом пустая переменная и очистка по EXIT (вызов в подоболочке, ловушка живет в ней)
ci() { ci_work=""; trap 'rm -rf -- "${ci_work:-}"' EXIT; content_input; }

# 1. обычный ответ: манифест доходит до python файлом без изменений, stdin python пуст, текущий релиз
printf 'shop-ru%sbrief-public.md%s%s\nshop-ru%splan.tsv%smanual\n' "$TAB" "$TAB" "$H64" "$TAB" "$TAB" > "$T/m1"
try ci < "$T/m1"
[[ $rc -eq 0 && "$(cat "$T/o")" == "$GOOD" ]] || fail "обычный ответ: rc=$rc вывод=$(cat "$T/o") ошибка=$(cat "$T/e")"
cmp -s "$T/m1" "$T/seen-manifest" || fail "манифест изменен по дороге"
[[ "$(cat "$T/stdin")" == "stdin: 0" ]] || fail "python читает stdin: $(cat "$T/stdin")"
[[ "$(sort -u "$T/rel")" == "$SHA" ]] || fail "использован не текущий релиз: $(cat "$T/rel")"
grep -qE 'py: -m echo_api.content_input run /var/tmp/echo-cinput\.[A-Za-z0-9]+/manifest$' "$T/calls" || fail "модуль не вызван с файлом манифеста: $(cat "$T/calls")"
grep -q 'chgrp echo ' "$T/chgrp" || fail "группа echo не выдана каталогу и манифесту"
# 1а. файл запросов Вебмастера (#679) допустим только с хэшем
printf 'shop-ru%squeries-yandex.tsv%s%s\n' "$TAB" "$TAB" "$H64" > "$T/mq"
try ci < "$T/mq"; [[ $rc -eq 0 ]] || fail "queries-yandex.tsv отвергнут: rc=$rc"
printf 'shop-ru%simprove-tasks.json%s%s\n' "$TAB" "$TAB" "$H64" > "$T/mq"
try ci < "$T/mq"; [[ $rc -eq 0 ]] || fail "improve-tasks.json отвергнут: rc=$rc"
printf 'shop-ru%stopic-phrases.txt%s%s\n' "$TAB" "$TAB" "$H64" > "$T/mq"
try ci < "$T/mq"; [[ $rc -eq 0 ]] || fail "topic-phrases.txt отвергнут: rc=$rc"
# 1б. выключатель выгрузки: нет строки off (решение 1853), последняя строка решает, включает только on
eval "$(sed -n '/^wm_queries_export() {/,/^}/p' "$here/echo-ctl")"
ETC=$T/etc; mkdir -p "$ETC"
[[ "$(wm_queries_export)" == off ]] || fail "без файла настроек выгрузка должна быть выключена"
for pair in 'X=1:off' 'ECHO_WM_QUERIES_EXPORT=on:on' 'ECHO_WM_QUERIES_EXPORT=off:off' 'ECHO_WM_QUERIES_EXPORT=OFF:off' 'ECHO_WM_QUERIES=1:off'; do
  printf '%s\n' "${pair%:*}" > "$ETC/api-public.env"
  [[ "$(wm_queries_export)" == "${pair##*:}" ]] || fail "выключатель выгрузки: $pair"
done
sed -n '/^run_py_as_echo() {/,/^}/p' "$here/echo-ctl" | grep -q 'export ECHO_WM_QUERIES_EXPORT' || fail "выключатель не доходит до python"
# 2. пустой манифест (ech-content пуст) допустим
try ci < /dev/null
[[ $rc -eq 0 && "$(cat "$T/o")" == "$GOOD" && ! -s "$T/seen-manifest.x" ]] || fail "пустой манифест отвергнут: rc=$rc"
[[ ! -s "$T/seen-manifest" ]] || fail "пустой манифест искажен"
# 3. плохой манифест отвергается до python: ни вызова, ни вывода
: > "$T/calls"
bad() {  # bad ОПИСАНИЕ СОДЕРЖИМОЕ: файл подается как есть
  printf '%b' "$2" > "$T/mbad"; : > "$T/calls"
  try ci < "$T/mbad"
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "$1: принят (rc=$rc)"
  ! grep -q 'content_input run' "$T/calls" || fail "$1: python вызван"
}
bad "два поля" "shop-ru\tbrief-public.md\n"
bad "четыре поля" "shop-ru\tbrief-public.md\t$H64\textra\n"
bad "заглавные в slug" "Shop\tbrief-public.md\t$H64\n"
bad "slug с точками" "../x\tbrief-public.md\t$H64\n"
bad "slug с дефисом в начале" "-x\tbrief-public.md\t$H64\n"
bad "чужое имя файла" "shop\tprices.md\t$H64\n"
bad "manual у брифа" "shop\tbrief-public.md\tmanual\n"
bad "manual у заданий" "shop\timprove-tasks.json\tmanual\n"
bad "manual у запросов" "shop\tqueries-yandex.tsv\tmanual\n"
bad "manual у фраз" "shop\ttopic-phrases.txt\tmanual\n"
bad "заглавный hex" "shop\tbrief-public.md\t$(printf 'A%.0s' {1..64})\n"
bad "короткий hex" "shop\tbrief-public.md\tabc\n"
bad "нет перевода строки в конце" "shop\tbrief-public.md\t$H64"
bad "CRLF" "shop\tbrief-public.md\t$H64\r\n"
bad "пустая строка" "shop\tbrief-public.md\t$H64\n\n"
bad "пробелы вместо табуляции" "shop brief-public.md $H64\n"
bad "хорошая строка и плохая" "shop\tbrief-public.md\t$H64\nplohoy\n"
# 4. пределы: 5001 строка и больше 512 КиБ
: > "$T/calls"
for i in $(seq 1 5001); do printf 's%d\tbrief-public.md\t%s\n' "$i" "$H64"; done > "$T/m5001"
try ci < "$T/m5001"; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "5001 строка принята (rc=$rc)"
head -c 600000 /dev/zero | tr '\0' 'x' > "$T/mbig"
try ci < "$T/mbig"; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "манифест больше 512 КиБ принят (rc=$rc)"
! grep -q 'content_input run' "$T/calls" || fail "python вызван при превышении предела"
for i in $(seq 1 5000); do printf 's%d\tbrief-public.md\t%s\n' "$i" "$H64"; done > "$T/m5000"
try ci < "$T/m5000"; [[ $rc -eq 0 ]] || fail "5000 строк отвергнуты (rc=$rc)"
# 5. любой код python кроме 0 это отказ, текст ошибки и адрес базы в канал SSH не идут, в журнал сервера без пароля
: > "$LOG"
MODE=crash; try ci < "$T/m1"
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой python принят за успех (rc=$rc)"
[[ "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *Traceback* && "$(cat "$T/e")" != *postgresql* ]] || fail "текст ошибки python в канале SSH: $(cat "$T/e")"
[[ "$(cat "$LOG")" != *TOPSECRET* && "$(cat "$LOG")" == *'postgresql+psycopg://***'* ]] || fail "журнал сервера: адрес базы с паролем или нет записи: $(cat "$LOG")"
MODE=two_code; try ci < "$T/m1"; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "код 2 принят (rc=$rc)"
MODE=leak; : > "$LOG"; try ci < "$T/m1"
[[ $rc -eq 0 && "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *postgresql* && "$(cat "$LOG")" != *TOPSECRET* ]] || fail "пароль базы в сообщении успешной выдачи"
# 6. вывод не того вида: не одна строка, не JSON со счетчиками и схемой 1, пустой, больше 8 МБ
for m in two text shape schema2 empty big; do
  MODE=$m; try ci < "$T/m1"
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "режим $m: вывод принят (rc=$rc)"
done
# 7. сбой mktemp: отказ даже в контексте `|| rc=$?`, python не вызывается
MODE=ok; : > "$T/calls"
mktemp() { return 1; }
rc=0; ( ci < "$T/m1" ) >"$T/o" 2>"$T/e" || rc=$?
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой mktemp принят (rc=$rc)"
! grep -q 'content_input run' "$T/calls" || fail "python вызван без рабочего каталога"
mktemp() { echo ""; }
rc=0; ( ci < "$T/m1" ) >"$T/o" 2>"$T/e" || rc=$?
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "пустой каталог mktemp принят (rc=$rc)"
unset -f mktemp
# 8. миграции не на head, нет окружения, нет релиза
HEADS="0024"; try ci < "$T/m1"; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "миграции не на head: принято"; unset HEADS
mv "$VENVS/vid" "$VENVS/vid.off"; try ci < "$T/m1"; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет окружения: принято"; mv "$VENVS/vid.off" "$VENVS/vid"
rm "$ROOT/current"; try ci < "$T/m1"; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет текущего релиза: принято"
# 9. временные каталоги не остаются
[[ "$(find /var/tmp -maxdepth 1 -name 'echo-cinput.*' 2>/dev/null | wc -l)" == "$tmp_before" ]] || fail "остался временный каталог в /var/tmp"
# 10. ветка в echo-ctl: без аргументов, вызов в контексте || rc=$?, очистка по ловушке, команда в списке
grep -qE '^  content-input\)' "$here/echo-ctl" && grep -q 'content-input без аргументов' "$here/echo-ctl" || fail "в echo-ctl нет ветки content-input"
sed -n '/^  content-input)/,/exit "\$rc" ;;/p' "$here/echo-ctl" | grep -q 'content_input || rc=\$?' || fail "вызов content_input не в контексте || rc=\$?, как в echo-ctl (тест выше его моделирует)"
sed -n '/^  content-input)/,/exit "\$rc" ;;/p' "$here/echo-ctl" | grep -q "trap 'rm -rf -- \"\${ci_work:-}\"' EXIT" || fail "нет очистки временного каталога по EXIT"
grep -q '| blog-export | content-input |' "$here/echo-ctl" || fail "команды нет в списке сообщения об ошибке"
# 11. python получает файл манифеста и никогда не получает его аргументом или в окружении (журнал процессов)
! sed -n '/^content_input() {/,/^}/p' "$here/echo-ctl" | grep -E 'run_py_as_echo .*\$\(' | grep -q manifest || fail "манифест передан подстановкой, а не файлом"
echo "OK: content-input"
