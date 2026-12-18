#!/usr/bin/env bash
# Решение 895, часть 5а: echo-ctl site-live-set, site-live-follow, site-live-status и site-blog-decide на временном каталоге.
# Python (echo_api.site_blog) заменен заглушкой: решение по файлам проверяют тесты app/tests/test_site_blog.py, здесь
# проверяется root-часть: имя и состав сборки, сравнение с заменой, код текущего релиза, копия перечня у root, симлинк.
# Нужен root (install -o root, как на сервере): в CI запускается через sudo.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root (sudo $0)"; exit 2; }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
die() { echo "die: $*" >&2; exit 1; }
LOG=$T/ctl.log
log() { echo "log: $*" >> "$LOG"; }
ROOT=$T/opt; STATE=$T/state
mkdir -p "$ROOT/releases" "$ROOT/site-builds" "$STATE" "$T/run"
# переменные и функции из echo-ctl
eval "$(sed -n '/^SITE_LIVE=\$ROOT\/site-live$/,/^SITE_MAX_FILES=/p' "$here/echo-ctl")"
SITE_LOCK=$T/run/site-live.lock
# shellcheck disable=SC2034  # читают функции из echo-ctl
SWITCH_LOCK=$T/run/deploy-switch.lock
for f in current_release site_live_name site_live_hash site_list_ok site_build_ok site_point site_locks site_live_follow \
         site_live_status site_deployed_lines site_blog_decide site_live_set; do
  eval "$(sed -n "/^$f() {/,/^}/p" "$here/echo-ctl")"
  [[ "$(type -t "$f")" == function ]] || fail "функция $f не найдена в echo-ctl"
done
site_locks() { exec 7>"$SITE_LOCK"; flock -w 5 7 || die "блокировка"; }
[[ "$SITE_FALLBACK" == "$ROOT/current/site" ]] || fail "сайт релиза не из current"

A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40})
for r in $A $B; do mkdir -p "$ROOT/releases/$r/site"; echo "$r" > "$ROOT/releases/$r/site/index.html"; done
cur_to() { ln -sfn "$ROOT/releases/$1" "$ROOT/current"; }
live() { readlink "$ROOT/site-live" 2>/dev/null || echo нет; }
P1=$(printf '1%.0s' {1..40}); P2=$(printf '2%.0s' {1..40}); P3=$(printf '3%.0s' {1..40})
mkbuild() {  # mkbuild КОД «строки перечня»: печатает имя сборки
  local code=$1 list=$2 h d
  h=$(printf '%s' "$list" | sha1sum | cut -c1-40); d=$ROOT/site-builds/$code-$h
  rm -rf "$d"; mkdir -p "$d/blog"
  echo idx > "$d/index.html"; echo 404 > "$d/404.html"
  printf '%s' "$list" > "$d/blog.list"
  printf 'code=%s\nblog=%s\n' "$code" "$h" > "$d/site-version.txt"
  echo "$code-$h"
}
# заглушка python: что пришло на вход и какой код вернуть
PYRC=0
site_py() {
  cp "$sl_work/in" "$T/py.in"; echo "$1" >> "$T/py.calls"
  if [[ "$1" == decide ]]; then echo '{"held":[],"schema":1}' > "$sl_work/out"; fi
  printf '%s' "$PYRC"
}
try() { set +e; ( set -e; "$@" ) >"$T/o" 2>"$T/e"; rc=$?; set -e; }

# 1. ссылки нет: status none; follow без сборок ставит сайт релиза, код 5
cur_to "$A"
try site_live_status; grep -qx 'site-live=none' "$T/o" || fail "1: $(cat "$T/o")"
try site_live_follow
[[ $rc == 5 && "$(live)" == "$ROOT/current/site" ]] || fail "1: follow без сборок rc=$rc live=$(live)"
grep -qx 'site-live=fallback' "$T/o" || fail "1: нет site-live=fallback"

