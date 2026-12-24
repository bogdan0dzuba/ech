#!/usr/bin/env bash
# Проверка ops/redact-status.sh: в выводе не остается логинов, отпечатка rcpt и имени хоста (Issue 180). Значения вымышленные.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
paid=$'== несекретные настройки\nECHO_PAID_ACCESS: enforce (для новых процессов)\nECHO_PAID_ACCESS=observe\nECHO_PAID_ACCESS: ошибка настройки\nECHO_PAID_ACCESS: privatemode\nECHO_PAID_ACCESS=privatemode'
cleaned=$("$here/redact-status.sh" <<< "$paid")
for good in 'observe (для новых процессов)' 'enforce (для новых процессов)' 'ошибка настройки'; do
  grep -qxF "ECHO_PAID_ACCESS: $good" <<< "$cleaned" || fail "режим не виден в журнале"
done
[[ "$cleaned" != *privatemode* ]] || fail "в журнал попал неизвестный режим"
in=$'== несекретные настройки (значения)\nECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=testlogin1,testlogin2\nOTHER_X=secretish\n== копии\nrestore-verified: 2026-01-01T00:00:00Z selftest=ok tables=3 rows=5 rcpt=0123456789abcdef\nkey-confirmed: 2026-01-01T00:00:00Z key=confirmed rcpt=0123456789abcdef\nlast-ok: 2026-01-01 db_sha256=abc123\nUser echo-deploy may run the following commands on fake-host-1:\n    (root) NOPASSWD: /opt/echo/bin/deploy-switch\n'
out=$("$here/redact-status.sh" <<< "$in")
for bad in testlogin1 testlogin2 0123456789abcdef secretish fake-host-1 abc123; do
  grep -q "$bad" <<< "$out" && fail "в выводе осталось $bad"
done
grep -qx 'ECHO_SIGNUP: allowlist' <<< "$out" || fail "режим ECHO_SIGNUP потерян"
grep -qx 'ECHO_SIGNUP_ALLOWLIST: задан' <<< "$out" || fail "нет пометки «задан»"
grep -q '^restore-verified: 2026-01-01T00:00:00Z selftest=ok' <<< "$out" || fail "отметка restore-verified испорчена (server-verify ищет ее по началу строки)"
grep -q '^key-confirmed: [0-9]' <<< "$out" || fail "key-confirmed испорчен"
grep -q 'NOPASSWD: /opt/echo/bin/deploy-switch' <<< "$out" || fail "правило sudo потеряно"
grep -q 'may run the following commands on' <<< "$out" && fail "остался хвост «on хост»"
# Метка комплекта и сумма манифеста копии (Issue #410) проходят, db_sha256 рядом с ними нет (вымышленные значения)
okline="last-ok: 1765500000 db=db-20260101T023000Z.dump.age files=files-20260101T023000Z.tar.age"; sums="set=20260101T023000Z manifest_sha256=$(printf 'cd%.0s' {1..32})"
outs=$("$here/redact-status.sh" <<< $'== копии\n'"$okline $sums"$'\n'"$okline db_sha256=$(printf 'ef%.0s' {1..32}) $sums")
[[ $(grep -cE "^$okline +$sums\$" <<< "$outs") -eq 2 ]] || fail "метка комплекта или сумма манифеста потеряны"
! grep -q 'efef\|db_sha256' <<< "$outs" || fail "db_sha256 остался рядом с суммой манифеста"
# Обходы: пробелы вокруг «=», отступ, export, rcpt после табуляции и в кавычках (вымышленные значения)
in2=$'== несекретные настройки (значения)\n  ECHO_SIGNUP_ALLOWLIST = fakelogin3\n\texport ECHO_SIGNUP_ALLOWLIST="fakelogin4"\nECHO_SIGNUP = "allowlist"\n== копии\nkey-confirmed: 2026-01-01T00:00:00Z key=confirmed\trcpt=fedcba9876543210\nrestore-verified: 2026-01-01T00:00:00Z selftest=ok rcpt="fedcba9876543210" db_sha256 = zz99\n'
out2=$("$here/redact-status.sh" <<< "$in2")
for bad in fakelogin3 fakelogin4 fedcba9876543210 zz99; do
  grep -q "$bad" <<< "$out2" && fail "обход: в выводе осталось $bad"
