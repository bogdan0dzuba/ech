#!/usr/bin/env bash
# Фильтр журнала (stdin -> stdout) для workflow, которые печатают ответ сервера. Репозиторий публичный (Issue 180):
# убирает то, что идентифицирует людей и сервер, даже если на сервере стоит старая версия echo-ctl.
#  - раздел «несекретные настройки»: строки NAME=значение -> «NAME: задан» (для ECHO_SIGNUP остается режим allowlist/closed);
#    остальные непустые строки раздела (комментарии, продолжения через «\», нестандартный вид) -> «(строка скрыта)»:
#    раздел закрыт по умолчанию, проходят только известные строки новой версии echo-ctl (счетчики и режим);
#  - rcpt=<отпечаток получателя копий> и db_sha256=...: удаляются (в начале строки, после пробела или знака препинания);
#  - «... may run the following commands on <хост>:» и «Matching Defaults entries for X on <хост>:» -> без имени хоста.
# Это страховка, а не доказательство отсутствия утечек: новые виды данных нужно добавлять сюда и в echo-ctl.
set -euo pipefail
awk '
  /^== / { sec = ($0 ~ /^== несекретные настройки/) ? 1 : 0 }
  sec && /^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:space:]]*=/ {
    line = $0
    sub(/^[[:space:]]*(export[[:space:]]+)?/, "", line)
    i = index(line, "="); n = substr(line, 1, i - 1); v = substr(line, i + 1)
    gsub(/[[:space:]]+/, "", n)
    gsub(/^[[:space:]"\x27]+|[[:space:]"\x27]+$/, "", v)
    if (n == "ECHO_SIGNUP" && (v == "allowlist" || v == "closed")) print n ": " v
    else print n ": задан"
    next
  }
  sec && !/^== / && /[^[:space:]]/ {
    if ($0 ~ /^ECHO_SIGNUP: (allowlist|closed|не задан)$/ || $0 ~ /^ECHO_SIGNUP_ALLOWLIST: (не задан|задан, записей: [0-9]+)$/ \
        || $0 ~ /^прочих строк: [0-9]+$/ || $0 ~ /^нет$/) print
    else if ($0 ~ /^ECHO_SIGNUP: /) print "ECHO_SIGNUP: задан"
    else print "(строка скрыта)"
    next
  }
  {
    while (match($0, /(^|[^A-Za-z0-9_])(rcpt|db_sha256)[[:space:]]*=[[:space:]]*("[^"]*"|\x27[^\x27]*\x27|[^[:space:]]*)/)) {
      s = substr($0, RSTART, RLENGTH); keep = (s ~ /^[^A-Za-z0-9_[:space:]]/) ? substr(s, 1, 1) : ""
      $0 = substr($0, 1, RSTART - 1) keep substr($0, RSTART + RLENGTH)
    }
    if ($0 ~ /may run the following commands on |^Matching Defaults entries for .* on /) sub(/ on [^ :]+:?[[:space:]]*$/, ":")
    print
  }'
