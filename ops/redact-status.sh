#!/usr/bin/env bash
# Фильтр журнала (stdin -> stdout) для workflow, которые печатают ответ сервера. Репозиторий публичный (Issue 180):
# убирает то, что идентифицирует людей и сервер, даже если на сервере стоит старая версия echo-ctl.
#  - раздел «несекретные настройки»: строки NAME=значение -> «NAME: задан» (для ECHO_SIGNUP остается режим allowlist/closed);
#  - rcpt=<отпечаток получателя копий> и db_sha256=...: удаляются;
#  - «User X may run the following commands on <хост>:» -> без имени хоста.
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
  {
    gsub(/[[:space:]]+rcpt[[:space:]]*=[[:space:]]*("[^"]*"|\x27[^\x27]*\x27|[^[:space:]]*)/, "")
    gsub(/[[:space:]]+db_sha256[[:space:]]*=[[:space:]]*("[^"]*"|\x27[^\x27]*\x27|[^[:space:]]*)/, "")
    if ($0 ~ /may run the following commands on /) sub(/ on [^ :]+:?$/, ":")
    print
  }'
