#!/usr/bin/env bash
# Фильтр журнала (stdin -> stdout) для workflow, которые печатают ответ сервера. Репозиторий публичный (Issue 180):
# убирает то, что идентифицирует людей и сервер, даже если на сервере стоит старая версия echo-ctl.
#  - раздел «несекретные настройки»: строки NAME=значение -> «NAME: задан» (для ECHO_SIGNUP остается режим allowlist/closed,
#    для выключателей из перечня PUBLIC_SWITCHES ниже значение, если оно допустимо по правилу перечня: они не секретные);
#    остальные непустые строки раздела (комментарии, продолжения через «\», нестандартный вид) -> «(строка скрыта)»:
#    раздел закрыт по умолчанию, проходят только известные строки новой версии echo-ctl (счетчики и режим);
#  - раздел «окружение (только имена)»: строка «владелец:группа режим файл.env: ИМЯ ИМЯ» проходит, но из имен остаются
#    только имена переменных проекта (префиксы ниже), прочее -> «(имя скрыто)»: строка env-файла без «=» (продолжение
#    многострочного значения) у старой echo-ctl печаталась целиком; прочие строки раздела -> «(строка скрыта)»;
#  - rcpt=<отпечаток получателя копий> и db_sha256=... (любой регистр): удаляются в начале строки, после пробела или знака;
#  - «... may run the following commands on <хост>:» и «Matching Defaults entries for X on <хост>:» -> без имени хоста.
# Это страховка, а не доказательство отсутствия утечек: новые виды данных нужно добавлять сюда и в echo-ctl.
set -euo pipefail
# Тот же перечень, что в ops/echo-ctl, буква в букву (сверяет ops/test-echo-ctl-set-public.sh): имя и правило значения.
# shellcheck disable=SC2016
# BEGIN PUBLIC_SWITCHES
PUBLIC_SWITCHES='ECHO_ADMIN_INVITE_MAIL on|off
ECHO_AI_PROBE_MODE off
ECHO_BLOG_CNAME on|off
ECHO_BLOG_IP (25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])
ECHO_CONSENT_VERSION 20[0-9][0-9]-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])
ECHO_DNS_RESOLVERS (25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])(,(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9]))?(,(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9]))?(,(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])[.](25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9]))?
ECHO_EMAIL_LOGIN on|off
ECHO_GOOGLE_SCOPES gsc|gsc,ga4
ECHO_INDEXNOW 1|0
ECHO_SITE_AUTO_PLAN on|off
ECHO_WM_QUERIES 1|0
ECHO_YANDEX_ARTICLE_SEARCH on|off'
# END PUBLIC_SWITCHES
awk -v switches="$PUBLIC_SWITCHES" '
  BEGIN { k = split(switches, L, "\n"); for (i = 1; i <= k; i++) { split(L[i], p, " "); rule[p[1]] = "^(" p[2] ")$" } }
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
    else if ((n in rule) && v ~ rule[n]) print n ": " v
    else print n ": задан"
    next
  }
  sec && !/^== / && /[^[:space:]]/ {
    if ($0 ~ /^ECHO_SIGNUP: (allowlist|closed|не задан)$/ || $0 ~ /^ECHO_SIGNUP_ALLOWLIST: (не задан|задан, записей: [0-9]+)$/ \
        || $0 ~ /^прочих строк: [0-9]+$/ || $0 ~ /^нет$/) print
    else if ($0 ~ /^ECHO_SIGNUP: /) print "ECHO_SIGNUP: задан"
    else if (match($0, /^ECHO_[A-Z0-9_]+: /) && (substr($0, 1, RLENGTH - 2) in rule)) {
      n = substr($0, 1, RLENGTH - 2); v = substr($0, RLENGTH + 1)
      if (v == "не задан" || v ~ rule[n]) print n ": " v; else print n ": задан"
    }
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
