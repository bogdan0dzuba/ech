#!/usr/bin/env bash
# B1 (проверка 1 из 2 по PR 132): снимок api релиза и проверка requirements.lock в echo-ctl. Нужен root (chown).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
die() { echo "die: $*" >&2; exit 1; }
# достаем функцию из боевого скрипта, чтобы тестировать именно ее
eval "$(sed -n '/^snapshot_api() {/,/^}/p' "$here/echo-ctl")"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
good_lock=$'# comment\nalembic==1.20.1 \\\n    --hash=sha256:'$(printf 'a%.0s' {1..64})$' \\\n    --hash=sha256:'$(printf 'b%.0s' {1..64})$'\n    # via x\npsycopg[binary]==3.3.10 \\\n    --hash=sha256:'$(printf 'c%.0s' {1..64})$'\n'
mk() {  # mk NAME LOCKTEXT: каталог api с минимальным составом
  local d=$T/$1; mkdir -p "$d/echo_api" "$d/migrations" "$d/wheelhouse"; : > "$d/echo_api/__init__.py"; : > "$d/alembic.ini"
  : > "$d/wheelhouse/x-1-py3-none-any.whl"; printf '%s' "$2" > "$d/requirements.lock"
}
ok()  { (snapshot_api "$T/$1" "$T/out-$1") >/dev/null 2>"$T/err" || { cat "$T/err" >&2; fail "$2"; }; }
bad() { (snapshot_api "$T/$1" "$T/out-$1") >/dev/null 2>&1 && fail "$2" || true; }
mk good "$good_lock";                          ok good "нормальный релиз отвергнут"
[[ "$(stat -c %U "$T/out-good/requirements.lock")" == root ]] || fail "снимок не принадлежит root"
mk nobin "$good_lock"$'--no-binary :all:\n';   bad nobin "строка --no-binary принята"
mk idx "$good_lock"$'--index-url http://x\n';  bad idx "строка --index-url принята"
mk path "$good_lock"$'-r /etc/echo/backup.env\n'; bad path "строка -r принята"
mk url "$good_lock"$'evil @ http://x/y.whl \\\n';  bad url "прямая ссылка принята"
mk nohash "alembic==1.0 \\"$'\n';              bad nohash "lock без хэшей принят"
mk sdist "$good_lock";   : > "$T/sdist/wheelhouse/evil-1.tar.gz"; bad sdist "sdist в wheelhouse принят"
mk subdir "$good_lock";  mkdir "$T/subdir/wheelhouse/d";           bad subdir "каталог в wheelhouse принят"
mk link "$good_lock";    ln -s /etc/echo "$T/link/echo_api/leak";  bad link "симлинк в api принят"
mk lockln "$good_lock";  rm "$T/lockln/requirements.lock"; ln -s /etc/hostname "$T/lockln/requirements.lock"; bad lockln "requirements.lock как симлинк принят"
mk fifo "$good_lock";    mkfifo "$T/fifo/echo_api/f";               bad fifo "fifo принят"
echo "echo-ctl snapshot: все проверки прошли"
