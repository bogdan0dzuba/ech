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
for f in current_release site_live_name site_live_hash site_deployed_hash site_deployed_set site_list_ok site_build_ok site_point site_locks site_live_follow \
         site_live_status site_deployed_lines site_blog_decide site_live_set site_live_gc; do
  eval "$(sed -n "/^$f() {/,/^}/p" "$here/echo-ctl")"
  [[ "$(type -t "$f")" == function ]] || fail "функция $f не найдена в echo-ctl"
done
site_locks() { exec 7>"$SITE_LOCK"; flock -w 5 7 || die "блокировка"; }
[[ "$SITE_BUILDS_OWNER" == echo-deploy ]] || fail "очистка не от имени echo-deploy"
SITE_BUILDS_OWNER=root   # в тесте нет пользователя echo-deploy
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
  if [[ "$1" == decide ]]; then echo '{"decisions":"abc","held":[],"schema":1,"tree":[]}' > "$sl_work/out"; fi
  printf '%s' "$PYRC"
}
# Вызов как в echo-ctl на сервере: `f || rc=$?`, поэтому errexit внутри функции выключен (подоболочка только ради die)
try() { rc=0; ( "$@" ) >"$T/o" 2>"$T/e" || rc=$?; }

# 1. ссылки нет: status none; статьи еще не выкладывались: follow ставит сайт релиза, код 0
cur_to "$A"
try site_live_status; grep -qx 'site-live=none' "$T/o" && grep -qx 'blog=none' "$T/o" || fail "1: $(cat "$T/o")"
try site_live_follow
[[ $rc == 0 && "$(live)" == "$ROOT/current/site" ]] || fail "1: follow без сборок rc=$rc live=$(live)"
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