# 2. годная сборка под текущий код, ожидается none: выложена, перечень у root, status match=yes
L1="$P1 blog/pervaya.md
$P2 blog/vtoraya.md
"
N1=$(mkbuild "$A" "$L1"); H1=${N1#*-}
: > "$T/py.calls"
try site_live_set "$N1" none
[[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N1" ]] || { cat "$T/e"; fail "2: rc=$rc live=$(live)"; }
cmp -s "$STATE/site-live/lists/$H1.list" "$ROOT/site-builds/$N1/blog.list" || fail "2: перечень не скопирован root"
[[ "$(stat -c %a "$STATE/site-live/lists/$H1.list")" == 600 ]] || fail "2: права копии перечня"
grep -qx verify "$T/py.calls" || fail "2: новый перечень выложен без решения по файлам"
grep -qx "M $P1 blog/pervaya.md" "$T/py.in" && ! grep -q '^D ' "$T/py.in" || fail "2: вход сверки: $(cat "$T/py.in")"
try site_live_status; grep -qx match=yes "$T/o" && grep -qx "blog=$H1" "$T/o" || fail "2: status $(cat "$T/o")"
[[ -z "$(find "$STATE/site-live/lists" -name '.*')" ]] || fail "2: временный файл перечня остался"

# 3. ожидался другой выложенный блог: код 5, ничего не меняется
L2="$P1 blog/pervaya.md
"
N2=$(mkbuild "$A" "$L2"); H2=${N2#*-}
try site_live_set "$N2" none
[[ $rc == 5 && "$(live)" == "$ROOT/site-builds/$N1" && ! -e "$STATE/site-live/lists/$H2.list" ]] || fail "3: rc=$rc live=$(live)"

# 4. решение по файлам не сошлось (python 4): код 4, ничего не меняется, временных файлов нет
PYRC=4; try site_live_set "$N2" "$H1"; PYRC=0
[[ $rc == 4 && "$(live)" == "$ROOT/site-builds/$N1" && ! -e "$STATE/site-live/lists/$H2.list" ]] || fail "4: rc=$rc live=$(live)"
[[ -z "$(find "$STATE/site-live/lists" -name '.*')" ]] || fail "4: временный файл перечня остался"
grep -qx "D $P2 blog/vtoraya.md" "$T/py.in" && grep -qx "M $P1 blog/pervaya.md" "$T/py.in" || fail "4: вход сверки: $(cat "$T/py.in")"
# 4б. любой другой код python: отказ (1), не выкладка
PYRC=1; try site_live_set "$N2" "$H1"; PYRC=0
[[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$N1" ]] || fail "4б: rc=$rc"
# 4в. сверка прошла: выложена
try site_live_set "$N2" "$H1"
[[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N2" ]] || { cat "$T/e"; fail "4в: rc=$rc"; }

# 5. сборка под другой код: код 6
NB=$(mkbuild "$B" "$L2")
try site_live_set "$NB" "$H2"
[[ $rc == 6 && "$(live)" == "$ROOT/site-builds/$N2" ]] || fail "5: rc=$rc"

# 6. тот же перечень под новый код: решение по файлам не нужно (выложенные файлы выходят без нового решения)
cur_to "$B"; : > "$T/py.calls"
try site_live_set "$NB" "$H2"
[[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$NB" && ! -s "$T/py.calls" ]] || fail "6: rc=$rc calls=$(cat "$T/py.calls")"

# 7. негодные сборки отвергаются до любых изменений
bad_case() {  # bad_case ОПИСАНИЕ ИМЯ
  try site_live_set "$2" "$H2"
  [[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$NB" ]] || fail "7 ($1): rc=$rc live=$(live)"
}
L3="$P3 blog/tretya.md
"
N=$(mkbuild "$B" "$L3"); ln -s /etc/passwd "$ROOT/site-builds/$N/blog/x"; bad_case "симлинк внутри" "$N"
N=$(mkbuild "$B" "$L3"); echo "$B" > "$ROOT/site-builds/$N/version.txt"; bad_case "version.txt" "$N"
N=$(mkbuild "$B" "$L3"); rm "$ROOT/site-builds/$N/404.html"; bad_case "нет 404.html" "$N"
N=$(mkbuild "$B" "$L3"); printf 'code=%s\nblog=%s\n' "$A" "${N#*-}" > "$ROOT/site-builds/$N/site-version.txt"; bad_case "site-version чужой код" "$N"
N=$(mkbuild "$B" "$L3"); echo "$P1 blog/lishnyaya.md" >> "$ROOT/site-builds/$N/blog.list"; bad_case "перечень не совпал с именем" "$N"
N=$(mkbuild "$B" "$P2 blog/b.md
$P1 blog/a.md
"); bad_case "перечень не по порядку" "$N"
N=$(mkbuild "$B" "$P1 blog/a.md
$P2 blog/a.md
"); bad_case "повтор пути" "$N"
N=$(mkbuild "$B" "$P1 blog/../etc.md
"); bad_case "путь не статьи" "$N"
N=$(mkbuild "$B" "$P1 blog/A.md
"); bad_case "заглавные в пути" "$N"
N=$(mkbuild "$B" "$P1 blog/a.md"); bad_case "нет перевода строки" "$N"
mkdir -p "$T/elsewhere"; N=$B-$(printf 'f%.0s' {1..40}); ln -s "$T/elsewhere" "$ROOT/site-builds/$N"; bad_case "сборка симлинком" "$N"
try site_live_set "../$NB" "$H2"; [[ $rc == 1 ]] || fail "7: имя с путем принято"
try site_live_set "$NB" "zz"; [[ $rc == 1 ]] || fail "7: ожидаемый не sha1 принят"

# 8. follow после переключения релиза: сборка под текущий код с копией перечня у root, самая новая
cur_to "$A"
touch -d '2026-12-01' "$ROOT/site-builds/$N1"; touch -d '2026-12-02' "$ROOT/site-builds/$N2"
try site_live_follow
[[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N2" ]] || fail "8: rc=$rc live=$(live)"
# 8б. сборка под код без копии перечня у root (сервер ее не проверял) не берется
cur_to "$B"; rm -f "$STATE/site-live/lists/$H2.list"
try site_live_follow
[[ $rc == 5 && "$(live)" == "$ROOT/current/site" ]] || fail "8б: rc=$rc live=$(live)"
# 8в. сборка уже под текущий код: ничего не меняется
cur_to "$A"; try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N1" ]] || fail "8в: rc=$rc live=$(live)"
try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N1" ]] || fail "8в: повтор rc=$rc"
# 8г. релиза нет: сайт релиза (Caddy отвечает 503), код 5
rm -f "$ROOT/current"; try site_live_follow
[[ $rc == 5 && "$(live)" == "$ROOT/current/site" ]] || fail "8г: rc=$rc"
cur_to "$A"

# 9. site-live не симлинк: отказ, каталог не трогается
rm -f "$ROOT/site-live"; mkdir "$ROOT/site-live"
try site_live_follow; [[ $rc == 1 && -d "$ROOT/site-live" && ! -L "$ROOT/site-live" ]] || fail "9: rc=$rc"
rmdir "$ROOT/site-live"; try site_live_follow; [[ $rc == 0 ]] || fail "9: rc=$rc"
try site_live_status; grep -qx "site-live=$N1" "$T/o" || fail "9: status $(cat "$T/o")"

# 10. site-blog-decide: вход строго «blob путь», в python только пути статей, выложенный перечень из копии root
sl_work=""
printf '%s blog/pervaya.md\n%s README.md\n%s blog/sub/x.md\n%s .github/workflows/check.yml\n%s blog/s probelom.md\n' "$P1" "$P2" "$P2" "$P2" "$P3" > "$T/head"
try site_blog_decide < "$T/head"
[[ $rc == 0 ]] || { cat "$T/e"; fail "10: rc=$rc"; }
[[ "$(head -n1 "$T/o")" == "live=$H1" && "$(sed -n 2p "$T/o")" == '{"held":[],"schema":1}' && $(wc -l < "$T/o") == 2 ]] || fail "10: вывод $(cat "$T/o")"
[[ "$(grep '^H ' "$T/py.in")" == "H $P1 blog/pervaya.md" ]] || fail "10: в python ушло $(cat "$T/py.in")"
[[ "$(grep -c '^D ' "$T/py.in")" == 2 ]] || fail "10: выложенный перечень не передан"
for bad in "zz blog/a.md" "$P1" "$P1 " "$(printf '%s blog/a\tb.md' "$P1")"; do
  printf '%s\n' "$bad" > "$T/head"; try site_blog_decide < "$T/head"
  [[ $rc == 1 ]] || fail "10: принята строка «$bad»"
done
printf '%s blog/a.md' "$P1" > "$T/head"; try site_blog_decide < "$T/head"; [[ $rc == 1 ]] || fail "10: последняя строка без перевода строки принята"
: > "$T/head"; try site_blog_decide < "$T/head"; [[ $rc == 0 ]] || fail "10: пустая вершина не принята"
site_py() { echo "Traceback" > "$sl_work/out"; printf 0; }
printf '%s blog/a.md\n' "$P1" > "$T/head"; try site_blog_decide < "$T/head"; [[ $rc == 1 && ! -s "$T/o" ]] || fail "10: вывод не JSON принят"

echo "echo-ctl site-live: все проверки прошли"
