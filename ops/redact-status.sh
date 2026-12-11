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
  sec && /^[A-Z][A-Z0-9_]*=/ {
    i = index($0, "="); n = substr($0, 1, i - 1); v = substr($0, i + 1)
    if (n == "ECHO_SIGNUP" && (v == "allowlist" || v == "closed")) print n ": " v
    else print n ": задан"
    next
  }
  {
    gsub(/ rcpt=[0-9A-Za-z]+/, "")
    gsub(/ db_sha256=[0-9A-Za-z]+/, "")
    if ($0 ~ /may run the following commands on /) sub(/ on [^ :]+:?$/, ":")
    print
  }'