done
grep -qx 'ECHO_SIGNUP: allowlist' <<< "$out2" || fail "обход: режим ECHO_SIGNUP с пробелами и кавычками потерян"
grep -q '^key-confirmed: 2026-01-01T00:00:00Z key=confirmed' <<< "$out2" || fail "обход: key-confirmed испорчен"
# Раздел закрыт по умолчанию: комментарий, продолжение строки через «\», строка без «=»; rcpt в начале строки и после знака;
# имя хоста в «Matching Defaults» и с пробелом в конце; известные строки новой echo-ctl проходят как есть (вымышленные значения)
in3=$'== несекретные настройки (значения)\n# ECHO_SIGNUP_ALLOWLIST=fakelogin5\n;ECHO_SIGNUP_ALLOWLIST=fakelogin6\nECHO_SIGNUP_ALLOWLIST=a,\\\nfakelogin7\nfakelogin8\nECHO_SIGNUP: fakemode9\n== несекретные настройки (режим)\nECHO_SIGNUP: closed\nECHO_SIGNUP_ALLOWLIST: задан, записей: 2\nпрочих строк: 0\n== копии\nrcpt=aaaa1111\nx(rcpt=bbbb2222) y,db_sha256=cccc3333\nMatching Defaults entries for echo-deploy on fake-host-2:\nUser echo-deploy may run the following commands on fake-host-3: \n'
out3=$("$here/redact-status.sh" <<< "$in3")
for bad in fakelogin5 fakelogin6 fakelogin7 fakelogin8 fakemode9 aaaa1111 bbbb2222 cccc3333 fake-host-2 fake-host-3; do
  grep -q "$bad" <<< "$out3" && fail "закрытый раздел: в выводе осталось $bad"
done
for good in 'ECHO_SIGNUP: closed' 'ECHO_SIGNUP_ALLOWLIST: задан, записей: 2' 'прочих строк: 0' 'ECHO_SIGNUP: задан'; do
  grep -qxF "$good" <<< "$out3" || fail "закрытый раздел: потеряна строка «$good»"
done
[[ $(grep -c '^(строка скрыта)$' <<< "$out3") -eq 4 ]] || fail "закрытый раздел: ожидалось 4 скрытые строки"
# Раздел «окружение»: строка env-файла без «=» (продолжение значения) у старой echo-ctl печаталась целиком; известные имена остаются
in4=$'== окружение (только имена)\nroot:echo 640 api-public.env: ECHO_SIGNUP ECHO_SIGNUP_ALLOWLIST fakelogin10 fakelogin11 \nroot:root 600 backup.env: BACKUP_S3_KEY_ID BACKUP_AGE_RECIPIENT \nнет token.env\nнет fakelogin13\nстранная строка fakelogin12\n== копии\nx RCPT=dddd4444 backup_rcpt=eeee5555 y rcpt="ffff6666 gggg7777\n  Matching Defaults entries for echo-deploy on fake-host-4 :\n'
out4=$("$here/redact-status.sh" <<< "$in4")
for bad in fakelogin10 fakelogin11 fakelogin12 fakelogin13 dddd4444 eeee5555 ffff6666 gggg7777 fake-host-4; do
  grep -q "$bad" <<< "$out4" && fail "окружение: в выводе осталось $bad"
