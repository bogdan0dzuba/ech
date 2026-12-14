#!/usr/bin/env bash
# Живой прогон бесплатного аудита на нескольких публичных сайтах (Issue 264, решение 59). Только чтение чужих сайтов:
# сервер сам делает несколько обычных GET страниц сайта; здесь только POST создания отчета и GET готовности.
# Без контактов, без /lead, без PDF. Сайты идут по одному с паузой. Ключ отчета (доступ к нему) в журнал не печатается.
# Успех строки: status=done, site_status не unavailable, проверено страниц больше 0 и отчет свежий (checked_at не раньше начала
# прогона: повтор в течение 15 минут отдает прошлый отчет без обхода, это не доказательство).
# Использование: scripts/live_audit.sh URL...   (API_URL переопределяет адрес API)
set -uo pipefail
API=${API_URL:-https://api.echo-ai.tech}
ORIGIN=${AUDIT_ORIGIN:-https://echo-ai.tech}
MAX_WAIT=${MAX_WAIT:-150}
(( $# >= 1 && $# <= 3 )) || { echo "нужно от 1 до 3 адресов" >&2; exit 2; }
echo '| Сайт | Итог | Время, с | site_status | Подробности |'
echo '|---|---|---|---|---|'
fails=0
n=0
for url in "$@"; do
  n=$((n + 1))
  [[ "$url" =~ ^https://[A-Za-z0-9.-]+/?$ ]] || { echo "| адрес $n | отклонен скриптом | | | нужен адрес https://домен |"; fails=$((fails + 1)); continue; }
  (( n > 1 )) && sleep 10
  start=$(date +%s)
  resp=$(curl -sS -m 30 -w '\n%{http_code}' -X POST -H "Origin: $ORIGIN" -H 'Content-Type: application/json' \
    -d "$(jq -cn --arg u "$url" '{url:$u}')" "$API/public/audit" 2>/dev/null || true)
  code=${resp##*$'\n'}; json=${resp%$'\n'*}
  if [[ "$code" != 200 && "$code" != 202 ]]; then
    err=$(printf '%s' "$json" | jq -r '.error // "нет"' 2>/dev/null | tr -d '|<>&' | head -c 40)
    echo "| $url | не создан | | | код $code, ошибка: ${err:-нет} |"; fails=$((fails + 1)); continue
  fi
  key=$(printf '%s' "$json" | jq -r '.key // empty' 2>/dev/null)
  status=$(printf '%s' "$json" | jq -r '.status // empty' 2>/dev/null)
  while [[ "$status" == "queued" || "$status" == "running" ]] && (( $(date +%s) - start < MAX_WAIT )); do
    sleep 3
    json=$(curl -sS -m 30 -H "Origin: $ORIGIN" "$API/public/audit/$key" 2>/dev/null || true)
    status=$(printf '%s' "$json" | jq -r '.status // empty' 2>/dev/null)
  done
  took=$(( $(date +%s) - start ))
  site=$(printf '%s' "$json" | jq -r '.site_status // "нет"' 2>/dev/null | tr -d '|<>&' | head -c 60)
  if [[ "$status" != "done" ]]; then
    ec=$(printf '%s' "$json" | jq -r '.error.code // "нет"' 2>/dev/null | tr -d '|<>&' | head -c 60)
    echo "| $url | не готово (${status:-нет ответа}) | $took | $site | код ошибки: $ec |"; fails=$((fails + 1)); continue
  fi
  checks=$(printf '%s' "$json" | jq -r '.preview.totals.checks // "нет данных"' 2>/dev/null | tr -d '|<>&' | head -c 40)
  problems=$(printf '%s' "$json" | jq -r '.preview.totals.problems // "нет данных"' 2>/dev/null | tr -d '|<>&' | head -c 40)
  checked=$(printf '%s' "$json" | jq -r '.pages.checked // empty' 2>/dev/null | tr -d '|<>&' | head -c 40)
  total=$(printf '%s' "$json" | jq -r '.pages.total // "нет данных"' 2>/dev/null | tr -d '|<>&' | head -c 40)
  scope=$(printf '%s' "$json" | jq -r '.pages.scope // "нет"' 2>/dev/null | tr -d '|<>&' | head -c 20)
  stop=$(printf '%s' "$json" | jq -r '.pages.stop // "нет"' 2>/dev/null | tr -d '|<>&' | head -c 60)
  partial=$(printf '%s' "$json" | jq -c '.pages.partial // "нет"' 2>/dev/null | tr -d '|<>&' | head -c 80)
  at=$(printf '%s' "$json" | jq -r '.checked_at // empty' 2>/dev/null | tr -d '|<>&' | head -c 25)
  at_epoch=$(date -u -d "$at" +%s 2>/dev/null || echo 0)
  # Без контакта отчет закрытый: при scope=first_10 разобраны первые 10 страниц (checked=10), а total это сколько страниц проверено всего;
  # при scope=all (до 10 страниц) checked это проверено, total это найдено.
  if [[ "$scope" == "first_10" ]]; then pg="страниц проверено всего: $total (разбор первых 10)"; else pg="страниц проверено: ${checked:-нет данных} из найденных $total"; fi
  det="проверок: $checks, проблем: $problems, $pg, остановка: $stop, частично: $partial"
  if [[ "$site" == "unavailable" || -z "$checked" || "$checked" == 0 ]]; then
    echo "| $url | не подтверждено (нет обхода) | $took | $site | $det |"; fails=$((fails + 1))
  elif (( at_epoch < start - 5 )); then  # запас 5 с на расхождение часов
    echo "| $url | из кэша, не доказательство | $took | $site | отчет от $at; $det |"; fails=$((fails + 1))
  else
    echo "| $url | готово | $took | $site | $det |"
  fi
done
echo
echo "не подтверждено: $fails"
(( fails == 0 ))
