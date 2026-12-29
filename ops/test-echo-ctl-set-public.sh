#!/usr/bin/env bash
# Issue 354: echo-ctl set-public принимает ECHO_GOOGLE_SCOPES только со значениями gsc и gsc,ga4; прежние имена и запреты не меняются;
# запись заменяет только свою строку; status показывает значение (не секрет). Ветки set-public и «несекретные настройки» status
# выполняются как есть; подменены только install и log (root и боевой каталог не нужны).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
BLOCK=$(sed -n '/^  set-public)$/,/^    if \[\[ "\$name" == ECHO_SIGNUP_ALLOWLIST \]\]/p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$BLOCK" ]] || fail "ветка set-public не найдена в echo-ctl"
grep -q 'install -T -m 0640 -o root -g echo "\$tmp" "\$stage/api-public.env"' <<< "$BLOCK" || fail "ветка set-public изменилась: проверьте подмену install"
eval "$(sed -n '/^paid_access_mode() {/,/^}/p' "$here/echo-ctl")"
eval "$(sed -n '/^sales_workspace_mode() {/,/^}/p' "$here/echo-ctl")"
eval "$(sed -n '/^public_mode_from_files() {/,/^}/p' "$here/echo-ctl")"
STATUS=$(sed -n '/^    echo "== несекретные настройки/,/^    echo "== копии"/p' "$here/echo-ctl" | sed '$d')
grep -q 'done <<< "\$PUBLIC_SWITCHES"' <<< "$STATUS" || fail "status не обходит перечень PUBLIC_SWITCHES (или раздел изменился)"
grep -q 'ECHO_COMPANY_PROFILE' <<< "$STATUS" || fail "в status нет ECHO_COMPANY_PROFILE"
SW=$(sed -n '/^# BEGIN PUBLIC_SWITCHES$/,/^switch_value_ok() /p' "$here/echo-ctl")
grep -q '^switch_value_ok() ' <<< "$SW" || fail "перечень PUBLIC_SWITCHES или switch_value_ok не найдены в echo-ctl"
eval "$SW"
# shellcheck disable=SC2034  # ETC читают выполняемые через eval ветки
ETC=$T/etc; mkdir "$ETC"
log() { echo "log: $*" >> "$T/log"; }
die() { echo "die: $*" >&2; exit 1; }
install() { command install -T -m 0640 "${@: -2:1}" "${@: -1}"; }   # без -o root -g echo
setpub() { ( set -- set-public "$1"; eval "$BLOCK" ) 2>&1 <<< "$2"; }
status() { ( eval "$STATUS" ) 2>&1; }
F=$ETC/api-public.env

# 1. допустимые значения: запись файла, строка в журнале со значением
: > "$T/log"; rm -f "$F"
setpub ECHO_GOOGLE_SCOPES gsc >/dev/null || fail "gsc отвергнуто"
[[ "$(cat "$F")" == "ECHO_GOOGLE_SCOPES=gsc" ]] || fail "файл после gsc: $(cat "$F")"
grep -qxF 'log: set-public: ECHO_GOOGLE_SCOPES=gsc' "$T/log" || fail "нет строки журнала для gsc: $(cat "$T/log")"
[[ "$(stat -c %a "$F")" == 640 ]] || fail "права файла: $(stat -c %a "$F")"
setpub ECHO_GOOGLE_SCOPES gsc,ga4 >/dev/null || fail "gsc,ga4 отвергнуто"
[[ "$(cat "$F")" == "ECHO_GOOGLE_SCOPES=gsc,ga4" ]] || fail "повторная запись не заменила строку: $(cat "$F")"

# 2. другие строки не меняются, прежнее значение заменяется, а не дублируется
printf 'ECHO_SUPERADMIN_YANDEX_LOGIN=fakeowner\nECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a,fake-b\nECHO_GOOGLE_SCOPES=gsc,ga4\nECHO_EMAIL_LOGIN=off\n' > "$F"
setpub ECHO_GOOGLE_SCOPES gsc >/dev/null || fail "замена значения отвергнута"
[[ "$(cat "$F")" == $'ECHO_SUPERADMIN_YANDEX_LOGIN=fakeowner\nECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a,fake-b\nECHO_EMAIL_LOGIN=off\nECHO_GOOGLE_SCOPES=gsc' ]] || fail "изменились другие строки или есть дубль: $(cat "$F")"
setpub ECHO_SIGNUP closed >/dev/null || fail "ECHO_SIGNUP closed отвергнуто"
grep -qxF 'ECHO_GOOGLE_SCOPES=gsc' "$F" && grep -qxF 'ECHO_SIGNUP=closed' "$F" && [[ $(grep -c '^ECHO_SIGNUP=' "$F") -eq 1 ]] || fail "запись ECHO_SIGNUP затронула ECHO_GOOGLE_SCOPES"

# 3. недопустимые значения: отказ, файл не меняется
before=$(cat "$F")
for bad in '' ga4 'ga4,gsc' 'gsc,' ',gsc' 'gsc,ga4,x' 'gsc, ga4' 'GSC' 'gsc;id' 'gsc ga4' 'all' '*' 'gsc,ga4,gsc' ' gsc' 'gsc ' 'ga4,gsc,ga4'; do
  if out=$(setpub ECHO_GOOGLE_SCOPES "$bad"); then fail "принято значение «$bad»: $out"; fi
  [[ "$(cat "$F")" == "$before" ]] || fail "файл изменен после отказа для «$bad»"
done
# значение из нескольких строк: читается только первая (как для прочих имен), поэтому вторая строка не попадает в файл
setpub ECHO_GOOGLE_SCOPES $'gsc\nECHO_SIGNUP=open' >/dev/null || fail "первая строка gsc отвергнута"
grep -q 'ECHO_SIGNUP=open' "$F" && fail "вторая строка ввода попала в файл"
# без файла и с пустым: отказ не создает файл
rm -f "$F"; if setpub ECHO_GOOGLE_SCOPES 'ga4' >/dev/null; then fail "ga4 без файла принят"; fi
[[ ! -e "$F" ]] || fail "отказ создал файл"

# 4. прежние правила: ECHO_SIGNUP, список допуска, запрет суперадмина, неизвестные имена
setpub ECHO_SIGNUP open >/dev/null && fail "ECHO_SIGNUP=open принят"
setpub ECHO_SIGNUP gsc >/dev/null && fail "ECHO_SIGNUP=gsc принят"
setpub ECHO_SIGNUP_ALLOWLIST gsc >/dev/null || fail "список допуска (логин gsc, допустимый формат) отвергнут"
setpub ECHO_SIGNUP_ALLOWLIST 'a b' >/dev/null && fail "список допуска с пробелом принят"
out=$(setpub ECHO_SUPERADMIN_YANDEX_LOGIN fakeowner) && fail "ECHO_SUPERADMIN_YANDEX_LOGIN принят"
grep -q 'только в консоли root' <<< "$out" || fail "нет объяснения отказа для суперадмина: $out"
for n in ECHO_GOOGLE_SCOPES_X ECHO_GOOGLE GOOGLE_CLIENT_SECRET TOKEN_ENC_KEY ECHO_EMAIL_LOGIN echo_google_scopes; do
  setpub "$n" gsc >/dev/null && fail "имя $n принято"
done
rm -f "$F"; setpub ECHO_SIGNUP_ALLOWLIST fake-login >/dev/null || fail "ECHO_SIGNUP_ALLOWLIST отвергнут"
: > "$T/log"; setpub ECHO_SIGNUP_ALLOWLIST fake-login >/dev/null
grep -q 'fake-login' "$T/log" && fail "логин из списка допуска попал в журнал"
# без аргумента имени
if ( set -- set-public; eval "$BLOCK" ) >/dev/null 2>&1 <<< gsc; then fail "set-public без имени принят"; fi

# 5. status: значение ECHO_GOOGLE_SCOPES показывается, чужое значение нет, строка не попадает в «прочих строк»
rm -f "$F"; out=$(status)
grep -qxF 'нет' <<< "$out" || fail "status без файла: $out"
printf 'ECHO_SIGNUP=allowlist\nECHO_GOOGLE_SCOPES=gsc,ga4\n' > "$F"; out=$(status)
grep -qxF 'ECHO_GOOGLE_SCOPES: gsc,ga4' <<< "$out" || fail "status: gsc,ga4 не показан: $out"
grep -qxF 'прочих строк: 0' <<< "$out" || fail "status: ECHO_GOOGLE_SCOPES посчитан как прочая строка: $out"
printf 'ECHO_GOOGLE_SCOPES=gsc\n' > "$F"; out=$(status)
grep -qxF 'ECHO_GOOGLE_SCOPES: gsc' <<< "$out" || fail "status: gsc не показан: $out"
printf 'ECHO_GOOGLE_SCOPES=fakevalue99\nECHO_COOKIE_SECURE=0\n' > "$F"; out=$(status)
grep -q fakevalue99 <<< "$out" && fail "status напечатал недопустимое значение"
grep -qxF 'ECHO_GOOGLE_SCOPES: задан' <<< "$out" || fail "status: недопустимое значение не помечено «задан»: $out"
grep -qxF 'прочих строк: 1' <<< "$out" || fail "status: счетчик прочих строк: $out"
printf 'ECHO_EMAIL_LOGIN=off\n' > "$F"; out=$(status)
grep -qxF 'ECHO_GOOGLE_SCOPES: не задан' <<< "$out" || fail "status без строки: $out"
# 6. ECHO_ADMIN_INVITE_MAIL (Issue 469): только on и off, остальные строки файла не меняются, status показывает значение
rm -f "$F"; : > "$T/log"
setpub ECHO_ADMIN_INVITE_MAIL on >/dev/null || fail "on отвергнуто"
[[ "$(cat "$F")" == "ECHO_ADMIN_INVITE_MAIL=on" ]] || fail "файл после on: $(cat "$F")"
grep -qxF 'log: set-public: ECHO_ADMIN_INVITE_MAIL=on' "$T/log" || fail "нет строки журнала для on: $(cat "$T/log")"
printf 'ECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a\nECHO_ADMIN_INVITE_MAIL=on\nECHO_GOOGLE_SCOPES=gsc\n' > "$F"
setpub ECHO_ADMIN_INVITE_MAIL off >/dev/null || fail "off отвергнуто"
[[ "$(cat "$F")" == $'ECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a\nECHO_GOOGLE_SCOPES=gsc\nECHO_ADMIN_INVITE_MAIL=off' ]] || fail "замена задела другие строки или дублирует: $(cat "$F")"
before=$(cat "$F")
for bad in '' ON On true 1 yes 'on ' ' on' 'on,off' 'enabled' 'off;on'; do
  if out=$(setpub ECHO_ADMIN_INVITE_MAIL "$bad"); then fail "принято значение «$bad»: $out"; fi
  [[ "$(cat "$F")" == "$before" ]] || fail "файл изменен после отказа для «$bad»"
done
setpub ECHO_SIGNUP closed >/dev/null || fail "ECHO_SIGNUP closed отвергнуто"
grep -qxF 'ECHO_ADMIN_INVITE_MAIL=off' "$F" || fail "запись ECHO_SIGNUP затронула ECHO_ADMIN_INVITE_MAIL"
printf 'ECHO_ADMIN_INVITE_MAIL=on\n' > "$F"; out=$(status)
grep -qxF 'ECHO_ADMIN_INVITE_MAIL: on' <<< "$out" || fail "status: on не показан: $out"
grep -qxF 'прочих строк: 0' <<< "$out" || fail "status: ECHO_ADMIN_INVITE_MAIL посчитан как прочая строка: $out"
printf 'ECHO_ADMIN_INVITE_MAIL=fakevalue98\n' > "$F"; out=$(status)
grep -q fakevalue98 <<< "$out" && fail "status напечатал недопустимое значение"
grep -qxF 'ECHO_ADMIN_INVITE_MAIL: задан' <<< "$out" || fail "status: недопустимое значение не помечено: $out"
printf 'ECHO_SIGNUP=allowlist\n' > "$F"; out=$(status)
grep -qxF 'ECHO_ADMIN_INVITE_MAIL: не задан' <<< "$out" || fail "status без строки: $out"
# 6а. ECHO_METRIKA_WRITE (Issue 1207): только on и off, остальные строки файла не меняются, status показывает значение
rm -f "$F"
for v in on off; do
  setpub ECHO_METRIKA_WRITE "$v" >/dev/null || fail "ECHO_METRIKA_WRITE: $v отвергнуто"
  [[ "$(cat "$F")" == "ECHO_METRIKA_WRITE=$v" ]] || fail "файл после $v: $(cat "$F")"
  grep -qxF "log: set-public: ECHO_METRIKA_WRITE=$v" "$T/log" || fail "нет строки журнала для $v"
  out=$(status)
  grep -qxF "ECHO_METRIKA_WRITE: $v" <<< "$out" || fail "status: $v не показан: $out"
  grep -qxF 'прочих строк: 0' <<< "$out" || fail "status: ECHO_METRIKA_WRITE посчитан как прочая строка: $out"
done
printf 'ECHO_SIGNUP=allowlist\nECHO_METRIKA_WRITE=on\nECHO_GOOGLE_SCOPES=gsc\n' > "$F"
setpub ECHO_METRIKA_WRITE off >/dev/null || fail "замена отвергнута"
[[ "$(cat "$F")" == $'ECHO_SIGNUP=allowlist\nECHO_GOOGLE_SCOPES=gsc\nECHO_METRIKA_WRITE=off' ]] || fail "замена задела другие строки: $(cat "$F")"
for bad in '' ON 1 true 'on ' ' on' 'on;off' 'on,off' yes; do
  if out=$(setpub ECHO_METRIKA_WRITE "$bad"); then fail "ECHO_METRIKA_WRITE: принято значение «$bad»: $out"; fi
done
grep -qxF 'ECHO_METRIKA_WRITE=off' "$F" || fail "отказ изменил файл: $(cat "$F")"
printf 'ECHO_METRIKA_WRITE=fakevalue96\n' > "$F"; out=$(status)
if grep -q fakevalue96 <<< "$out"; then fail "status печатает постороннее значение: $out"; fi
grep -qxF 'ECHO_METRIKA_WRITE: задан' <<< "$out" || fail "status: недопустимое значение не помечено: $out"
printf 'ECHO_SIGNUP=closed\n' > "$F"; out=$(status)
grep -qxF 'ECHO_METRIKA_WRITE: не задан' <<< "$out" || fail "status без строки: $out"
# 7. ECHO_COMPANY_PROFILE (решение 935): off, all или clients:<id клиента>,... (id строчными, без повторов, не больше 20); slug не
# принимается; в журнал и status id клиентов не попадают; остальные строки файла не меняются
CA=aaaaaaaa-1111-4111-8111-bbbbbbbbbbbb; CB=cccccccc-2222-4222-8222-dddddddddddd
rm -f "$F"; : > "$T/log"
for good in off all "clients:$CA" "clients:$CA,$CB"; do
  setpub ECHO_COMPANY_PROFILE "$good" >/dev/null || fail "ECHO_COMPANY_PROFILE: «$good» отвергнуто"
  [[ "$(cat "$F")" == "ECHO_COMPANY_PROFILE=$good" ]] || fail "файл после «$good»: $(cat "$F")"
done
grep -qxF 'log: set-public: ECHO_COMPANY_PROFILE=off' "$T/log" || fail "нет строки журнала для off: $(cat "$T/log")"
grep -qxF 'log: set-public: ECHO_COMPANY_PROFILE=all' "$T/log" || fail "нет строки журнала для all"
grep -qxF 'log: set-public: ECHO_COMPANY_PROFILE=clients, клиентов: 2' "$T/log" || fail "нет строки журнала для clients: $(cat "$T/log")"
grep -q "${CA:0:8}" "$T/log" && fail "id клиента попал в журнал"
printf 'ECHO_SIGNUP=allowlist\nECHO_COMPANY_PROFILE=all\nECHO_GOOGLE_SCOPES=gsc\n' > "$F"
setpub ECHO_COMPANY_PROFILE off >/dev/null || fail "замена отвергнута"
[[ "$(cat "$F")" == $'ECHO_SIGNUP=allowlist\nECHO_GOOGLE_SCOPES=gsc\nECHO_COMPANY_PROFILE=off' ]] || fail "замена задела другие строки или дублирует: $(cat "$F")"
before=$(cat "$F")
big=$(python3 -c "import uuid;print('clients:'+','.join(str(uuid.uuid4()) for _ in range(21)))")
for bad in '' ALL On on true 1 'all ' ' all' 'clients:' 'clients' "clients:$CA," "clients:,$CA" "clients:$CA,$CA" "clients:${CA^^}" \
    "clients:$CA, $CB" "clients:$CA;all" 'clients:ivanov-shop' 'clients:all' "clients:$CA,all" "clients:${CA:0:35}" "clients:${CA}0" "$big" 'off,all'; do
  if out=$(setpub ECHO_COMPANY_PROFILE "$bad"); then fail "ECHO_COMPANY_PROFILE: принято значение «$bad»: $out"; fi
  [[ "$(cat "$F")" == "$before" ]] || fail "файл изменен после отказа для «$bad»"
done
ok20=$(python3 -c "import uuid;print('clients:'+','.join(str(uuid.uuid4()) for _ in range(20)))")
setpub ECHO_COMPANY_PROFILE "$ok20" >/dev/null || fail "ровно 20 клиентов отвергнуто"
printf 'ECHO_COMPANY_PROFILE=clients:%s,%s\nECHO_SIGNUP=allowlist\n' "$CA" "$CB" > "$F"; out=$(status)
grep -qxF 'ECHO_COMPANY_PROFILE: clients, клиентов: 2' <<< "$out" || fail "status: clients не показан числом: $out"
grep -q "${CA:0:8}" <<< "$out" && fail "status напечатал id клиента"
grep -qxF 'прочих строк: 0' <<< "$out" || fail "status: ECHO_COMPANY_PROFILE посчитан как прочая строка: $out"
# значение, записанное вручную в обход set-public и неверное для API (он читает его как off): status не называет его режимом clients
for hand in "clients:${CA^^}" 'clients:' "clients:$CA,$CA" "clients:$CA,all" "clients:ivanov-shop"; do
  printf 'ECHO_COMPANY_PROFILE=%s\n' "$hand" > "$F"; out=$(status)
  grep -qxF 'ECHO_COMPANY_PROFILE: задан' <<< "$out" || fail "status: неверное значение «$hand» названо режимом: $out"
done
printf 'ECHO_COMPANY_PROFILE=all\n' > "$F"; out=$(status)
grep -qxF 'ECHO_COMPANY_PROFILE: all' <<< "$out" || fail "status: all не показан: $out"
printf 'ECHO_COMPANY_PROFILE=fakevalue97\n' > "$F"; out=$(status)
grep -q fakevalue97 <<< "$out" && fail "status напечатал недопустимое значение"
grep -qxF 'ECHO_COMPANY_PROFILE: задан' <<< "$out" || fail "status: недопустимое значение не помечено: $out"
printf 'ECHO_SIGNUP=allowlist\n' > "$F"; out=$(status)
grep -qxF 'ECHO_COMPANY_PROFILE: не задан' <<< "$out" || fail "status без строки: $out"
# ECHO_GH_PROTECTED_REPO_IDS (решение 895 (1)): номера через запятую, 1-10, без повторов и пустого; журнал и status без номеров
grep -q 'ECHO_GH_PROTECTED_REPO_IDS' <<< "$STATUS" || fail "в status нет ECHO_GH_PROTECTED_REPO_IDS"
: > "$T/log"; printf 'ECHO_SIGNUP=allowlist\n' > "$F"
setpub ECHO_GH_PROTECTED_REPO_IDS 1490000001 >/dev/null || fail "один номер отвергнут"
grep -qxF 'ECHO_GH_PROTECTED_REPO_IDS=1490000001' "$F" && grep -qxF 'ECHO_SIGNUP=allowlist' "$F" || fail "файл после номера: $(cat "$F")"
grep -qxF 'log: set-public: ECHO_GH_PROTECTED_REPO_IDS=задан, номеров: 1' "$T/log" || fail "журнал: $(cat "$T/log")"
grep -q 1490000001 "$T/log" && fail "номер попал в журнал"
setpub ECHO_GH_PROTECTED_REPO_IDS 1490000001,7 >/dev/null || fail "два номера отвергнуты"
[[ $(grep -c '^ECHO_GH_PROTECTED_REPO_IDS=' "$F") -eq 1 ]] && grep -qxF 'ECHO_GH_PROTECTED_REPO_IDS=1490000001,7' "$F" || fail "замена: $(cat "$F")"
setpub ECHO_GH_PROTECTED_REPO_IDS 1,2,3,4,5,6,7,8,9,10 >/dev/null || fail "ровно 10 номеров отвергнуто"
before=$(cat "$F")
for bad in '' ' 1' '1 ' '0' '01' '1,,2' '1,' ',1' '1;2' 'a' '1,1' '1234567890123' '1,2,3,4,5,6,7,8,9,10,11' '-1' '1 2'; do
  if out=$(setpub ECHO_GH_PROTECTED_REPO_IDS "$bad"); then fail "ECHO_GH_PROTECTED_REPO_IDS: принято «$bad»: $out"; fi
  [[ "$(cat "$F")" == "$before" ]] || fail "файл изменен после отказа для «$bad»"
done
printf 'ECHO_GH_PROTECTED_REPO_IDS=1490000001,7\n' > "$F"; out=$(status)
grep -qxF 'ECHO_GH_PROTECTED_REPO_IDS: задан, номеров: 2' <<< "$out" || fail "status: $out"
grep -q 1490000001 <<< "$out" && fail "status напечатал номер"
grep -qxF 'прочих строк: 0' <<< "$out" || fail "status: номера посчитаны как прочая строка: $out"
printf 'ECHO_GH_PROTECTED_REPO_IDS=x9\n' > "$F"; out=$(status)
grep -qxF 'ECHO_GH_PROTECTED_REPO_IDS: задан' <<< "$out" && ! grep -q x9 <<< "$out" || fail "status неверного значения: $out"
# имя без хвоста и регистра по-прежнему не из белого списка
for n in ECHO_COMPANY_PROFILE_X ECHO_COMPANY echo_company_profile; do setpub "$n" off >/dev/null && fail "имя $n принято"; done

# 8. ECHO_MAX_OWNED (решение 1213): целое 1-99999; другие строки не меняются, status показывает число (не секрет)
printf 'ECHO_SIGNUP=allowlist\nECHO_MAX_OWNED=10\nECHO_GOOGLE_SCOPES=gsc\n' > "$F"; : > "$T/log"
setpub ECHO_MAX_OWNED 500 >/dev/null || fail "ECHO_MAX_OWNED: 500 отвергнуто"
[[ "$(cat "$F")" == $'ECHO_SIGNUP=allowlist\nECHO_GOOGLE_SCOPES=gsc\nECHO_MAX_OWNED=500' ]] || fail "замена задела другие строки или дублирует: $(cat "$F")"
grep -qxF 'log: set-public: ECHO_MAX_OWNED=500' "$T/log" || fail "журнал: $(cat "$T/log")"
for good in 1 99999; do setpub ECHO_MAX_OWNED "$good" >/dev/null || fail "ECHO_MAX_OWNED: «$good» отвергнуто"; done
before=$(cat "$F")
for bad in '' 0 010 -1 +5 1.5 ' 10' '10 ' 10x 100000 '1;id' '$(id)' 'a[$(id)]' off; do
  if out=$(setpub ECHO_MAX_OWNED "$bad"); then fail "ECHO_MAX_OWNED: принято «$bad»: $out"; fi
  [[ "$(cat "$F")" == "$before" ]] || fail "файл изменен после отказа для «$bad»"
done
printf 'ECHO_MAX_OWNED=500\n' > "$F"; out=$(status)
grep -qxF 'ECHO_MAX_OWNED: 500' <<< "$out" || fail "status: число не показано: $out"
grep -qxF 'прочих строк: 0' <<< "$out" || fail "status: ECHO_MAX_OWNED посчитан как прочая строка: $out"
printf 'ECHO_MAX_OWNED=fakevalue96\n' > "$F"; out=$(status)
grep -q fakevalue96 <<< "$out" && fail "status напечатал недопустимое значение"
grep -qxF 'ECHO_MAX_OWNED: задан' <<< "$out" || fail "status: недопустимое значение не помечено: $out"
printf 'ECHO_SIGNUP=allowlist\n' > "$F"; out=$(status)
grep -qxF 'ECHO_MAX_OWNED: не задан' <<< "$out" || fail "status без строки: $out"

# 9. Issue 636: каждый выключатель перечня ставится, виден в status и в журнале после фильтра, снимается unset-public
UNSET=$(sed -n '/^  unset-public)$/,/^    log "unset-public: \$name убран/p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$UNSET" ]] || fail "нет unset-public"
unsetpub() { ( set -- unset-public "$1"; eval "$UNSET" ) 2>&1; }
declare -A ok=( [ECHO_ADMIN_INVITE_MAIL]='on off' [ECHO_AI_PROBE_MODE]='live off' [ECHO_BLOG_CNAME]='on off'
  [ECHO_CLIENT_DELETE_APPLY]='0' [ECHO_EMAIL_LOGIN]='on off' [ECHO_FIRST_COLLECT]='on off' [ECHO_FRESH_NUMBERS]='on off'
  [ECHO_GOOGLE_SCOPES]='gsc gsc,ga4' [ECHO_GOOGLE_SITE_ADD]='on off' [ECHO_INDEXNOW]='1 0' [ECHO_MAX_OWNED]='1 500 99999' [ECHO_METRIKA_WRITE]='on off' [ECHO_REPORT_MAIL]='on off'
  [ECHO_PAGE_EDIT_SWEEP]='on off' [ECHO_PAGE_IMPROVE]='on off'
  [ECHO_SITE_AUTO_PLAN]='on off' [ECHO_SITE_PLAN_SWEEP]='on off' [ECHO_SITE_SETUP_SWEEP]='on off' [ECHO_WM_DETAILS]='on off'
  [ECHO_WM_QUERIES]='1 0' [ECHO_WM_QUERIES_EXPORT]='on off' [ECHO_YANDEX_ARTICLE_SEARCH]='on off' )
declare -A no=( [ECHO_ADMIN_INVITE_MAIL]='1' [ECHO_AI_PROBE_MODE]='fake on LIVE 1 live|off' [ECHO_BLOG_CNAME]='1'
  [ECHO_CLIENT_DELETE_APPLY]='1 on off' [ECHO_EMAIL_LOGIN]='OFF' [ECHO_FIRST_COLLECT]='0' [ECHO_FRESH_NUMBERS]='0'
  [ECHO_GOOGLE_SCOPES]='ga4' [ECHO_GOOGLE_SITE_ADD]='1 true' [ECHO_INDEXNOW]='on' [ECHO_MAX_OWNED]='0 100000' [ECHO_METRIKA_WRITE]='1' [ECHO_REPORT_MAIL]='1'
  [ECHO_PAGE_EDIT_SWEEP]='0' [ECHO_PAGE_IMPROVE]='0'
  [ECHO_SITE_AUTO_PLAN]='no' [ECHO_SITE_PLAN_SWEEP]='0' [ECHO_SITE_SETUP_SWEEP]='0' [ECHO_WM_DETAILS]='0'
  [ECHO_WM_QUERIES]='on' [ECHO_WM_QUERIES_EXPORT]='1' [ECHO_YANDEX_ARTICLE_SEARCH]='1' )
names=$(awk '{ print $1 }' <<< "$PUBLIC_SWITCHES")
[[ "$(sort <<< "$names")" == "$(printf '%s\n' "${!ok[@]}" | sort)" ]] || fail "тест не покрывает перечень: $names"
rm -f "$ETC/api.env"
base=$'ECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a'
for n in $names; do
  for v in ${ok[$n]}; do
    echo "$base" > "$F"; : > "$T/log"
    setpub "$n" "$v" >/dev/null || fail "$n=$v отвергнуто"
    [[ "$(cat "$F")" == "$base"$'\n'"$n=$v" ]] || fail "$n: файл после $v: $(cat "$F")"
    grep -qxF "log: set-public: $n=$v" "$T/log" || fail "нет строки журнала для $n: $(cat "$T/log")"
    st=$(status)
    grep -qxF "$n: $v" <<< "$st" || fail "status не показал $n: $st"
    grep -qxF 'прочих строк: 0' <<< "$st" || fail "status: $n посчитан как прочая строка: $st"
    grep -qxF "$n: $v" <<< "$("$here/redact-status.sh" <<< "$st")" || fail "redact-status.sh скрыл допустимое значение $n=$v"
    grep -qxF "$n: $v" <<< "$("$here/redact-status.sh" <<< $'== несекретные настройки\n'"$n=$v")" || fail "redact-status.sh: строка $n=$v старой echo-ctl"
  done
  before=$(cat "$F")
  for v in ${no[$n]} '' ' on' 'on ' 'on;x' 'fakelogin31'; do
    if out=$(setpub "$n" "$v"); then fail "$n: принято значение «$v»: $out"; fi
    [[ "$(cat "$F")" == "$before" ]] || fail "$n: файл изменен после отказа для «$v»"
  done
  printf '%s\n%s=fakelogin32\n' "$base" "$n" > "$F"
  st=$(status); [[ "$st" != *fakelogin32* ]] || fail "status напечатал недопустимое значение $n"
  grep -qxF "$n: задан" <<< "$st" || fail "status: недопустимое значение $n не помечено «задан»: $st"
  red=$("$here/redact-status.sh" <<< $'== несекретные настройки (значения)\n'"$n=fakelogin32"$'\n== несекретные настройки (режим)\n'"$n: fakelogin32")
  [[ "$red" != *fakelogin32* ]] || fail "redact-status.sh пропустил недопустимое значение $n"
  [[ $(grep -cxF "$n: задан" <<< "$red") -eq 2 ]] || fail "redact-status.sh: пометка «задан» для $n: $red"
  printf '%s\n%s=%s\n' "$base" "$n" "${ok[$n]%% *}" > "$F"; : > "$T/log"; before=$(cat "$F")
  case $n in
    ECHO_AI_PROBE_MODE|ECHO_CLIENT_DELETE_APPLY)
      unsetpub "$n" >/dev/null && fail "unset-public снял $n"
      [[ "$(cat "$F")" == "$before" ]] || fail "отказ unset-public $n изменил файл" ;;
    *)
      unsetpub "$n" >/dev/null || fail "unset-public $n отвергнут"
      [[ "$(cat "$F")" == "$base" ]] || fail "unset-public $n: $(cat "$F")"
      grep -qxF "log: unset-public: $n убран из api-public.env; перезапустите echo-api" "$T/log" || fail "нет строки журнала unset-public $n"
      grep -qxF "$n: не задан" <<< "$(status)" || fail "status после снятия $n" ;;
  esac
