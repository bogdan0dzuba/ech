#!/usr/bin/env bash
# Фильтр журнала (stdin -> stdout) для workflow, которые печатают ответ сервера. Репозиторий публичный (Issue 180):
# убирает то, что идентифицирует людей и сервер, даже если на сервере стоит старая версия echo-ctl.
#  - раздел «несекретные настройки»: строки NAME=значение -> «NAME: задан» (для ECHO_SIGNUP остается режим allowlist/closed, для ECHO_GOOGLE_SCOPES значение gsc или gsc,ga4, для ECHO_ADMIN_INVITE_MAIL и ECHO_METRIKA_WRITE on или off, для ECHO_COMPANY_PROFILE off, all или «clients» без id клиентов, для ECHO_MAX_OWNED число: они не секретные);
#    число номеров ECHO_GH_PROTECTED_REPO_IDS и ECHO_GH_GUARDED_* (без самих номеров) проходит;
#    остальные непустые строки раздела (комментарии, продолжения через «\», нестандартный вид) -> «(строка скрыта)»:
#    раздел закрыт по умолчанию, проходят только известные строки новой версии echo-ctl (счетчики и режим);
#  - раздел «окружение (только имена)»: строка «владелец:группа режим файл.env: ИМЯ ИМЯ» проходит, но из имен остаются
#    только имена переменных проекта (префиксы ниже), прочее -> «(имя скрыто)»: строка env-файла без «=» (продолжение
#    многострочного значения) у старой echo-ctl печаталась целиком; прочие строки раздела -> «(строка скрыта)»;
#  - rcpt=<отпечаток получателя копий> и db_sha256=... (любой регистр): удаляются в начале строки, после пробела или знака;
#  - «... may run the following commands on <хост>:» и «Matching Defaults entries for X on <хост>:» -> без имени хоста.
# Это страховка, а не доказательство отсутствия утечек: новые виды данных нужно добавлять сюда и в echo-ctl.
set -euo pipefail
awk '
  /^== / { sec = ($0 ~ /^== несекретные настройки/) ? 1 : 0; env = ($0 ~ /^== окружение/) ? 1 : 0 }
  env && !/^== / && /[^[:space:]]/ {
    if ($0 ~ /^нет (api|api-public|token|database|publisher|backup)\.env$/) { print; next }
    if ($0 !~ /^[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+ [0-7]+ [A-Za-z0-9._-]+: /) { print "(строка скрыта)"; next }
    i = index($0, ": "); out = substr($0, 1, i + 1); k = split(substr($0, i + 2), w, /[[:space:]]+/)
    for (j = 1; j <= k; j++) {
      if (w[j] == "") continue
      if (w[j] ~ /^(ECHO|BACKUP|POSTBOX|YANDEX|TELEGRAM|TOKEN|DATABASE|OAUTH|PSI|TILDA|WORDSTAT|ROUTERAI|S3)_[A-Z0-9_]+$/) out = out w[j] " "
      else out = out "(имя скрыто) "
    }
    print out
    next
  }
  sec && /^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:space:]]*=/ {
    line = $0
    sub(/^[[:space:]]*(export[[:space:]]+)?/, "", line)
    i = index(line, "="); n = substr(line, 1, i - 1); v = substr(line, i + 1)
    gsub(/[[:space:]]+/, "", n)
    gsub(/^[[:space:]"\x27]+|[[:space:]"\x27]+$/, "", v)
    if (n == "ECHO_SIGNUP" && (v == "allowlist" || v == "closed")) print n ": " v
    else if (n == "ECHO_PAID_ACCESS" && (v == "observe" || v == "enforce")) print n ": " v " (для новых процессов)"
    else if (n == "ECHO_GOOGLE_SCOPES" && (v == "gsc" || v == "gsc,ga4")) print n ": " v
    else if (n == "ECHO_SALES_WORKSPACE" && (v == "on" || v == "off")) print n ": " v
    else if ((n == "ECHO_ADMIN_INVITE_MAIL" || n == "ECHO_METRIKA_WRITE") && (v == "on" || v == "off")) print n ": " v
    else if (n == "ECHO_COMPANY_PROFILE" && (v == "off" || v == "all")) print n ": " v
    else if (n == "ECHO_MAX_OWNED" && v ~ /^[1-9][0-9]*$/ && length(v) <= 5) print n ": " v
    else if (n == "ECHO_COMPANY_PROFILE" && v ~ /^clients:/) print n ": clients"  # id клиентов в журнал не идут
    else print n ": задан"
    next
  }
  sec && !/^== / && /[^[:space:]]/ {
    if ($0 ~ /^ECHO_SIGNUP: (allowlist|closed|не задан)$/ || $0 ~ /^ECHO_SIGNUP_ALLOWLIST: (не задан|задан, записей: [0-9]+)$/ \
        || $0 ~ /^ECHO_PAID_ACCESS: ((observe|enforce) \(для новых процессов\)|ошибка настройки)$/ \
        || $0 ~ /^ECHO_SALES_WORKSPACE: ((on|off) \(для новых процессов\)|ошибка настройки)$/ \
        || $0 ~ /^ECHO_GOOGLE_SCOPES: (gsc|gsc,ga4|не задан)$/ || $0 ~ /^(ECHO_ADMIN_INVITE_MAIL|ECHO_METRIKA_WRITE): (on|off|не задан)$/ \
        || $0 ~ /^ECHO_COMPANY_PROFILE: (off|all|не задан|clients, клиентов: [0-9]+)$/ \
        || $0 ~ /^ECHO_MAX_OWNED: ([1-9][0-9]?[0-9]?[0-9]?[0-9]?|не задан|задан)$/ \
        || $0 ~ /^ECHO_GH_PROTECTED_REPO_IDS: (не задан|задан|задан, номеров: [0-9]+)$/ \
        || $0 ~ /^ECHO_GH_(GUARDED_ACCOUNTS|GUARDED_REPO_IDS|PROTECTED_REPO_IDS) в api\.env: (не задан|задан, номеров: [0-9]+(, неверных частей: [0-9]+)?( \(не действует: задан в api-public\.env\))?)$/ \
        || $0 ~ /^прочих строк: [0-9]+$/ || $0 ~ /^нет$/) print
    else if ($0 ~ /^ECHO_SALES_WORKSPACE: /) print "ECHO_SALES_WORKSPACE: задан"
    else if ($0 ~ /^ECHO_SIGNUP: /) print "ECHO_SIGNUP: задан"
    else if ($0 ~ /^ECHO_GOOGLE_SCOPES: /) print "ECHO_GOOGLE_SCOPES: задан"
    else if ($0 ~ /^ECHO_ADMIN_INVITE_MAIL: /) print "ECHO_ADMIN_INVITE_MAIL: задан"
    else if ($0 ~ /^ECHO_METRIKA_WRITE: /) print "ECHO_METRIKA_WRITE: задан"
    else if ($0 ~ /^ECHO_COMPANY_PROFILE: /) print "ECHO_COMPANY_PROFILE: задан"
    else if ($0 ~ /^ECHO_MAX_OWNED: /) print "ECHO_MAX_OWNED: задан"
    else print "(строка скрыта)"
    next
  }
  {
    while (match($0, /(^|[^A-Za-z0-9])([Rr][Cc][Pp][Tt]|[Dd][Bb]_[Ss][Hh][Aa]256)[[:space:]]*=[[:space:]]*("[^"]*("|$)|\x27[^\x27]*(\x27|$)|[^[:space:]]*)/)) {
      s = substr($0, RSTART, RLENGTH); keep = (s ~ /^[^A-Za-z0-9[:space:]]/) ? substr(s, 1, 1) : ""
      $0 = substr($0, 1, RSTART - 1) keep substr($0, RSTART + RLENGTH)
    }
    if ($0 ~ /may run the following commands on |^[[:space:]]*Matching Defaults entries for .* on /) sub(/ on [^ :]+[[:space:]]*:?[[:space:]]*$/, ":")
    print
  }'
