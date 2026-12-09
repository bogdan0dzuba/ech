#!/usr/bin/env bash
# Проверка ExecStart из echo-api.service: версия берется из ссылки current, окружение python по хэшу requirements.lock.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
cmd=$(sed -n "s/^ExecStart=\/bin\/sh -c '\(.*\)'\$/\1/p" "$here/echo-api.service")
[[ -n "$cmd" ]] || fail "не нашли ExecStart с sh -c"
sha=$(printf 'c%.0s' {1..40})
mkdir -p "$T/releases/$sha/api"; printf 'pkg==1 \\\n    --hash=sha256:%064d\n' 0 > "$T/releases/$sha/api/requirements.lock"
ln -s "$T/releases/$sha" "$T/current"
vid=$(sha256sum "$T/releases/$sha/api/requirements.lock" | cut -c1-40)
mkdir -p "$T/venvs/$vid/bin"; printf '#!/bin/sh\necho "version=$ECHO_VERSION args=$*"\n' > "$T/venvs/$vid/bin/python"; chmod +x "$T/venvs/$vid/bin/python"
out=$(sh -c "${cmd//\/opt\/echo/$T}")
[[ "$out" == "version=$sha args=-m echo_api" ]] || fail "неожиданный запуск: $out"
# другое окружение (другой lock) не подхватывается
printf 'other==2\n' >> "$T/releases/$sha/api/requirements.lock"
sh -c "${cmd//\/opt\/echo/$T}" >/dev/null 2>&1 && fail "запустилось окружение от другого requirements.lock" || true
echo "echo-api.service: ExecStart проверен"
