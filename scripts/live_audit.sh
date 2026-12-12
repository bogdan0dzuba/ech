#!/usr/bin/env bash
# Живой прогон бесплатного аудита на нескольких публичных сайтах (Issue 264, решение 59). Только чтение чужих сайтов:
# сервер сам делает несколько обычных GET страниц сайта; здесь только POST создания отчета и GET готовности.
# Без контактов, без /lead, без PDF. Сайты идут по одному с паузой. Ключ отчета (доступ к нему) в журнал не печатается.
# Использование: scripts/live_audit.sh URL...   (API_URL переопределяет адрес API)
set -uo pipefail
API=${API_URL:-https://api.echo-ai.tech}
ORIGIN=${AUDIT_ORIGIN:-https://echo-ai.tech}
MAX_WAIT=${MAX_WAIT:-150}
(( $# >= 1 && $# <= 3 )) || { echo "нужно от 1 до 3 адресов" >&2; exit 2; }
echo '| Сайт | Итог | Время, с | site_status | Подробности |'
echo '|---|---|---|---|---|'
fails=0
for url in "$@"; do
  [[ "$url" =~ ^https://[A-Za-z0-9.-]+/?$ ]] || { echo "| $url | отклонен скриптом | | | нужен адрес https://домен |"; fails=$((fails + 1)); continue; }
  start=$(date +%s)
  resp=$(curl -sS -m 30 -w '\n%{http_code}' -X POST -H "Origin: $ORIGIN" -H 'Content-Type: application/json' \
    -d "$(jq -cn --arg u "$url" '{url:$u}')" "$API/public/audit" 2>/dev/null || true)
  code=${resp##*$'\n'}; json=${resp%$'\n'*}
  if [[ "$code" != 200 && "$code" != 202 ]]; then
    err=$(printf '%s' "$json" | jq -r '.error // "нет"' 2>/dev/null | head -c 40)
    echo "| $url | не создан | | | код $code, ошибка: ${err:-нет} |"; fails=$((fails + 1)); sleep 5; continue
  fi
  key=$(printf '%s' "$json" | jq -r '.key // empty' 2>/dev/null)
  status=$(printf '%s' "$json" | jq -r '.status // empty' 2>/dev/null)
  while [[ "$status" == queued || "$status" == running ]] && (( $(date +%s) - start < MAX_WAIT )); do
    sleep 3
    json=$(curl -sS -m 30 -H "Origin: $ORIGIN" "$API/public/audit/$key" 2>/dev/null || true)
    status=$(printf '%s' "$json" | jq -r '.status // empty' 2>/dev/null)
  done
  took=$(( $(date +%s) - start ))
  site=$(printf '%s' "$json" | jq -r '.site_status // "нет"' 2>/dev/null | head -c 30)
  if [[ "$status" == "done" ]]; then
    det=$(printf '%s' "$json" | jq -r '[ "проверок: \((.preview // {} | if type=="object" then (.checks // [] | length) else 0 end))", "страниц: \((.pages // [] | length))", "замок: \(.locked)" ] | join(", ")' 2>/dev/null | head -c 120)
    echo "| $url | готово | $took | $site | $det |"
  else
    ec=$(printf '%s' "$json" | jq -r '.error.code // "нет"' 2>/dev/null | head -c 30)
    echo "| $url | не готово (${status:-нет ответа}) | $took | $site | код ошибки: $ec |"; fails=$((fails + 1))
  fi
  sleep 10
done
echo
echo "не удалось: $fails"
(( fails == 0 ))