done
# вне перечня и имена-шаблоны: ни set-public, ни unset-public не меняют файл. Экранированные имена (\137 = «_») awk -v раскрыл бы.
printf 'ECHO_SUPERADMIN_YANDEX_LOGIN=fakeowner\n%s\nECHO_BLOG_CNAME=off\n' "$base" > "$F"; before=$(cat "$F")
for n in 'ECHO\137BLOG_CNAME' 'ECHO\x5fBLOG_CNAME' 'ECHO_BLOG_CNAME\' 'ECHO_BLOG_[C]NAME' 'ECHO_BLOG_CNAME.*' 'ECHO_BLOG_CNAM' 'echo_blog_cname' \
    'on|off' '.*' '' ECHO_BLOG_IP ECHO_DNS_RESOLVERS ECHO_CONSENT_VERSION ECHO_YANDEX_EMAIL ECHO_TILDA_SERVER ECHO_GH_GUARDED_REPO_IDS TOKEN_ENC_KEY; do
  setpub "$n" on >/dev/null && fail "set-public принял имя «$n»"
  unsetpub "$n" >/dev/null && fail "unset-public принял имя «$n»"
  [[ "$(cat "$F")" == "$before" ]] || fail "имя «$n» изменило файл: $(cat "$F")"
done
switch_rule 'ECHO\137BLOG_CNAME' >/dev/null && fail "switch_rule опознал экранированное имя"
for n in ECHO_SIGNUP ECHO_SIGNUP_ALLOWLIST ECHO_SUPERADMIN_YANDEX_LOGIN ECHO_PAID_ACCESS ECHO_COMPANY_PROFILE ECHO_GH_PROTECTED_REPO_IDS; do
  unsetpub "$n" >/dev/null && fail "unset-public принял «$n»"
  [[ "$(cat "$F")" == "$before" ]] || fail "unset-public «$n» изменил файл"
