#!/usr/bin/env bash
# Проверка deploy-switch на временном каталоге (без root и без сервера).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T/releases" "$T/run"
sed -e "s#^ROOT=/opt/echo#ROOT=$T#" -e "s#^LOGDIR=/var/log/echo#LOGDIR=$T/log#" \
    -e "s#install -d -m 0750 -o root -g root#install -d -m 0750#" \
    -e "s#^LOCKDIR=.*#LOCKDIR=$T/run#" -e "s#install -d -m 0700 -o root -g root#install -d -m 0700#" "$here/deploy-switch" > "$T/ds"
chmod +x "$T/ds"
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40}); C=$(printf 'c%.0s' {1..40})
for id in $A $B $C; do mkdir -p "$T/releases/$id/site"; echo "$id" > "$T/releases/$id/site/index.html"; done
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
cur() { basename "$(readlink "$T/current")"; }

"$T/ds" switch "$A" 2>/dev/null; [[ $(cur) == "$A" ]] || fail "switch A"
"$T/ds" switch "$A" 2>/dev/null; [[ $(cur) == "$A" ]] || fail "повтор switch A"
"$T/ds" switch "$B" 2>/dev/null; [[ $(cur) == "$B" ]] || fail "switch B"
[[ $(cat "$T/previous") == "$A" ]] || fail "previous = A"
"$T/ds" rollback 2>/dev/null; [[ $(cur) == "$A" ]] || fail "rollback -> A"
# неверные входные данные не меняют состояние
for bad in "../x" "${A:0:39}" "${A}0" "ZZ" ""; do
  if "$T/ds" switch "$bad" 2>/dev/null; then fail "принят плохой id: $bad"; fi
done
"$T/ds" switch 2>/dev/null && fail "switch без аргумента" || true
"$T/ds" nonsense 2>/dev/null && fail "неизвестная команда" || true
[[ $(cur) == "$A" ]] || fail "состояние изменилось после плохих входных данных"
# релиз-симлинк отвергается
ln -s "$T/releases/$B" "$T/releases/$(printf 'd%.0s' {1..40})"
"$T/ds" switch "$(printf 'd%.0s' {1..40})" 2>/dev/null && fail "принят симлинк-релиз" || true
# симлинк внутри релиза отвергается
F=$(printf 'f%.0s' {1..40}); mkdir -p "$T/releases/$F/site"; echo x > "$T/releases/$F/site/index.html"
ln -s /etc "$T/releases/$F/site/leak"
"$T/ds" switch "$F" 2>/dev/null && fail "принят релиз с симлинком" || true
# релиз без site/index.html отвергается
mkdir "$T/releases/$(printf 'e%.0s' {1..40})"
"$T/ds" switch "$(printf 'e%.0s' {1..40})" 2>/dev/null && fail "принят пустой релиз" || true
# первый выкат без предыдущего: rollback снимает current
rm -f "$T/current" "$T/previous"
"$T/ds" switch "$C" 2>/dev/null; "$T/ds" rollback 2>/dev/null
[[ ! -e "$T/current" ]] || fail "current должен сняться"
echo "deploy-switch: все проверки прошли"