done
grep -qxF 'root:echo 640 api-public.env: ECHO_SIGNUP ECHO_SIGNUP_ALLOWLIST (имя скрыто) (имя скрыто) ' <<< "$out4" || fail "окружение: имена api-public.env"
grep -qxF 'root:root 600 backup.env: BACKUP_S3_KEY_ID BACKUP_AGE_RECIPIENT ' <<< "$out4" || fail "окружение: имена backup.env"
grep -qxF 'нет token.env' <<< "$out4" || fail "окружение: строка «нет token.env» потеряна"
grep -qxF "нет publisher.env" <<< "$(printf "== окружение (только имена)\nнет publisher.env\n== копии\n" | ops/redact-status.sh)" || fail "окружение: строка «нет publisher.env» скрыта"
# ECHO_GOOGLE_SCOPES (не секрет): gsc и gsc,ga4 проходят как есть в обоих видах строки; любое другое значение -> «задан»
in5=$'== несекретные настройки (значения)\nECHO_GOOGLE_SCOPES=gsc,ga4\n== несекретные настройки (режим)\nECHO_GOOGLE_SCOPES: gsc\n'
out5=$("$here/redact-status.sh" <<< "$in5")
grep -qxF 'ECHO_GOOGLE_SCOPES: gsc,ga4' <<< "$out5" || fail "ECHO_GOOGLE_SCOPES=gsc,ga4 (сырая строка) потерян"
grep -qxF 'ECHO_GOOGLE_SCOPES: gsc' <<< "$out5" || fail "ECHO_GOOGLE_SCOPES: gsc (строка echo-ctl) потерян"
in6=$'== несекретные настройки (значения)\n ECHO_GOOGLE_SCOPES = "gsc"\nECHO_GOOGLE_SCOPES=gsc,fakescope12\n== несекретные настройки (режим)\nECHO_GOOGLE_SCOPES: gsc,fakescope13\nECHO_GOOGLE_SCOPES: не задан\nECHO_GOOGLE_SCOPES: gsc,ga4 fakescope14\n'
out6=$("$here/redact-status.sh" <<< "$in6")
grep -q 'fakescope' <<< "$out6" && fail "ECHO_GOOGLE_SCOPES: постороннее значение прошло"
grep -qxF 'ECHO_GOOGLE_SCOPES: gsc' <<< "$out6" || fail "ECHO_GOOGLE_SCOPES с пробелами и кавычками потерян"
grep -qxF 'ECHO_GOOGLE_SCOPES: не задан' <<< "$out6" || fail "ECHO_GOOGLE_SCOPES: «не задан» потерян"
[[ $(grep -cxF 'ECHO_GOOGLE_SCOPES: задан' <<< "$out6") -eq 3 ]] || fail "ECHO_GOOGLE_SCOPES: ожидалось 3 строки «задан»"
# ECHO_ADMIN_INVITE_MAIL (не секрет, Issue 469): on и off проходят как есть, любое другое значение -> «задан»
in7=$'== несекретные настройки (значения)\nECHO_ADMIN_INVITE_MAIL=on\n ECHO_ADMIN_INVITE_MAIL = "off"\nECHO_ADMIN_INVITE_MAIL=fakemail21\n== несекретные настройки (режим)\nECHO_ADMIN_INVITE_MAIL: on\nECHO_ADMIN_INVITE_MAIL: не задан\nECHO_ADMIN_INVITE_MAIL: fakemail22\n'
out7=$("$here/redact-status.sh" <<< "$in7")
grep -q 'fakemail' <<< "$out7" && fail "ECHO_ADMIN_INVITE_MAIL: постороннее значение прошло"
[[ $(grep -cxF 'ECHO_ADMIN_INVITE_MAIL: on' <<< "$out7") -eq 2 ]] || fail "ECHO_ADMIN_INVITE_MAIL: on потерян"
grep -qxF 'ECHO_ADMIN_INVITE_MAIL: off' <<< "$out7" || fail "ECHO_ADMIN_INVITE_MAIL с пробелами и кавычками потерян"
grep -qxF 'ECHO_ADMIN_INVITE_MAIL: не задан' <<< "$out7" || fail "ECHO_ADMIN_INVITE_MAIL: «не задан» потерян"
[[ $(grep -cxF 'ECHO_ADMIN_INVITE_MAIL: задан' <<< "$out7") -eq 2 ]] || fail "ECHO_ADMIN_INVITE_MAIL: ожидалось 2 строки «задан»"
# ECHO_METRIKA_WRITE (не секрет, Issue 1207): то же правило
in7b=$'== несекретные настройки (значения)\nECHO_METRIKA_WRITE=on\nECHO_METRIKA_WRITE=fakewrite21\n== несекретные настройки (режим)\nECHO_METRIKA_WRITE: off\nECHO_METRIKA_WRITE: не задан\nECHO_METRIKA_WRITE: fakewrite22\n'
out7b=$("$here/redact-status.sh" <<< "$in7b")
grep -q 'fakewrite' <<< "$out7b" && fail "ECHO_METRIKA_WRITE: постороннее значение прошло"
for v in on off 'не задан'; do grep -qxF "ECHO_METRIKA_WRITE: $v" <<< "$out7b" || fail "ECHO_METRIKA_WRITE: «$v» потерян"; done
[[ $(grep -cxF 'ECHO_METRIKA_WRITE: задан' <<< "$out7b") -eq 2 ]] || fail "ECHO_METRIKA_WRITE: ожидалось 2 строки «задан»"
# ECHO_GOOGLE_SITE_ADD (не секрет, Issue 357): то же правило
in7c=$'== несекретные настройки (значения)\nECHO_GOOGLE_SITE_ADD=on\nECHO_GOOGLE_SITE_ADD=fakeadd31\n== несекретные настройки (режим)\nECHO_GOOGLE_SITE_ADD: off\n'
out7c=$("$here/redact-status.sh" <<< "$in7c")
grep -q 'fakeadd' <<< "$out7c" && fail "ECHO_GOOGLE_SITE_ADD: постороннее значение прошло"
for v in on off задан; do grep -qxF "ECHO_GOOGLE_SITE_ADD: $v" <<< "$out7c" || fail "ECHO_GOOGLE_SITE_ADD: «$v» потерян"; done
# ECHO_COMPANY_PROFILE (решение 935): off, all и число клиентов проходят, id клиентов и посторонние значения нет
in8=$'== несекретные настройки (значения)\nECHO_COMPANY_PROFILE=all\n ECHO_COMPANY_PROFILE = "off"\nECHO_COMPANY_PROFILE=clients:fa000001-0000-4000-8000-00000000fa01,fa000002-0000-4000-8000-00000000fa02\nECHO_COMPANY_PROFILE=fakeprofile23\n== несекретные настройки (режим)\nECHO_COMPANY_PROFILE: off\nECHO_COMPANY_PROFILE: clients, клиентов: 2\nECHO_COMPANY_PROFILE: не задан\nECHO_COMPANY_PROFILE: clients:fa000003-0000-4000-8000-00000000fa03\nECHO_COMPANY_PROFILE: fakeprofile24\n'
out8=$("$here/redact-status.sh" <<< "$in8")
grep -q 'fakeprofile\|fa00000' <<< "$out8" && fail "ECHO_COMPANY_PROFILE: id клиента или постороннее значение прошло"
grep -qxF 'ECHO_COMPANY_PROFILE: all' <<< "$out8" || fail "ECHO_COMPANY_PROFILE: all потерян"
grep -qxF 'ECHO_COMPANY_PROFILE: off' <<< "$out8" || fail "ECHO_COMPANY_PROFILE: off потерян"
grep -qxF 'ECHO_COMPANY_PROFILE: clients, клиентов: 2' <<< "$out8" || fail "ECHO_COMPANY_PROFILE: число клиентов потеряно"
grep -qxF 'ECHO_COMPANY_PROFILE: не задан' <<< "$out8" || fail "ECHO_COMPANY_PROFILE: «не задан» потерян"
grep -qxF 'ECHO_COMPANY_PROFILE: clients' <<< "$out8" || fail "ECHO_COMPANY_PROFILE: clients без id из строки значения потерян"
[[ $(grep -cxF 'ECHO_COMPANY_PROFILE: задан' <<< "$out8") -eq 3 ]] || fail "ECHO_COMPANY_PROFILE: ожидалось 3 строки «задан»"
in9=$'== несекретные настройки (значения)\nECHO_SALES_WORKSPACE=on\nECHO_SALES_WORKSPACE=off\nECHO_SALES_WORKSPACE=private-key\n== несекретные настройки (режим)\nECHO_SALES_WORKSPACE: on (для новых процессов)\nECHO_SALES_WORKSPACE: ошибка настройки\nECHO_SALES_WORKSPACE: private-key\n'
out9=$("$here/redact-status.sh" <<< "$in9")
[[ "$out9" != *private-key* ]] || fail "ECHO_SALES_WORKSPACE раскрыл значение"
grep -qxF 'ECHO_SALES_WORKSPACE: on' <<< "$out9" || fail "ECHO_SALES_WORKSPACE: on потерян"
grep -qxF 'ECHO_SALES_WORKSPACE: off' <<< "$out9" || fail "ECHO_SALES_WORKSPACE: off потерян"
grep -qxF 'ECHO_SALES_WORKSPACE: on (для новых процессов)' <<< "$out9" || fail "режим не показан"
grep -qxF 'ECHO_SALES_WORKSPACE: ошибка настройки' <<< "$out9" || fail "ошибка настройки потеряна"
# ECHO_MAX_OWNED (решение 1213): предел своих проектов числом проходит, посторонние значения нет
in10=$'== несекретные настройки (значения)\nECHO_MAX_OWNED=500\nECHO_MAX_OWNED=fakeowned25\n== несекретные настройки (режим)\nECHO_MAX_OWNED: 500\nECHO_MAX_OWNED: не задан\nECHO_MAX_OWNED: fakeowned26\nECHO_MAX_OWNED: 12345678901\n'
out10=$("$here/redact-status.sh" <<< "$in10")
grep -q 'fakeowned\|12345678901' <<< "$out10" && fail "ECHO_MAX_OWNED: постороннее значение прошло"
[[ $(grep -cxF 'ECHO_MAX_OWNED: 500' <<< "$out10") -eq 2 ]] || fail "ECHO_MAX_OWNED: число потеряно"
grep -qxF 'ECHO_MAX_OWNED: не задан' <<< "$out10" || fail "ECHO_MAX_OWNED: «не задан» потерян"
[[ $(grep -cxF 'ECHO_MAX_OWNED: задан' <<< "$out10") -eq 3 ]] || fail "ECHO_MAX_OWNED: ожидалось 3 строки «задан»"
echo "redact-status: все проверки прошли"