done
# без файла: снятие не ошибка и файл не создает
rm -f "$F"; unsetpub ECHO_BLOG_CNAME >/dev/null || fail "unset-public без файла завершился ошибкой"
[[ ! -e "$F" ]] || fail "unset-public создал файл"
# ссылка вместо файла и сбой чтения: отказ без замены
printf 'ECHO_BLOG_CNAME=off\n' > "$T/target2"; ln -s "$T/target2" "$F"
unsetpub ECHO_BLOG_CNAME >/dev/null && fail "unset-public принял ссылку"
[[ -L "$F" && "$(cat "$T/target2")" == ECHO_BLOG_CNAME=off ]] || fail "ссылка заменена"
rm -f "$F"; ln -s "$T/no-such-file" "$F"
unsetpub ECHO_BLOG_CNAME >/dev/null && fail "unset-public принял битую ссылку"
[[ -L "$F" ]] || fail "битая ссылка заменена"
rm -f "$F"; echo "$base" > "$F"
( awk() { [[ $1 != -v ]] || return 2; command awk "$@"; }; unsetpub ECHO_BLOG_CNAME >/dev/null ) && fail "unset-public прошел при сбое чтения"
[[ "$(cat "$F")" == "$base" ]] || fail "unset-public при сбое чтения изменил файл"
ls -d "$ETC"/.api-public.* >/dev/null 2>&1 && fail "остался временный каталог"

