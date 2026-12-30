#!/usr/bin/env bash
# Состав архива ops (Issue #392): каждый файл, который root-apply.sh берет из каталога архива ($src), лежит в архиве pack-ops.sh.
# Без этой сверки новый файл в root-apply.sh (как было с deploy-switch) молча не доезжал бы до сервера: sysupdate и
# «Передать ops на сервер» собирают архив только из списка pack-ops.sh. Архив собирается во временном репозитории из рабочей копии ops.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/.." && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir "$T/r" && cp -a "$repo/ops" "$T/r/ops"
git -C "$T/r" init -q
git -C "$T/r" add ops
git -C "$T/r" -c user.name=t -c user.email=t@example.invalid commit -q -m t
(cd "$T/r" && ops/pack-ops.sh "$T/x.tar")
tar -tf "$T/x.tar" | sort > "$T/in-tar"
ra=$repo/ops/root-apply.sh
{
  grep -oE '"\$src/[A-Za-z0-9_./-]+"' "$ra" | tr -d '"' | sed 's#^\$src/##'
  sed -n 's/^for f in \(.*\); do \[\[ -f "\$src\/\$f".*$/\1/p' "$ra" | tr ' ' '\n'
  sed -n 's/^units=(\(.*\))$/\1/p' "$ra" | tr ' ' '\n' | sed 's#^#systemd/#'
} | grep -v '^$' | grep -vx 'systemd' | sort -u > "$T/needed"
[[ $(wc -l < "$T/needed") -ge 15 ]] || { echo "test-pack-ops: не разобрался список файлов root-apply.sh ($(wc -l < "$T/needed"))" >&2; cat "$T/needed" >&2; exit 1; }
fails=0
while IFS= read -r f; do
  [[ $f == BUILD ]] && { grep -qx 'ops/BUILD' "$T/in-tar" || { echo "ПРОВАЛ: в архиве нет ops/BUILD" >&2; fails=$((fails+1)); }; continue; }
  grep -qx "ops/$f" "$T/in-tar" || { echo "ПРОВАЛ: root-apply.sh берет $f из архива, а pack-ops.sh его не кладет" >&2; fails=$((fails+1)); }
done < "$T/needed"
grep -qx 'ops/deploy-switch' "$T/in-tar" || { echo "ПРОВАЛ: нет ops/deploy-switch" >&2; fails=$((fails+1)); }
(( fails == 0 )) || exit 1
echo "test-pack-ops: все $(wc -l < "$T/needed") файлов root-apply.sh есть в архиве"
