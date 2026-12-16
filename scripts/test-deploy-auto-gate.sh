#!/usr/bin/env bash
# Тест scripts/deploy-auto-gate.sh с поддельными gh и curl (без сети). Подделка gh отдает JSON сравнения из файла
# и применяет к нему выражение --jq настоящим jq, поэтому проверяется и разбор ответа.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
command -v jq >/dev/null || { echo "нужен jq" >&2; exit 1; }
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
mkdir -p "$W/bin"
cat > "$W/bin/gh" <<'GH'
#!/usr/bin/env bash
expr="." url=""
while [ $# -gt 0 ]; do
  case "$1" in
    --jq) expr=$2; shift 2 ;;
    api) url=$2; shift 2 ;;
    *) shift ;;
  esac
done
echo "$url" > "$STATE/gh.url"
[ -f "$STATE/compare" ] || { echo "HTTP 502" >&2; exit 1; }
jq -r "$expr" < "$STATE/compare"
GH
cat > "$W/bin/curl" <<'CURL'
#!/usr/bin/env bash
[ -f "$STATE/version" ] || { echo "curl: (7) нет соединения" >&2; exit 7; }
cat "$STATE/version"
CURL
chmod +x "$W/bin/gh" "$W/bin/curl"
export PATH="$W/bin:$PATH" STATE="$W/state" GITHUB_REPOSITORY=o/r GATE_DELAY=0
mkdir -p "$STATE"
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40})
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
cmpjson() { # статус, файлы через пробел
  local st=$1; shift; local files=""
  for f in "$@"; do files+="${files:+,}{\"filename\":\"$f\"}"; done
  printf '{"status":"%s","files":[%s]}' "$st" "$files" > "$STATE/compare"
}
# go=... из вывода и код возврата
run() {
  rm -f "$W/out"; set +e; GITHUB_OUTPUT="$W/out" "$here/deploy-auto-gate.sh" "$@" >/dev/null 2>&1; rc=$?; set -e
  go=""; if [ -f "$W/out" ]; then go=$(sed -n 's/^go=//p' "$W/out" | tail -1); fi
}

printf '%s\n' "$A" > "$STATE/version"
cmpjson ahead web/src/App.tsx app/echo_api/main.py; run "$B"
[ "$rc" = 0 ] && [ "$go" = true ] || fail "обычный коммит впереди релиза не выкатывается (rc=$rc go=$go)"
[ "$(cat "$STATE/gh.url")" = "repos/o/r/compare/${A}...${B}" ] || fail "сравнение не от текущего релиза к коммиту: $(cat "$STATE/gh.url")"

cmpjson ahead web/src/App.tsx app/migrations/versions/0067_x.py; run "$B"
[ "$rc" = 0 ] && [ "$go" = false ] || fail "миграция выкатывается без человека (rc=$rc go=$go)"
cmpjson ahead app/requirements.lock; run "$B"
[ "$rc" = 0 ] && [ "$go" = false ] || fail "смена зависимостей выкатывается без человека"
cmpjson ahead app/requirements.lock.bak; run "$B"
[ "$go" = true ] || fail "похожее имя файла приняли за зависимости"
cmpjson ahead docs/app/migrations/x.md; run "$B"
[ "$go" = true ] || fail "путь с migrations не в корне app/ остановил выкат"

cmpjson behind web/src/App.tsx; run "$B"
[ "$rc" = 0 ] && [ "$go" = false ] || fail "коммит старше релиза выкатывается"
printf '{"status":"identical","files":null}' > "$STATE/compare"; run "$B"
[ "$rc" = 0 ] && [ "$go" = false ] || fail "тот же коммит (identical, files null) выкатывается"
printf '%s\n' "$B" > "$STATE/version"; cmpjson ahead web/src/App.tsx; run "$B"
[ "$rc" = 0 ] && [ "$go" = false ] || fail "уже выкаченный коммит выкатывается повторно"
printf '%s\n' "$A" > "$STATE/version"

cmpjson diverged web/src/App.tsx; run "$B"
[ "$rc" = 1 ] && [ "$go" = false ] || fail "расходящаяся история не остановила (rc=$rc go=$go)"
many=(); for i in $(seq 1 300); do many+=("web/src/f$i.ts"); done; cmpjson ahead "${many[@]}"; run "$B"
[ "$rc" = 1 ] || fail "300 файлов (список мог обрезаться) не остановили"
many=(); for i in $(seq 1 299); do many+=("web/src/f$i.ts"); done; cmpjson ahead "${many[@]}"; run "$B"
[ "$rc" = 0 ] && [ "$go" = true ] || fail "299 файлов без миграций не выкатываются"
rm -f "$STATE/compare"; run "$B"
[ "$rc" = 1 ] && [ "$go" = false ] || fail "сбой API не остановил"
cmpjson ahead web/src/App.tsx
rm -f "$STATE/version"; run "$B"
[ "$rc" = 1 ] && [ "$go" = false ] || fail "нет версии на сайте, а решено"
printf '<html>ошибка</html>\n' > "$STATE/version"; run "$B"
[ "$rc" = 1 ] || fail "мусор вместо версии принят"
printf '%s\n' "$A" > "$STATE/version"
run "abc"; [ "$rc" = 1 ] || fail "короткий sha принят"
run "$(printf 'B%.0s' {1..40})"; [ "$rc" = 1 ] || fail "sha в верхнем регистре принят"
echo "deploy-auto-gate: все проверки прошли"