# 10. один перечень: echo-ctl и redact-status.sh буква в букву, launch-api.yml предлагает все имена и значения
blk() { sed -n '/^# BEGIN PUBLIC_SWITCHES$/,/^# END PUBLIC_SWITCHES$/p' "$1"; }
[[ -n "$(blk "$here/redact-status.sh")" && "$(blk "$here/echo-ctl")" == "$(blk "$here/redact-status.sh")" ]] ||
  fail "перечень PUBLIC_SWITCHES в redact-status.sh отличается от echo-ctl"
# каждый выключатель, который читает код (getenv и значение on, off, 1 или 0 в одной строке), есть в перечне: иначе в
# документах он назван откатом, а поставить его на сервере нечем (Issue 1635). Исключения разобраны в
# echo-ctl; ECHO_COOKIE_SECURE не выключатель функции: 0 нужен только на стенде без https, на сервере его не ставят. Имя,
# прочитанное через константу (ECHO_YANDEX_ARTICLE_SEARCH), сверка не видит.
app=$here/../app/echo_api
if [[ -d $app ]]; then
  code=$(grep -rhE --include='*.py' '(getenv|environ\.get)\(["'"'"']ECHO_[A-Z0-9_]+["'"'"'].*["'"'"'](on|off|1|0)["'"'"']' "$app" | grep -oE 'ECHO_[A-Z0-9_]+' | sort -u)
  grep -qxF ECHO_PAGE_IMPROVE <<< "$code" || fail "выключатели в коде не найдены"
  for n in $code; do
    case $n in ECHO_SALES_WORKSPACE|ECHO_COMPANY_PROFILE|ECHO_COOKIE_SECURE|ECHO_YANDEX_EMAIL|ECHO_TILDA_SERVER) continue ;; esac
    grep -qxF "$n" <<< "$names" || fail "$n читает код, а в PUBLIC_SWITCHES его нет"
  done
