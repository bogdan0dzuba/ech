#!/usr/bin/env bash
# Проверка здоровья после выката. Использование: check-health.sh <sha релиза | none>
# none: ожидается, что сайт отвечает 503 (откат первого выката).
# Успех только при явном подтверждении: версия на сайте совпала с релизом.
set -Eeuo pipefail
BASE_URL=${BASE_URL:-https://echo-ai.tech}
RETRIES=${RETRIES:-18}     # первый запуск: Caddy выпускает сертификат
DELAY=${DELAY:-10}
want=${1:?нужен sha релиза или none}
[[ "$want" == none || "$want" =~ ^[0-9a-f]{40}$ ]] || { echo "неверный sha" >&2; exit 2; }

curl_s() { curl --fail --silent --show-error --max-time 15 --proto '=https,http' "$@"; }

for ((i = 1; i <= RETRIES; i++)); do
  if [[ "$want" == none ]]; then
    code=$(curl --silent --max-time 15 -o /dev/null -w '%{http_code}' "$BASE_URL/" || true)
    [[ "$code" == 503 ]] && { echo "ok: сайт без релиза отвечает 503"; exit 0; }
    echo "попытка $i/$RETRIES: код $code, ожидался 503"
  else
    got=$(curl_s "$BASE_URL/version.txt" 2>/dev/null | tr -d '[:space:]' || true)
    if [[ "$got" == "$want" ]]; then
      curl_s -o /dev/null "$BASE_URL/" || { echo "главная не открывается"; got=""; }
      if [[ -n "$got" ]]; then
        echo "ok: $BASE_URL отдает релиз $want"
        exit 0
      fi
    fi
    echo "попытка $i/$RETRIES: версия на сайте '${got:-нет ответа}', ожидалась $want"
  fi
  sleep "$DELAY"
done
echo "ОШИБКА: проверка здоровья не пройдена" >&2
exit 1
