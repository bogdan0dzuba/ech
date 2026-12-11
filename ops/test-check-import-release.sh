#!/usr/bin/env bash
# Проверка ops/check-import-release.sh: импорт отвергается для релиза не с вершины main.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
c=$here/check-import-release.sh
a=$(printf 'a%.0s' {1..40}); b=$(printf 'b%.0s' {1..40})
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
"$c" "$a" "$a" >/dev/null || fail "релиз с вершины main отвергнут"
"$c" "$a" "$b" >/dev/null 2>&1 && fail "релиз не с вершины main принят (откат или ветка)"
"$c" "" "$a" >/dev/null 2>&1 && fail "пустой релиз принят"
"$c" "abc" "abc" >/dev/null 2>&1 && fail "короткий sha принят"
"$c" "${a^^}" "${a^^}" >/dev/null 2>&1 && fail "sha в верхнем регистре принят"
"$c" "$a" "main" >/dev/null 2>&1 && fail "вершина не sha принята"
echo "check-import-release: все проверки прошли"