fi
wf=$here/../.github/workflows/launch-api.yml
if [[ -f $wf ]]; then
  wfopt() { sed -n "/^      $1:\$/,/^        required:/{s/^ *options: \[\(.*\)\]\$/\1/p}" "$wf" | sed "s/', /'\n/g; s/, /\n/g" | tr -d "' "; }
  [[ "$(wfopt public_name | sort)" == "$(printf '%s\n' ECHO_SIGNUP ECHO_COMPANY_PROFILE ECHO_GH_PROTECTED_REPO_IDS ECHO_SALES_WORKSPACE $names | sort)" ]] ||
    fail "public_name в launch-api.yml не совпадает с перечнем: $(wfopt public_name)"
  # ветки set-public и unset-public из workflow выполняются как есть, ssh подменен: чужие имена не доходят до сервера
  WFC=$(sed -n '/^            set-public)$/,/^            migrate) /p' "$wf" | sed '$d')
  [[ -n "$WFC" ]] || fail "ветки set-public и unset-public в launch-api.yml не найдены"
  wfrun() {  # wfrun ДЕЙСТВИЕ ИМЯ ЗНАЧЕНИЕ: печатает команду, ушедшую на сервер
    # shellcheck disable=SC2034,SC2329
    ( ssh() { echo "ssh: ${*: -1}"; [[ -z "${WF_STDIN:-}" ]] || cat; }; ACTION=$1 PUBLIC_NAME=$2 PUBLIC_VALUE=$3 SSH_OPTS='' ctl=echo-ctl COMPANY_CLIENTS='' REPO_IDS=''
      eval "case \"\$ACTION\" in"$'\n'"$WFC"$'\n'"esac" ) 2>&1; }
  [[ "$(wfrun set-public ECHO_BLOG_CNAME on)" == 'ssh: echo-ctl set-public ECHO_BLOG_CNAME' ]] || fail "workflow: set-public не дошел до сервера"
  [[ "$(wfrun unset-public ECHO_BLOG_CNAME '')" == 'ssh: echo-ctl unset-public ECHO_BLOG_CNAME' ]] || fail "workflow: unset-public не дошел до сервера"
  # раздел «Продажи»: on и off доходят до сервера вместе со значением, другое значение отвергает сам workflow
  for v in on off; do
    [[ "$(WF_STDIN=1 wfrun set-public ECHO_SALES_WORKSPACE "$v")" == "ssh: echo-ctl set-public ECHO_SALES_WORKSPACE"$'\n'"$v" ]] || fail "workflow: ECHO_SALES_WORKSPACE=$v не дошел до сервера"
  done
  for v in '' ON 1 all 'on;id' $'on\noff'; do
    out=$(wfrun set-public ECHO_SALES_WORKSPACE "$v") && fail "workflow: ECHO_SALES_WORKSPACE принял «$v»"
    [[ "$out" != *'ssh: '* ]] || fail "workflow: ECHO_SALES_WORKSPACE «$v» ушло на сервер: $out"
  done
  for n in ECHO_PAID_ACCESS ECHO_SIGNUP_ALLOWLIST ECHO_SUPERADMIN_YANDEX_LOGIN 'ECHO_X;id' TOKEN_ENC_KEY; do
    out=$(wfrun set-public "$n" on) && fail "workflow: set-public принял «$n»"
    [[ "$out" != *'ssh: '* ]] || fail "workflow: «$n» ушло на сервер: $out"
  done
  for n in ECHO_SIGNUP ECHO_SIGNUP_ALLOWLIST ECHO_PAID_ACCESS ECHO_SALES_WORKSPACE ECHO_COMPANY_PROFILE ECHO_GH_PROTECTED_REPO_IDS 'ECHO_X;id' TOKEN_ENC_KEY; do
    out=$(wfrun unset-public "$n" '') && fail "workflow: unset-public принял «$n»"
    [[ "$out" != *'ssh: '* ]] || fail "workflow: «$n» ушло на сервер: $out"
  done
  values=$(wfopt public_value)
  for n in $names; do
    [[ $n == ECHO_MAX_OWNED ]] && continue
    for v in ${ok[$n]}; do grep -qxF "$v" <<< "$values" || fail "launch-api.yml: нет значения $v для $n"; done
  done
