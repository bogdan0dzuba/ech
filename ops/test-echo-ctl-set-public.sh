#!/usr/bin/env bash
# Issue 354: echo-ctl set-public принимает ECHO_GOOGLE_SCOPES только со значениями gsc и gsc,ga4; прежние имена и запреты не меняются;
# запись заменяет только свою строку; status показывает значение (не секрет). Ветки set-public, unset-public и «несекретные
# настройки» status выполняются как есть вместе с перечнем PUBLIC_SWITCHES; подменены только install и log (root и боевой
# каталог не нужны). Issue 636 (A11-05): выключатели из перечня ставятся и снимаются, чужие имена и значения отвергаются;
# перечень один и тот же в echo-ctl, redact-status.sh и launch-api.yml.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
BLOCK=$(sed -n '/^  set-public)$/,/^    echo "служба API увидит значение/p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$BLOCK" ]] || fail "ветка set-public не найдена в echo-ctl"
grep -q 'install -T -m 0640 -o root -g echo "\$tmp" "\$ETC/api-public.env"' <<< "$BLOCK" || fail "ветка set-public изменилась: проверьте подмену install"
STATUS=$(sed -n '/^    echo "== несекретные настройки/,/^    echo "== копии"/p' "$here/echo-ctl" | sed '$d')
grep -q 'done <<< "\$PUBLIC_SWITCHES"' <<< "$STATUS" || fail "status не обходит перечень PUBLIC_SWITCHES (или раздел изменился)"
UNSET=$(sed -n '/^  unset-public)$/,/^  backup-run)/p' "$here/echo-ctl" | sed '1d; $d' | sed '$ s/ ;;$//')
[[ -n "$UNSET" ]] || fail "ветка unset-public не найдена в echo-ctl"
grep -q 'install -T -m 0640 -o root -g echo "\$tmp" "\$ETC/api-public.env"' <<< "$UNSET" || fail "ветка unset-public изменилась: проверьте подмену install"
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
unsetpub() { ( set -- unset-public "$1"; eval "$UNSET" ) 2>&1; }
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

# 7. Issue 636: каждый выключатель перечня ставится допустимым значением, показывается в status и снимается unset-public
declare -A good=( [ECHO_ADMIN_INVITE_MAIL]=on [ECHO_AI_PROBE_MODE]=off [ECHO_BLOG_CNAME]=on
  [ECHO_EMAIL_LOGIN]=off [ECHO_GOOGLE_SCOPES]=gsc
  [ECHO_INDEXNOW]=1 [ECHO_SITE_AUTO_PLAN]=off [ECHO_WM_QUERIES]=1 [ECHO_YANDEX_ARTICLE_SEARCH]=on )
declare -A bad=( [ECHO_ADMIN_INVITE_MAIL]='1' [ECHO_AI_PROBE_MODE]='live' [ECHO_BLOG_CNAME]='1'
  [ECHO_EMAIL_LOGIN]='OFF'
  [ECHO_GOOGLE_SCOPES]='ga4' [ECHO_INDEXNOW]='on' [ECHO_SITE_AUTO_PLAN]='no' [ECHO_WM_QUERIES]='on' [ECHO_YANDEX_ARTICLE_SEARCH]='1' )
names=$(awk '{ print $1 }' <<< "$PUBLIC_SWITCHES")
[[ "$(sort <<< "$names")" == "$(printf '%s\n' "${!good[@]}" | sort)" ]] || fail "тест не покрывает перечень: $names"
for n in $names; do
  printf 'ECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a\n' > "$F"; : > "$T/log"
  out=$(setpub "$n" "${good[$n]}") || fail "$n=${good[$n]} отвергнуто: $out"
  grep -qxF "$n=${good[$n]}" "$F" || fail "$n не записан: $(cat "$F")"
  grep -qxF "log: set-public: $n=${good[$n]}" "$T/log" || fail "нет строки журнала для $n: $(cat "$T/log")"
  grep -q 'перезапуска' <<< "$out" || fail "нет подсказки о перезапуске для $n"
  st=$(status)
  grep -qxF "$n: ${good[$n]}" <<< "$st" || fail "status не показал $n: $st"
  grep -qxF 'прочих строк: 0' <<< "$st" || fail "status: $n посчитан как прочая строка: $st"
  [[ "$("$here/redact-status.sh" <<< "$st")" == "$st" ]] || fail "redact-status.sh изменил допустимую строку $n"
  before=$(cat "$F")
  for v in "${bad[$n]}" '' " ${good[$n]}" "${good[$n]} " "${good[$n]};x" "${good[$n]}x" 'fakelogin31'; do
    if out=$(setpub "$n" "$v"); then fail "$n: принято значение «$v»: $out"; fi
    [[ "$(cat "$F")" == "$before" ]] || fail "$n: файл изменен после отказа для «$v»"
  done
  printf '%s=fakelogin32\n' "$n" >> "$F"
  st=$(status); grep -q fakelogin32 <<< "$st" && fail "status напечатал недопустимое значение $n"
  grep -qxF "$n: задан" <<< "$st" || fail "status: недопустимое значение $n не помечено «задан»: $st"
  grep -q fakelogin32 <<< "$("$here/redact-status.sh" <<< "$(printf "== несекретные настройки (значения)\\n%s=fakelogin32\\n== несекретные настройки (режим)\\n%s: fakelogin32\\n" "$n" "$n")")" && fail "redact-status.sh пропустил недопустимое значение $n"
  : > "$T/log"; unsetpub "$n" >/dev/null || fail "unset-public $n отвергнут"
  grep -q "^$n=" "$F" && fail "unset-public не снял $n: $(cat "$F")"
  [[ "$(cat "$F")" == $'ECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a' ]] || fail "unset-public задел другие строки: $(cat "$F")"
  grep -qxF "log: unset-public: $n снят" "$T/log" || fail "нет строки журнала unset-public $n"
  grep -qxF "$n: не задан" <<< "$(status)" || fail "status после снятия $n"
done
# unset-public: только имена перечня; без файла не создает его
printf 'ECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a\nECHO_SUPERADMIN_YANDEX_LOGIN=fakeowner\n' > "$F"; before=$(cat "$F")
for n in ECHO_SIGNUP ECHO_SIGNUP_ALLOWLIST ECHO_SUPERADMIN_YANDEX_LOGIN TOKEN_ENC_KEY ECHO_COOKIE_SECURE 'ECHO_BLOG_CNAME.*' '.*' ''; do
  unsetpub "$n" >/dev/null && fail "unset-public принял «$n»"
  [[ "$(cat "$F")" == "$before" ]] || fail "unset-public «$n» изменил файл"
done
rm -f "$F"; unsetpub ECHO_BLOG_CNAME >/dev/null || fail "unset-public без файла завершился ошибкой"
[[ ! -e "$F" ]] || fail "unset-public создал файл"
# имена-регулярные выражения и похожие на перечень не принимаются set-public
for n in 'ECHO_BLOG_CNAME.*' 'ECHO_BLOG_CNAM' 'echo_blog_cname' 'ECHO_BLOG_CNAME_X' 'on|off'; do
  setpub "$n" on >/dev/null && fail "set-public принял имя «$n»"
done

# С1 приемки PR 714: имя с экранированием (awk -v раскрывает \137 и \x5f в «_»), шаблоном или вне ECHO_[A-Z0-9_] отвергается,
# файл не меняется; set-public и unset-public не стирают чужие строки
printf 'ECHO_SUPERADMIN_YANDEX_LOGIN=fakeowner\nECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=fake-a\nECHO_BLOG_CNAME=off\n' > "$F"; before=$(cat "$F")
for n in 'ECHO\137BLOG_CNAME' 'ECHO\x5fBLOG_CNAME' 'ECHO_BLOG\137CNAME' 'ECHO_BLOG_CNAME\' 'ECHO_BLOG_[C]NAME' 'ECHO_BLOG_CNAME$' 'ECHO_BLOG_IP' 'ECHO_DNS_RESOLVERS' 'ECHO_CONSENT_VERSION' 'ECHO_AUDIT_CONSENT_VERSION'; do
  setpub "$n" on >/dev/null && fail "set-public принял имя «$n»"
  [[ "$(cat "$F")" == "$before" ]] || fail "set-public «$n» изменил файл: $(cat "$F")"
  unsetpub "$n" >/dev/null && fail "unset-public принял имя «$n»"
  [[ "$(cat "$F")" == "$before" ]] || fail "unset-public «$n» изменил файл: $(cat "$F")"
done
switch_rule 'ECHO\137BLOG_CNAME' >/dev/null && fail "switch_rule опознал экранированное имя"
# сбой чтения файла (grep код 2) фатален: файл не заменяется
mkdir -p "$T/bin"; printf '#!/bin/sh\nexit 2\n' > "$T/bin/grep"; chmod +x "$T/bin/grep"
if PATH="$T/bin:$PATH" setpub ECHO_BLOG_CNAME on >/dev/null; then fail "set-public прошел при сбое grep"; fi
[[ "$(cat "$F")" == "$before" ]] || fail "set-public при сбое grep изменил файл"
if PATH="$T/bin:$PATH" unsetpub ECHO_BLOG_CNAME >/dev/null; then fail "unset-public прошел при сбое grep"; fi
[[ "$(cat "$F")" == "$before" ]] || fail "unset-public при сбое grep изменил файл"

# 8. один перечень: echo-ctl, redact-status.sh (буква в букву) и варианты public_name в launch-api.yml
blk() { sed -n '/^# BEGIN PUBLIC_SWITCHES$/,/^# END PUBLIC_SWITCHES$/p' "$1"; }
[[ -n "$(blk "$here/redact-status.sh")" && "$(blk "$here/echo-ctl")" == "$(blk "$here/redact-status.sh")" ]] || fail "перечень PUBLIC_SWITCHES в redact-status.sh отличается от echo-ctl"
wf=$here/../.github/workflows/launch-api.yml
opts=$(sed -n '/^      public_name:$/,/^      [a-z_]*:$/{s/^ *options: \[\(.*\)\]$/\1/p}' "$wf" | tr -d ' ' | tr ',' '\n' | sort)
[[ "$opts" == "$(printf 'ECHO_SIGNUP\n%s\n' "$names" | sort)" ]] || fail "public_name в launch-api.yml не совпадает с перечнем: $opts"
echo "echo-ctl set-public: все проверки прошли"