# 8. follow после переключения релиза: только сборка «текущий код + выложенный перечень» (запись root), не самая новая
[[ "$(cat "$STATE/site-live/deployed")" == "$H2" ]] || fail "8: запись выложенного перечня $(cat "$STATE/site-live/deployed")"
cur_to "$A"
touch -d '2026-12-01' "$ROOT/site-builds/$N2"; touch -d '2026-12-30' "$ROOT/site-builds/$N1"   # N1 новее, но перечень не тот
try site_live_follow
[[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N2" ]] || fail "8: rc=$rc live=$(live)"
# 8а. (приемка «сломай», А1) сборки с выложенным перечнем под код отката нет: сайт релиза и код 5, а не старый перечень
mv "$ROOT/site-builds/$N2" "$T/n2.hidden"
cur_to "$B"; try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$NB" ]] || fail "8а: на B rc=$rc live=$(live)"
cur_to "$A"; try site_live_follow
[[ $rc == 5 && "$(live)" == "$ROOT/current/site" ]] || fail "8а: откат на A вернул $(live) rc=$rc"
grep -qx 'site-live=fallback' "$T/o" || fail "8а: вывод $(cat "$T/o")"
try site_live_status
grep -qx "blog=$H2" "$T/o" && grep -qx match=no "$T/o" || fail "8а: status $(cat "$T/o")"
mv "$T/n2.hidden" "$ROOT/site-builds/$N2"
# 8б. сборка с выложенным перечнем, но без копии перечня у root (сервер ее не проверял): не берется
cur_to "$B"; mv "$STATE/site-live/lists/$H2.list" "$T/h2.hidden"
try site_live_follow
[[ $rc == 5 && "$(live)" == "$ROOT/current/site" ]] || fail "8б: rc=$rc live=$(live)"
mv "$T/h2.hidden" "$STATE/site-live/lists/$H2.list"
# 8в. сборка уже под текущий код: ничего не меняется
try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$NB" ]] || fail "8в: rc=$rc live=$(live)"
try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$NB" ]] || fail "8в: повтор rc=$rc"
# 8г. релиза нет: сайт релиза (Caddy отвечает 503), код 5
rm -f "$ROOT/current"; try site_live_follow
[[ $rc == 5 && "$(live)" == "$ROOT/current/site" ]] || fail "8г: rc=$rc"
cur_to "$A"

# 9. site-live не симлинк: отказ, каталог не трогается
rm -f "$ROOT/site-live"; mkdir "$ROOT/site-live"
try site_live_follow; [[ $rc == 1 && -d "$ROOT/site-live" && ! -L "$ROOT/site-live" ]] || fail "9: rc=$rc"
rmdir "$ROOT/site-live"; try site_live_follow; [[ $rc == 0 ]] || fail "9: rc=$rc"
try site_live_status; grep -qx "site-live=$N2" "$T/o" && grep -qx match=yes "$T/o" || fail "9: status $(cat "$T/o")"

# 10. site-blog-decide: вход строго «blob путь», в python только пути статей, выложенный перечень из копии root
sl_work=""
printf '%s blog/pervaya.md\n%s README.md\n%s blog/sub/x.md\n%s .github/workflows/check.yml\n%s blog/s probelom.md\n' "$P1" "$P2" "$P2" "$P2" "$P3" > "$T/head"
try site_blog_decide < "$T/head"
[[ $rc == 0 ]] || { cat "$T/e"; fail "10: rc=$rc"; }
[[ "$(head -n1 "$T/o")" == "live=$H2" && "$(sed -n 2p "$T/o")" == '{"decisions":"abc","held":[],"schema":1,"tree":[]}' && $(wc -l < "$T/o") == 2 ]] || fail "10: вывод $(cat "$T/o")"
[[ "$(grep '^H ' "$T/py.in")" == "H $P1 blog/pervaya.md" ]] || fail "10: в python ушло $(cat "$T/py.in")"
[[ "$(grep '^D ' "$T/py.in")" == "D $P1 blog/pervaya.md" ]] || fail "10: выложенный перечень не передан: $(cat "$T/py.in")"
for bad in "zz blog/a.md" "$P1" "$P1 " "$(printf '%s blog/a\tb.md' "$P1")"; do
  printf '%s\n' "$bad" > "$T/head"; try site_blog_decide < "$T/head"
  [[ $rc == 1 ]] || fail "10: принята строка «$bad»"
done
printf '%s blog/a.md' "$P1" > "$T/head"; try site_blog_decide < "$T/head"; [[ $rc == 1 ]] || fail "10: последняя строка без перевода строки принята"
: > "$T/head"; try site_blog_decide < "$T/head"; [[ $rc == 0 ]] || fail "10: пустая вершина не принята"
# Реальный вывод отсортирован по ключам, schema не последняя. Неверная схема и JSON отклоняются.
for bad_json in '{"schema":2}' '{"schema":true}' '{"nested":{"schema":1}}' '{"schema":1' '[]'; do
  site_py() { printf '%s\n' "$bad_json" > "$sl_work/out"; printf 0; }
  try site_blog_decide < "$T/head"
  [[ $rc == 1 && ! -s "$T/o" ]] || fail "10: принят неверный ответ $bad_json"
done
site_py() { echo "Traceback" > "$sl_work/out"; printf 0; }
printf '%s blog/a.md\n' "$P1" > "$T/head"; try site_blog_decide < "$T/head"; [[ $rc == 1 && ! -s "$T/o" ]] || fail "10: вывод не JSON принят"
site_py() {
  cp "$sl_work/in" "$T/py.in"; echo "$1" >> "$T/py.calls"
  if [[ "$1" == decide ]]; then echo '{"decisions":"abc","held":[],"schema":1,"tree":[]}' > "$sl_work/out"; fi
  printf '%s' "$PYRC"
}
# 10а. копии выложенного перечня у root нет: решение не считается (иначе все выложенное сочлось бы новым)
mv "$STATE/site-live/lists/$H2.list" "$T/h2.hidden"
printf '%s blog/pervaya.md\n' "$P1" > "$T/head"; try site_blog_decide < "$T/head"
[[ $rc == 1 ]] || fail "10а: решение без копии выложенного перечня rc=$rc"
mv "$T/h2.hidden" "$STATE/site-live/lists/$H2.list"

# 11. (приемка «сломай», А2) сбой замены ссылки или записи у root: отказ с кодом 1, не «выложено»
mkdir -p "$T/bin-all" "$T/bin-link"
printf '#!/bin/sh\necho "mv: EIO" >&2; exit 1\n' > "$T/bin-all/mv"
printf '#!/bin/sh\nfor a; do last=$a; done\ncase "$last" in */site-live) echo "mv: EIO" >&2; exit 1;; esac\nexec /bin/mv "$@"\n' > "$T/bin-link/mv"
chmod +x "$T/bin-all/mv" "$T/bin-link/mv"
cur_to "$B"; try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$NB" ]] || fail "11: подготовка rc=$rc"
cur_to "$A"; PATH="$T/bin-link:$PATH" try site_live_follow
[[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$NB" ]] || fail "11: follow при сбое mv rc=$rc live=$(live)"
! grep -q '^site-live=' "$T/o" || fail "11: follow напечатал $(cat "$T/o")"
[[ -z "$(find "$ROOT" -maxdepth 1 -name '.site-live.*')" ]] || fail "11: временная ссылка осталась"
try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N2" ]] || fail "11: follow после сбоя rc=$rc"
# новый перечень: копия перечня у root не сохранилась -> отказ, запись и ссылка прежние
L4="$P2 blog/vtoraya.md
"
N4=$(mkbuild "$A" "$L4"); H4=${N4#*-}
PATH="$T/bin-all:$PATH" try site_live_set "$N4" "$H2"
[[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$N2" && "$(cat "$STATE/site-live/deployed")" == "$H2" && ! -e "$STATE/site-live/lists/$H4.list" ]] \
  || fail "11: set при сбое копии rc=$rc live=$(live)"
! grep -q '^site-live=' "$T/o" || fail "11: set напечатал $(cat "$T/o")"
# ссылка не заменилась: отказ; запись уже новая, поэтому follow доводит ссылку до решенного перечня
PATH="$T/bin-link:$PATH" try site_live_set "$N4" "$H2"
[[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$N2" && "$(cat "$STATE/site-live/deployed")" == "$H4" ]] || fail "11: set при сбое ссылки rc=$rc"
! grep -q '^site-live=' "$T/o" || fail "11: set напечатал $(cat "$T/o")"
try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N4" ]] || fail "11: follow не довел ссылку rc=$rc"
try site_live_set "$N2" "$H2"; [[ $rc == 5 ]] || fail "11: ожидание старого перечня принято rc=$rc"

# 12. записи еще нет (выкладка до нее): follow закрепляет перечень по ссылке; испорченная запись: отказ везде
rm -f "$STATE/site-live/deployed"
try site_live_follow; [[ $rc == 0 && "$(cat "$STATE/site-live/deployed")" == "$H4" ]] || fail "12: rc=$rc запись $(cat "$STATE/site-live/deployed" 2>&1)"
echo zz > "$STATE/site-live/deployed"
try site_live_follow; [[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$N4" ]] || fail "12: follow с испорченной записью rc=$rc"
try site_live_set "$N2" "$H4"; [[ $rc == 1 ]] || fail "12: set с испорченной записью rc=$rc"
try site_blog_decide < "$T/head"; [[ $rc == 1 ]] || fail "12: decide с испорченной записью rc=$rc"
try site_live_status; grep -qx 'blog=bad' "$T/o" && grep -qx match=no "$T/o" || fail "12: status $(cat "$T/o")"
echo "$H4" > "$STATE/site-live/deployed"
# 12а. статьи еще не выкладывались (none): follow держит сайт релиза с кодом 0
echo none > "$STATE/site-live/deployed"; cur_to "$B"
try site_live_follow; [[ $rc == 0 && "$(live)" == "$ROOT/current/site" ]] || fail "12а: rc=$rc live=$(live)"

# 13. настоящий вызов: echo-ctl целиком (разбор аргументов, порядок блокировок, `|| rc=$?`) на копии с путями временного каталога
E=$T/echo-ctl
mkdir -p "$T/bin-real" "$T/log"
sed -e "s#^export LC_ALL=C PATH=#export LC_ALL=C PATH=$T/bin-real:#" -e "s#^ROOT=/opt/echo\$#ROOT=$ROOT#" \
    -e "s#^LOGDIR=/var/log/echo\$#LOGDIR=$T/log#" -e "s#^STATE=/var/lib/echo-ctl #STATE=$STATE #" -e "s#/run/echo#$T/run#g" \
    -e "s#^site_py() {#site_py_real() {#" -e "s#^SITE_BUILDS_OWNER=echo-deploy #SITE_BUILDS_OWNER=root #" "$here/echo-ctl" > "$E"
for want in "PATH=$T/bin-real:" "ROOT=$ROOT" "LOGDIR=$T/log" "STATE=$STATE " "site_py_real() {" "SITE_BUILDS_OWNER=root "; do
  grep -qF -- "$want" "$E" || fail "13: копия echo-ctl без «$want»"
done
# заглушка python в копии: перед первой функцией после site_py_real
cat > "$T/py-stub" <<STUB
site_py() {
  cp "\$sl_work/in" "$T/py.in"
  [[ "\$1" != decide ]] || echo '{"decisions":"abc","held":[],"schema":1,"tree":[]}' > "\$sl_work/out"
  printf '%s' "\${TEST_PYRC:-0}"
}
STUB
awk -v stub="$T/py-stub" '/^site_deployed_lines\(\) \{/ { while ((getline l < stub) > 0) print l } { print }' "$E" > "$E.new" && mv "$E.new" "$E"
grep -q "^site_py() {" "$E" || fail "13: заглушка python не вставлена"
chmod +x "$E"
echo "$H4" > "$STATE/site-live/deployed"; cur_to "$A"
rc=0; "$E" site-live-status > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 0 ]] && grep -qx "blog=$H4" "$T/o" && grep -qx "current=$A" "$T/o" || { cat "$T/e"; fail "13: status rc=$rc $(cat "$T/o")"; }
rc=0; "$E" site-live-follow > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N4" ]] || { cat "$T/e"; fail "13: follow rc=$rc"; }
rc=0; "$E" site-live-follow лишний > "$T/o" 2>"$T/e" || rc=$?; [[ $rc == 1 ]] || fail "13: лишний аргумент принят"
# А2 настоящим вызовом: сбой mv ссылки -> код 1 и без site-live=
cp "$T/bin-link/mv" "$T/bin-real/mv"
cur_to "$B"; rc=0; "$E" site-live-follow > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$N4" ]] && ! grep -q '^site-live=' "$T/o" || fail "13: follow при сбое mv rc=$rc $(cat "$T/o")"
rc=0; "$E" site-live-set "$N1" "$H4" > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 6 ]] || { cat "$T/e"; fail "13: set под чужой код rc=$rc"; }
N5=$(mkbuild "$B" "$L1"); H5=${N5#*-}
rc=0; "$E" site-live-set "$N5" "$H4" > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$N4" ]] && ! grep -q '^site-live=' "$T/o" || { cat "$T/e"; fail "13: set при сбое mv rc=$rc $(cat "$T/o")"; }
rm -f "$T/bin-real/mv"
rc=0; "$E" site-live-follow > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N5" ]] || { cat "$T/e"; fail "13: follow после сбоя rc=$rc live=$(live)"; }
rc=0; TEST_PYRC=4 "$E" site-live-set "$N2" "$H5" > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 6 ]] || fail "13: rc=$rc"
N6=$(mkbuild "$B" "$L2"); rc=0; TEST_PYRC=4 "$E" site-live-set "$N6" "$H5" > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 4 && "$(live)" == "$ROOT/site-builds/$N5" ]] || { cat "$T/e"; fail "13: set при отказе сверки rc=$rc"; }
grep -q "^M " "$T/py.in" && grep -q "^D " "$T/py.in" || fail "13: вход сверки $(cat "$T/py.in")"
rc=0; "$E" site-live-set "$N6" "$H5" > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 0 && "$(live)" == "$ROOT/site-builds/$N6" ]] && grep -qx "site-live=$N6" "$T/o" || { cat "$T/e"; fail "13: set rc=$rc"; }
printf '%s blog/pervaya.md\n' "$P1" > "$T/head"
rc=0; "$E" site-blog-decide < "$T/head" > "$T/o" 2>"$T/e" || rc=$?
[[ $rc == 0 && "$(head -n1 "$T/o")" == "live=$H2" ]] || { cat "$T/e"; fail "13: decide rc=$rc $(cat "$T/o")"; }

# 13а. сбой внутри сверки (нет копии выложенного перечня у root) не оставляет скрытую копию нового (Issue #993, Ж9)
N7=$(mkbuild "$B" "$L4"); H6=${N6#*-}
mv "$STATE/site-live/lists/$H6.list" "$T/saved.list"
rc=0; "$E" site-live-set "$N7" "$H6" > "$T/o" 2>"$T/e" || rc=$?
mv "$T/saved.list" "$STATE/site-live/lists/$H6.list"
[[ $rc == 1 && "$(live)" == "$ROOT/site-builds/$N6" ]] || { cat "$T/e"; fail "13а: rc=$rc live=$(live)"; }
[[ -z "$(find "$STATE/site-live/lists" -name '.*')" ]] || fail "13а: скрытая копия перечня осталась: $(ls -a "$STATE/site-live/lists")"

# 14. site-live-gc (приемка «сломай» PR 1001, Н1): под блокировкой выкладки остаются сборка по ссылке, 5 новых, новая под
# каждый релиз; исходники у оставшихся и у выложенного перечня; старые временные удаляются, свежие нет
G=$ROOT/site-builds; rm -rf "${G:?}"/*; mkdir -p "$G/blog"
gname() { printf '%s-%040d' "$1" "$2"; }
for i in 1 2 3 4 5 6 7 8; do mkdir "$G/$(gname "$A" "$i")"; touch -d "-$((20 - i)) min" "$G/$(gname "$A" "$i")"; : > "$G/blog/$(printf '%040d' "$i").tar"; done
mkdir "$G/$(gname "$B" 9)"; touch -d '-3 hours' "$G/$(gname "$B" 9)"; : > "$G/blog/$(printf '%040d' 9).tar"
: > "$G/blog/$(printf '%040d' 10).tar"; : > "$G/blog/$(printf '%040d' 11).tar"
mkdir "$G/old.tmp.abcdef" "$G/new.tmp.abcdef"; touch -d '-2 hours' "$G/old.tmp.abcdef"
# остаток прерванного удаления (сборка уже переименована в .gc.): старый убирается, свежий нет (хвост приемки PR 1006)
mkdir "$G/$(gname "$A" 20).gc.4242" "$G/$(gname "$A" 21).gc.4243"; touch -d '-2 hours' "$G/$(gname "$A" 20).gc.4242"
: > "$G/blog/x.tar.tmp.abcdef"; touch -d '-2 hours' "$G/blog/x.tar.tmp.abcdef"
ln -s /etc "$G/$(gname "$A" 12)"
: > "$STATE/site-live/lists/.$H6.999"; touch -d '-2 hours' "$STATE/site-live/lists/.$H6.999"
ln -sfn "$G/$(gname "$A" 1)" "$ROOT/site-live"; printf '%040d\n' 10 > "$STATE/site-live/deployed"
try site_live_gc
[[ $rc == 0 ]] || { cat "$T/e"; fail "14: rc=$rc"; }
for i in 1 4 5 6 7 8; do [[ -d "$G/$(gname "$A" "$i")" && -f "$G/blog/$(printf '%040d' "$i").tar" ]] || fail "14: удалена нужная сборка $i"; done
for i in 2 3; do [[ ! -e "$G/$(gname "$A" "$i")" && ! -e "$G/blog/$(printf '%040d' "$i").tar" ]] || fail "14: осталась старая сборка $i"; done
[[ -d "$G/$(gname "$B" 9)" && -f "$G/blog/$(printf '%040d' 9).tar" ]] || fail "14: удалена новая сборка релиза B"
[[ -f "$G/blog/$(printf '%040d' 10).tar" && ! -e "$G/blog/$(printf '%040d' 11).tar" ]] || fail "14: исходник выложенного перечня"
[[ ! -e "$G/old.tmp.abcdef" && -d "$G/new.tmp.abcdef" && ! -e "$G/blog/x.tar.tmp.abcdef" ]] || fail "14: временные"
[[ ! -e "$G/$(gname "$A" 20).gc.4242" && -d "$G/$(gname "$A" 21).gc.4243" ]] || fail "14: остаток .gc. (старый удален, свежий цел)"
[[ -L "$G/$(gname "$A" 12)" && -d /etc ]] || fail "14: симлинк под видом сборки"
[[ -z "$(find "$STATE/site-live/lists" -name '.*')" ]] || fail "14: старая скрытая копия перечня осталась"
grep -qx 'site-live-gc: удалено сборок 2, исходников 3, осталось сборок 7' "$T/o" || fail "14: вывод $(cat "$T/o")"
# ссылка не туда: отказ, ничего не удаляется
ln -sfn /tmp "$ROOT/site-live"; try site_live_gc; [[ $rc == 1 && -d "$G/$(gname "$A" 4)" ]] || fail "14: gc при чужой ссылке rc=$rc"
ln -sfn "$G/$(gname "$A" 1)" "$ROOT/site-live"
# блокировка выкладки занята: gc ждет и не считает, что оставить, пока идет выкладка
( exec 7>"$SITE_LOCK"; flock 7; sleep 8 ) & lp=$!; sleep 0.5
try site_live_gc; wait "$lp"
[[ $rc == 1 ]] || fail "14: gc без блокировки rc=$rc"
# испорченная запись выложенного перечня: отказ, ничего не удаляется (Н5 приемки «сломай» PR 1006)
cp "$STATE/site-live/deployed" "$T/dep.saved"; echo zz > "$STATE/site-live/deployed"
mkdir "$G/$(gname "$A" 13)"; touch -d '-5 hours' "$G/$(gname "$A" 13)"
try site_live_gc; [[ $rc == 1 && -d "$G/$(gname "$A" 13)" ]] || fail "14: gc с испорченной записью rc=$rc"
cp "$T/dep.saved" "$STATE/site-live/deployed"
# настоящий вызов: каждое удаление от имени владельца сборок (заглушка runuser пишет вызовы), сборка сначала
# переименовывается (С2 и Н3 приемки «сломай» PR 1006)
cat > "$T/bin-real/runuser" <<STUB
#!/usr/bin/env bash
echo "\$*" >> "$T/runuser.log"
[[ "\$1" == -u && "\$3" == -- ]] || exit 99
shift 3; exec "\$@"
STUB
chmod +x "$T/bin-real/runuser"; : > "$T/runuser.log"
: > "$G/blog/$(printf '%040d' 13).tar"; mkdir "$G/old2.tmp.abcdef"; touch -d '-2 hours' "$G/old2.tmp.abcdef"
: > "$G/blog/y.tar.tmp"; touch -d '-2 hours' "$G/blog/y.tar.tmp"
rc=0; "$E" site-live-gc > "$T/o" 2>"$T/e" || rc=$?
rm -f "$T/bin-real/runuser"
[[ $rc == 0 ]] && grep -q '^site-live-gc: удалено сборок 1, исходников 1' "$T/o" || { cat "$T/e"; fail "14: echo-ctl site-live-gc rc=$rc $(cat "$T/o")"; }
[[ ! -e "$G/$(gname "$A" 13)" && ! -e "$G/blog/$(printf '%040d' 13).tar" && ! -e "$G/old2.tmp.abcdef" && ! -e "$G/blog/y.tar.tmp" ]] \
  || fail "14: настоящий вызов не удалил"
grep -qx "\-u root -- mv -T -- $G/$(gname "$A" 13) $G/$(gname "$A" 13).gc.[0-9]*" "$T/runuser.log" \
  && grep -qx "\-u root -- rm -rf -- $G/$(gname "$A" 13).gc.[0-9]*" "$T/runuser.log" \
  && grep -qx "\-u root -- rm -f -- $G/blog/$(printf '%040d' 13).tar" "$T/runuser.log" \
  && grep -q "^-u root -- find $G -mindepth 1" "$T/runuser.log" \
  && grep -q "^-u root -- find $G/blog -maxdepth 1" "$T/runuser.log" || fail "14: удаление не через runuser: $(cat "$T/runuser.log")"
[[ -z "$(find "$G" -maxdepth 1 -name "$(gname "$A" 13).gc.*")" ]] || fail "14: остался переименованный каталог"
rc=0; "$E" site-live-gc лишний > "$T/o" 2>"$T/e" || rc=$?; [[ $rc == 1 ]] || fail "14: лишний аргумент принят"

# 15. site_py передает кругу решения чат оповещений и ключ токена бота (решение 1006 (4), Д1 приемки PR 1006), сверке нет;
# значения только в окружении процесса, не в аргументах
(
  eval "$(sed -n '/^schema_state() {/,/^}/p; /^schema_gate() {/,/^}/p; /^site_py() {/,/^}/p' "$here/echo-ctl")"
  eval "$(sed -n '/^load_token_env() {/,/^}/p' "$here/echo-ctl")"
  eval "$(grep -m1 '^die() {' "$here/echo-ctl")"   # как на сервере: «ОШИБКА» в журнал
  ETC=$T/etc; VENVS=$T/venvs; mkdir -p "$ETC" "$VENVS/v1/bin"; printf '#!/bin/sh\n' > "$VENVS/v1/bin/python"; chmod +x "$VENVS/v1/bin/python"
  K=$(printf 'k%.0s' {1..43})
  printf 'TOKEN_ENC_KEY=%s\n' "$K" > "$ETC/token.env"
  printf 'YANDEX_CLIENT_ID=x\nTELEGRAM_ALERT_CHAT_ID=-1001234567\n' > "$ETC/api.env"
  current_release() { echo "$A"; }; release_api() { echo "$T/api"; }; lock_id() { echo v1; }
  run_py_as_echo() {
    if [[ "$*" == *alembic* ]]; then echo '0095 (head)'; return 0; fi
    { echo "args=$*"; env | grep -E '^(TOKEN_ENC_KEY|TELEGRAM_ALERT_CHAT_ID)=' | sort || true; } > "$T/py.env"
  }
  sl_work=$T/slw; mkdir -p "$sl_work"; : > "$sl_work/in"
  rc=$(site_py decide); [[ "$rc" == 0 ]] || fail "15: decide rc=$rc"
  grep -qx "TOKEN_ENC_KEY=$K" "$T/py.env" && grep -qx 'TELEGRAM_ALERT_CHAT_ID=-1001234567' "$T/py.env" || fail "15: decide без окружения: $(cat "$T/py.env")"
  ! grep -q "$K" <<< "$(grep '^args=' "$T/py.env")" || fail "15: ключ в аргументах"
  rc=$(site_py verify); [[ "$rc" == 0 ]] || fail "15: verify rc=$rc"
  ! grep -qE '^(TOKEN_ENC_KEY|TELEGRAM_ALERT_CHAT_ID)=' "$T/py.env" || fail "15: сверке переданы ключи"
  [[ -z "${TOKEN_ENC_KEY:-}" && -z "${TELEGRAM_ALERT_CHAT_ID:-}" ]] || fail "15: ключи остались в окружении echo-ctl"
  # чат не того вида не передается; нет файлов: решение идет без оповещения
  printf 'TELEGRAM_ALERT_CHAT_ID=1; rm -rf /\n' > "$ETC/api.env"; rm -f "$ETC/token.env"
  rc=$(site_py decide); [[ "$rc" == 0 ]] && ! grep -qE '^(TOKEN_ENC_KEY|TELEGRAM_ALERT_CHAT_ID)=' "$T/py.env" || fail "15: чат не того вида передан"
  # испорченный token.env (хвост приемки PR 1006, Issue #993): решение идет без ключа, чат передается, запись в журнале,
  # строки «ОШИБКА» нет; ни одна строка файла (и верная) в окружение не попадает
  printf 'TELEGRAM_ALERT_CHAT_ID=-1001234567\n' > "$ETC/api.env"
  printf 'TOKEN_ENC_KEY=%s\nLEAK=1\n' "$K" > "$ETC/token.env"; : > "$LOG"
  rc=$(site_py decide); [[ "$rc" == 0 ]] || fail "15: испорченный token.env остановил решение rc=$rc"
  ! grep -qE '^TOKEN_ENC_KEY=' "$T/py.env" && grep -qx 'TELEGRAM_ALERT_CHAT_ID=-1001234567' "$T/py.env" || fail "15: испорченный token.env: $(cat "$T/py.env")"
  grep -q 'token.env не того вида, оповещение команде пропущено' "$LOG" && ! grep -q 'ОШИБКА' "$LOG" || fail "15: журнал: $(cat "$LOG")"
  printf 'TOKEN_ENC_KEY=%s\n' "$K" > "$ETC/token.env"
  rc=$(site_py decide); [[ "$rc" == 0 ]] && grep -qx "TOKEN_ENC_KEY=$K" "$T/py.env" || fail "15: верный token.env после испорченного"
) || exit 1

echo "echo-ctl site-live: все проверки прошли"