fi

# Режим проверяется в тех же ветках set-public, status и run_py_as_echo, что на сервере.
rm -f "$F"; : > "$T/log"
export ECHO_PAID_ACCESS=enforce
grep -qxF 'ECHO_PAID_ACCESS: observe (для новых процессов)' <<< "$(status)" || fail "по умолчанию нужен observe"
printf 'OTHER="a b"\nTHING=\047x y\047\nECHO_PAID_ACCESS=enforce\n' > "$ETC/api.env"
grep -qxF 'ECHO_PAID_ACCESS: enforce (для новых процессов)' <<< "$(status)" || fail "потерян прежний режим api.env"
printf 'ECHO_SIGNUP=closed\n' > "$F"
for good in observe enforce; do
  setpub ECHO_PAID_ACCESS "$good" >/dev/null || fail "отвергнут $good"
  [[ "$(cat "$F")" == "ECHO_SIGNUP=closed"$'\n'"ECHO_PAID_ACCESS=$good" ]] || fail "затронут сосед или остался дубль"
  out=$(status)
  grep -qxF "ECHO_PAID_ACCESS: $good (для новых процессов)" <<< "$out" || fail "режим не виден в status"
  grep -qxF 'прочих строк: 0' <<< "$out" || fail "режим посчитан как посторонняя строка"
done
before=$(cat "$F")
for bad in '' ENFORCE enforceX ' enforce' 'observe ' on 1 'observe;id' $'observe\nenforce' $'observe\r'; do
  if setpub ECHO_PAID_ACCESS "$bad" >/dev/null; then fail "принято «$bad»"; fi
  [[ "$(cat "$F")" == "$before" ]] || fail "режим изменился после отказа"
done
if printf 'ob\0serve\n' | ( set -- set-public ECHO_PAID_ACCESS; eval "$BLOCK" ) >/dev/null 2>&1; then fail "принят NUL"; fi
if setpub ECHO_PAID_ACCESS_X observe >/dev/null; then fail "принято чужое имя"; fi
setpub ECHO_SIGNUP allowlist >/dev/null || fail "ошибка смены соседней настройки"
grep -qxF 'ECHO_PAID_ACCESS=enforce' "$F" || fail "сброшен режим при смене соседней настройки"
for service in "$here/echo-api.service" "$here/systemd/echo-publisher.service"; do
  [[ "$(grep '^EnvironmentFile=' "$service" | tail -2)" == $'EnvironmentFile=-/etc/echo/api.env\nEnvironmentFile=-/etc/echo/api-public.env' ]] ||
    fail "порядок настроек $service отличается от echo-ctl"
