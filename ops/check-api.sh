#!/usr/bin/env bash
# Проверка API после выката. Использование: check-api.sh <sha релиза> <required: 0|1>
# required=1 (API уже работал до выката): успех только если /health отвечает 200 и version равна sha, иначе ошибка.
# required=0 (API еще не запускали, до миграций): ответ 200 с чужой версией это ошибка; отсутствие ответа допустимо.
set -Eeuo pipefail
API_URL=${API_URL:-https://api.echo-ai.tech}
RETRIES=${RETRIES:-12}
DELAY=${DELAY:-5}
want=${1:?нужен sha релиза}
required=${2:?нужен required 0 или 1}
[[ "$want" =~ ^[0-9a-f]{40}$ && "$required" =~ ^[01]$ ]] || { echo "неверные аргументы" >&2; exit 2; }
last=""
for ((i = 1; i <= RETRIES; i++)); do
  body=$(curl --silent --max-time 10 --proto '=https,http' -w '\n%{http_code}' "$API_URL/health" 2>/dev/null || true)
  code=${body##*$'\n'}; json=${body%$'\n'*}
  version=$(printf '%s' "$json" | sed -n 's/.*"version" *: *"\([0-9a-f]*\)".*/\1/p')
  if [[ "$code" == 200 && "$version" == "$want" ]]; then echo "ok: API отвечает версией $want"; exit 0; fi
  last="код ${code:-нет}, версия '${version:-нет}'"
  echo "попытка $i/$RETRIES: $last, ожидалась $want"
  if [[ "$required" == 0 && ! "$code" =~ ^200$ ]]; then echo "API еще не запущен (до миграций это нормально)"; exit 0; fi
  sleep "$DELAY"
done
echo "ОШИБКА: API не подтвердил версию $want ($last)" >&2
exit 1