done
[[ "$(grep '^EnvironmentFile=' "$here/echo-api.service")" == $'EnvironmentFile=/etc/echo/database.env\nEnvironmentFile=/etc/echo/token.env\nEnvironmentFile=-/etc/echo/publisher.env\nEnvironmentFile=-/etc/echo/github-app.env\nEnvironmentFile=-/etc/echo/api.env\nEnvironmentFile=-/etc/echo/api-public.env' ]] ||
  fail "порядок файлов echo-api изменился"
[[ "$(grep '^EnvironmentFile=' "$here/systemd/echo-publisher.service")" == $'EnvironmentFile=/etc/echo/database.env\nEnvironmentFile=/etc/echo/token.env\nEnvironmentFile=/etc/echo/publisher.env\nEnvironmentFile=-/etc/echo/github-app.env\nEnvironmentFile=-/etc/echo/api.env\nEnvironmentFile=-/etc/echo/api-public.env' ]] ||
  fail "порядок файлов публикатора изменился"

# Прогоняем настоящий запускатель с заменой процессов. Нет доступа к базе, sudo и службам.
for fn in wm_queries_export run_py_as_echo schema_state schema_gate details_terminal work_access_preview; do eval "$(sed -n "/^$fn() {/,/^}/p" "$here/echo-ctl")"; done
PREVIEW=$(sed -n '/^  work-access)$/,/^    shift; work_access_preview /p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$PREVIEW" ]] || fail "нет команды сверки"
preview() { ( set -- work-access "$@"; eval "$PREVIEW" ) 2>&1; }
# shellcheck disable=SC2034  # VENVS читает функция из echo-ctl
VENVS=$T/venvs; mkdir -p "$VENVS/test/bin"; touch "$VENVS/test/bin/python"; chmod +x "$VENVS/test/bin/python"
db_url() { echo mockdb; }
current_release() { echo current; }
release_api() { echo "$T"; }
lock_id() { echo test; }
runuser() {
  [[ "$1 $2 $3" == "-u echo -m" && "$DATABASE_URL" == mockdb ]] || return 1
  printf '%s %s\n' "$ECHO_PAID_ACCESS" "$*" >> "$T/called"
  case "$*" in
    *"-m alembic current") [[ "$PGOPTIONS" == '-c default_transaction_read_only=on' ]] || return 1; echo 'abc (head)' ;;
    *"-m echo_api.work_access --details"*) [[ "$PGOPTIONS" == '-c default_transaction_read_only=on' ]] || return 1
      echo 'private-error' >&2; printf '%s\n' "$details_report" ;;
    *"-m echo_api.work_access") [[ "$PGOPTIONS" == '-c default_transaction_read_only=on' ]] || return 1
      echo 'private-error' >&2; printf '%s\n' "$report" ;;
    *) printf '%s\n' "$ECHO_PAID_ACCESS" ;;
  esac
}
export ECHO_PAID_ACCESS=observe
for target in echo_api.content_input echo_api.publishing; do
  [[ "$(run_py_as_echo test "$T" -m "$target")" == enforce ]] || fail "режим не передан в $target"
done
report='{"day": "2026-12-19", "enforcing": true, "projects": {"allowed": 2, "payment_required": 1}, "unlinked_invites": 1}'
[[ "$(preview)" == "$report" ]] || fail "сверка: нет ожидаемых счетчиков"
# Проверка интерактивного режима заменена только в тесте.
details_terminal() { return 1; }
if out=$(preview --details); then fail "подробности без терминала разрешены"; fi
[[ "$out" != *private-* ]] || fail "ошибка раскрыла данные"
details_terminal() { return 0; }
id=00000000-0000-4000-8000-000000000001
details_report=$(printf '%s\n' "$report" \
  '{"blocked_projects": 1, "limit": 50, "next_offset": null, "offset": 0}' \
  "{\"delivery\": \"allowed\", \"launch\": \"payment_required\", \"project_id\": \"$id\"}" \
  "{\"invite_id\": \"$id\"}")
[[ "$(preview --details)" == "$details_report" ]] || fail "не показана проверенная страница"
grep -qF -- '--details --limit 50 --offset 0' "$T/called" || fail "не переданы параметры страницы"
grep -qF "$id" "$T/log" && fail "id попал в журнал"
for args in '--details --limit 0' '--details --limit 101' '--details --offset 1000000' \
    '--details --limit 01' '--details --offset -1' '--details --limit' \
    '--details --limit 1 --limit 2' '--details --offset 1 --offset 2' \
    '--details --unknown 1' '--limit 1'; do
  if preview $args >/dev/null; then fail "приняты параметры $args"; fi
done
details_report=$(printf '%s\n' "$report" '{"blocked_projects": 2, "limit": 1, "next_offset": 1, "offset": 0}' \
  "{\"delivery\": \"allowed\", \"launch\": \"ended\", \"project_id\": \"$id\"}")
[[ "$(preview --details --limit 1 --offset 0)" == "$details_report" ]] || fail "не показана страница"
good_details=$details_report
for bad in "$report" "$good_details"$'\nprivate-key' \
    "$good_details"$'\n''{"invite_id": "private-key"}'; do
  details_report=$bad
  if out=$(preview --details --limit 1); then fail "принят неверный отчет"; fi
  [[ "$out" != *private-* && "$out" != *"$id"* ]] || fail "непроверенный отчет раскрыт"
done
details_report=$(printf '%s\n' "$report" '{"blocked_projects": 2, "limit": 1, "next_offset": 1, "offset": 1}')
if out=$(preview --details --limit 1); then fail "принят неверный offset"; fi
[[ "$out" != *private-* ]] || fail "ошибка раскрыла данные"
if preview extra >/dev/null; then fail "сверка приняла аргументы"; fi
setpub ECHO_PAID_ACCESS observe >/dev/null || fail "ошибка отката"
if preview >/dev/null; then fail "принят отчет с неверным режимом"; fi
report='{"day": "2026-12-19", "enforcing": false, "projects": {}, "unlinked_invites": 0}'
[[ "$(preview)" == "$report" ]] || fail "сверка при пустой базе"
for report in 'private-key' "$report"$'\nprivate-key' '{"day": "2026-12-19", "enforcing": false, "projects": {"private-key": 2}, "unlinked_invites": 0}'; do
  if out=$(preview); then fail "принят посторонний вывод"; fi
  [[ "$out" != *private-* ]] || fail "посторонний вывод стал публичным"
done
: > "$T/called"
for bad in 'ECHO_PAID_ACCESS=private-key' ' ECHO_PAID_ACCESS =observe' $'ECHO_PAID_ACCESS=enforce\nECHO_PAID_ACCESS=observe' 'ECHO_PAID_ACCESS="observe"' \
    $'OTHER="unfinished\nECHO_PAID_ACCESS=observe' $'OTHER=next\\\nECHO_PAID_ACCESS=observe'; do
  printf '%s\n' "$bad" > "$F"
  out=$(status)
  grep -qxF 'ECHO_PAID_ACCESS: ошибка настройки' <<< "$out" || fail "нет предупреждения"
  [[ "$out" != *private-key* ]] || fail "напечатано значение из файла"
  if ( run_py_as_echo test "$T" -m echo_api.publishing ) >/dev/null 2>&1; then fail "небезопасный запуск при ошибке"; fi
done
[[ ! -s "$T/called" ]] || fail "python запустился с ошибочным режимом"
[[ "$(PGOPTIONS='-c default_transaction_read_only=on' run_py_as_echo test "$T" -m alembic current)" == 'abc (head)' ]] ||
  fail "ошибка режима помешала проверке миграций"
# Раздел продаж выключен по умолчанию. Проверяем приоритет, отказ и безопасное снятие настройки.
UNSET=$(sed -n '/^  unset-public)$/,/^    log "unset-public:/p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$UNSET" ]] || fail "нет unset-public"
unsetpub() { ( set -- unset-public "$1"; eval "$UNSET" ) 2>&1; }
rm -f "$F" "$ETC/api.env"
export ECHO_SALES_WORKSPACE=on
grep -qxF 'ECHO_SALES_WORKSPACE: off (для новых процессов)' <<< "$(status)" || fail "по умолчанию off"
printf 'OTHER=private-key\nECHO_SALES_WORKSPACE=on\n' > "$ETC/api.env"
printf 'ECHO_SIGNUP=closed\n' > "$F"
grep -qxF 'ECHO_SALES_WORKSPACE: on (для новых процессов)' <<< "$(status)" || fail "не прочитан старый режим"
for good in on off; do
  setpub ECHO_SALES_WORKSPACE "$good" >/dev/null || fail "отвергнут $good"
  [[ "$(cat "$F")" == "ECHO_SIGNUP=closed"$'\n'"ECHO_SALES_WORKSPACE=$good" ]] || fail "потеря соседних строк"
  out=$(status)
  grep -qxF "ECHO_SALES_WORKSPACE: $good (для новых процессов)" <<< "$out" || fail "нет режима"
  grep -qxF 'прочих строк: 0' <<< "$out" || fail "режим посчитан посторонним"
  [[ "$out" != *private-key* ]] || fail "status раскрыл значение"
done
before=$(cat "$F")
for bad in '' ON true ' on' 'off ' $'on\noff' $'off\r' 'private-key'; do
  if setpub ECHO_SALES_WORKSPACE "$bad" >/dev/null; then fail "принято неверное значение"; fi
  [[ "$(cat "$F")" == "$before" ]] || fail "файл изменен после отказа"
done
if printf 'o\0n\n' | ( set -- set-public ECHO_SALES_WORKSPACE; eval "$BLOCK" ) >/dev/null 2>&1; then fail "принят NUL"; fi
if setpub ECHO_SALES_WORKSPACE_X on >/dev/null; then fail "принято чужое имя"; fi
if unsetpub ECHO_SALES_WORKSPACE >/dev/null; then fail "снятие открыло старый on"; fi
[[ "$(cat "$F")" == "$before" ]] || fail "файл изменен после отказа снятия"
printf 'OTHER=private-key\n' > "$ETC/api.env"
unsetpub ECHO_SALES_WORKSPACE >/dev/null || fail "не удалось снять назначение"
[[ "$(cat "$F")" == ECHO_SIGNUP=closed ]] || fail "сняты соседние строки"
grep -qxF 'ECHO_SALES_WORKSPACE: off (для новых процессов)' <<< "$(status)" || fail "снятие не выключило раздел"
for bad in 'ECHO_SALES_WORKSPACE=private-key' ' ECHO_SALES_WORKSPACE =on' $'ECHO_SALES_WORKSPACE=on\nECHO_SALES_WORKSPACE=off' 'ECHO_SALES_WORKSPACE="on"'; do
  printf '%s\n' "$bad" > "$F"
  out=$(status)
  grep -qxF 'ECHO_SALES_WORKSPACE: ошибка настройки' <<< "$out" || fail "неверный формат не обнаружен"
  [[ "$out" != *private-key* ]] || fail "постороннее значение выведено"
done
# Приоритет файлов совпадает с EnvironmentFile. Чужие значения не выходят в status.
rm -f "$F" "$ETC/api.env" "$ETC/token.env" "$ETC/database.env" "$ETC/publisher.env"
printf 'DATABASE_URL=private-key\nECHO_PAID_ACCESS=enforce\nECHO_SALES_WORKSPACE=on\n' > "$ETC/database.env"
[[ "$(paid_access_mode)" == enforce && "$(sales_workspace_mode)" == on ]] || fail "не прочитан нижний файл службы"
printf 'TOKEN_ENC_KEY=private-key\nECHO_PAID_ACCESS=observe\nECHO_SALES_WORKSPACE=off\n' > "$ETC/token.env"
[[ "$(paid_access_mode)" == observe && "$(sales_workspace_mode)" == off ]] || fail "token.env не имеет приоритета"
printf 'ECHO_MARKER_SECRET=private-key\nECHO_PAID_ACCESS=enforce\nECHO_SALES_WORKSPACE=on\n' > "$ETC/publisher.env"
[[ "$(paid_access_mode)" == enforce && "$(sales_workspace_mode)" == on ]] || fail "publisher.env не имеет приоритета над token.env (кабинет и публикатор читают его одинаково)"
printf 'ECHO_MARKER_SECRET=private-key\nECHO_PAID_ACCESS=enforce\nECHO_SALES_WORKSPACE=off\n' > "$ETC/publisher.env"
printf 'ECHO_PAID_ACCESS=observe\nECHO_SALES_WORKSPACE=on\n' > "$ETC/api.env"
[[ "$(paid_access_mode)" == observe && "$(sales_workspace_mode)" == on ]] || fail "api.env не имеет приоритета"
printf 'ECHO_PAID_ACCESS=enforce\nECHO_SALES_WORKSPACE=off\n' > "$F"
[[ "$(paid_access_mode)" == enforce && "$(sales_workspace_mode)" == off ]] || fail "публичный файл не имеет приоритета"
out=$(status)
[[ "$out" != *private-key* ]] || fail "status раскрыл секрет"
if unsetpub ECHO_SALES_WORKSPACE >/dev/null; then fail "снятие включило старый режим"; fi
rm -f "$F" "$ETC/api.env" "$ETC/publisher.env"
printf 'TOKEN_ENC_KEY=private-key\nECHO_PAID_ACCESS=private-key\nECHO_SALES_WORKSPACE=private-key\n' > "$ETC/token.env"
if out=$(paid_access_mode); then fail "неверный режим token.env принят"; fi
[[ "$out" != *private-key* ]] || fail "неверное значение раскрыто"
if out=$(sales_workspace_mode); then fail "неверный режим продаж принят"; fi
[[ "$out" != *private-key* ]] || fail "неверное значение раскрыто"
rm -f "$ETC/token.env" "$ETC/database.env"
printf 'ECHO_PAID_ACCESS=observe\n' > "$F"
mv "$F" "$T/target"; ln -s "$T/target" "$F"
if setpub ECHO_PAID_ACCESS observe >/dev/null; then fail "принята ссылка"; fi
[[ -L "$F" ]] || fail "ссылка заменена"
echo "echo-ctl set-public: все проверки прошли"
