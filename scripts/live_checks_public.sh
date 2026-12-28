#!/usr/bin/env bash
# Живые проверки кабинета без входа владельца (docs/LIVE-CHECKS-CABINET.md, Issue 264). Только чтение и запросы без сессии:
# ничего не создает, секретов не использует, пробы идут на открытые адреса по HTTPS. Итог: таблица «пункт, результат».
# Результаты: прошло / не прошло / нет данных. Код выхода 1, если есть «не прошло».
set -uo pipefail
API=${API_URL:-https://api.echo-ai.tech}
APP=${APP_URL:-https://app.echo-ai.tech}
SITE=${SITE_URL:-https://echo-ai.tech}
fails=0
row() { printf '| %s | %s | %s |\n' "$1" "$2" "$3"; [[ "$2" == "не прошло" ]] && fails=$((fails + 1)); return 0; }
code() { curl -sS -m 20 -o /dev/null -w '%{http_code}' "$@" 2>/dev/null || true; }  # при обрыве curl сам печатает 000
hdrs() { curl -sS -m 20 -D - -o /dev/null "$@" 2>/dev/null | tr -d '\r'; }
body() { curl -sS -m 20 "$@" 2>/dev/null; }

echo '| Пункт | Результат | Подробности |'
echo '|---|---|---|'

# 0.1 /health с версией релиза (версия принимается только как 40 знаков hex: произвольное тело в сводку не попадает)
h=$(body "$API/health" | head -c 2000)
ver=$(printf '%s' "$h" | sed -n 's/.*"version" *: *"\([0-9a-f]\{40\}\)".*/\1/p')
site_ver=$(body "$SITE/version.txt" | head -c 200 | tr -d '[:space:]')
[[ "$site_ver" =~ ^[0-9a-f]{40}$ ]] || site_ver=""
if printf '%s' "$h" | grep -Eq '"status" *: *"ok"' && [[ -n "$ver" && "$ver" == "$site_ver" ]]; then
  row "0.1 /health и версия релиза" "прошло" "status ok, версия API совпадает с сайтом: ${ver:0:7}"
else va=${ver:0:7}; vs=${site_ver:0:7}; row "0.1 /health и версия релиза" "не прошло" "api=${va:-нет} сайт=${vs:-нет}"; fi

# кабинет: код текущей страницы отдается как код, а адреса, которого нет ни в одном релизе, нет (404), а не разметка с кодом 200
js=$(body "$APP/" | grep -o '/assets/index-[A-Za-z0-9_-]*\.js' | sed -n 1p)
now=$(curl -sS -m 20 -o /dev/null -w '%{http_code} %{content_type}' "$APP${js:-/assets/}" 2>/dev/null || true)
gone=$(code "$APP/assets/index-live-check-none.js")
if [[ -n "$js" && "$now" == "200 "*javascript* && "$gone" == 404 ]]; then row "0.2 файлы кабинета" "прошло" "код страницы 200, несуществующий адрес 404"
else row "0.2 файлы кабинета" "не прошло" "код страницы: ${now:-нет}, несуществующий адрес: ${gone:-нет}"; fi

# политика содержимого страниц (Issue #637, docs/PAGE-POLICY.md): заголовок разрешает встроенный код отданной страницы
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
for page in "$SITE/" "$SITE/demo/" "$APP/"; do
  : > "$tmp/head"; : > "$tmp/page"
  curl -sS -m 20 -D "$tmp/head" -o "$tmp/page" "$page" 2>/dev/null || true
  got=$(node "$(dirname "$0")/live_page_policy.mjs" "$tmp/head" "$tmp/page" 2>/dev/null) || got="не прошло|проверка не запустилась"
  row "политика страниц ${page#https://}" "${got%%|*}" "${got#*|}"
done

# API не отвечает: дальше каждый запрос ждал бы до предела (Caddy держит его 30 секунд), и задание обрывалось бы без итога
if [[ -z "$h" ]]; then row "остальные проверки" "нет данных" "API не ответил, проверки пропущены"; exit 1; fi

# 1.1 без сессии данные не отдаются (кабинет и админка): только 401/403 и пустые тела
for path in /api/me /api/articles /api/brief /api/admin/clients /api/admin/admins /api/admin/audit /api/admin/finance /api/admin/finance/clients /api/admin/finance/reconciliation /api/publishing /api/access-link; do
  c=$(code "$API$path"); b=$(body "$API$path" | head -c 300)
  if [[ "$c" == 401 || "$c" == 403 ]]; then
    if printf '%s' "$b" | grep -Eqi '@|token|secret|password|login"'; then row "1.x $path без сессии" "не прошло" "код $c, в теле похоже на данные"
    else row "1.x $path без сессии" "прошло" "код $c"; fi
  elif [[ "$c" == 404 ]]; then row "1.x $path без сессии" "не прошло" "маршрута нет (404): список путей устарел или маршрут пропал"
  else row "1.x $path без сессии" "не прошло" "код $c, ожидалось 401 или 403"; fi
done

# 1.5 чужой Origin на изменяющий запрос: только 403 (его отдает защита Origin до проверки входа; 401 означает, что защиты нет)
for path in /auth/logout /auth/yandex/start /api/admin/clients/1/publishing/pause /api/admin/finance/clients/1/payments; do
  c=$(code -X POST -H 'Origin: https://evil.example' -H 'Content-Type: application/json' "$API$path")
  if [[ "$c" == 403 ]]; then row "1.5 POST $path с чужим Origin" "прошло" "код 403"; else row "1.5 POST $path с чужим Origin" "не прошло" "код $c, ожидалось 403"; fi
done

# 4.1 CORS кабинета: чужой источник не получает разрешения, свой получает, cookie не отдаются JS
h=$(hdrs -X OPTIONS -H 'Origin: https://evil.example' -H 'Access-Control-Request-Method: GET' "$API/api/me")
if printf '%s' "$h" | grep -qi '^access-control-allow-origin: *\*\|^access-control-allow-origin: https://evil'; then row "4.1 CORS: чужой источник" "не прошло" "разрешение выдано"
else row "4.1 CORS: чужой источник" "прошло" "разрешения нет"; fi
h=$(hdrs -X OPTIONS -H "Origin: $APP" -H 'Access-Control-Request-Method: GET' "$API/api/me")
if printf '%s' "$h" | grep -qi "^access-control-allow-origin: $APP"; then row "4.1б CORS: кабинет" "прошло" "разрешен только $APP"; else row "4.1б CORS: кабинет" "не прошло" "нет разрешения для кабинета"; fi
h=$(hdrs "$API/api/me")
if printf '%s' "$h" | grep -qi '^set-cookie:'; then row "4.1в cookie без входа" "не прошло" "ответ без сессии ставит cookie"; else row "4.1в cookie без входа" "прошло" "cookie нет"; fi
printf '%s' "$h" | grep -qi '^cache-control:.*no-store' && row "4.1г Cache-Control API" "прошло" "no-store" || row "4.1г Cache-Control API" "не прошло" "заголовка no-store нет (его ставит защита на любой ответ /api/)"

# Способы входа без секретов: маршрут /auth/methods, код 200 и поля yandex и email
mc=$(code "$API/auth/methods"); m=$(body "$API/auth/methods" | head -c 400)
if [[ "$mc" == 200 ]] && printf '%s' "$m" | grep -q '"yandex"' && printf '%s' "$m" | grep -q '"email"'; then row "1.2 способы входа (публично)" "прошло" "код 200, поля yandex и email"
else row "1.2 способы входа (публично)" "не прошло" "код $mc, нужны код 200 и поля yandex и email"; fi

# Публичные страницы: справочник обновлений, заглушки
for u in "$SITE/obnovleniya/" "$SITE/" "$APP/"; do
  c=$(code "$u"); [[ "$c" == 200 ]] && row "страница $u" "прошло" "код 200" || row "страница $u" "не прошло" "код $c"
done
# Счетчик Метрики Echo AI в коде главной (PR 873): номер публичный. Номер сайт берет из vars.METRIKA_ID (по умолчанию 114964106,
# site/README.md): сменили переменную, обновите и номер здесь. Поиск без конвейера: grep -q при pipefail дает SIGPIPE и ложное «не прошло».
home=$(body "$SITE/" | head -c 300000)
if [[ -z "$home" ]]; then row "счетчик Метрики на главной" "нет данных" "главная не прочитана (см. строку про страницу $SITE/)"
elif grep -Fq 'ym(114964106,"init"' <<<"$home"; then row "счетчик Метрики на главной" "прошло" "ym(114964106,\"init\") в коде"
else row "счетчик Метрики на главной" "не прошло" "кода счетчика 114964106 на главной нет (проверить METRIKA_ID и выкат сайта)"; fi
# Страница клиента «дать доступы» (решение 1241): открывается без входа, запрещает встраивание и передачу своего адреса
# (правило в самой странице: заголовок Referrer-Policy Caddy заменяет общим); неизвестный секрет не подходит (410)
p=$(body "$API/access-link" | head -c 100000); h=$(hdrs "$API/access-link")
if grep -Fq 'name="referrer" content="no-referrer"' <<<"$p" && grep -qi "^content-security-policy:.*frame-ancestors 'none'" <<<"$h"; then row "страница /access-link" "прошло" "адрес дальше не передает, встраивание запрещено"
else row "страница /access-link" "не прошло" "код $(code "$API/access-link"), нет страницы, no-referrer или запрета встраивания"; fi
for path in status skip start telegram/code social/choose; do
  extra=',"provider":"yandex"'; [[ "$path" == status || "$path" == telegram/code ]] && extra=""; [[ "$path" == social/choose ]] && extra=',"channels":[]'
  c=$(code -X POST -H "Origin: $API" -H 'Content-Type: application/json' -d "{\"token\":\"$(printf '0%.0s' {1..43})\"$extra}" "$API/access-link/$path")
  [[ "$c" == 410 ]] && row "/access-link/$path с неизвестным секретом" "прошло" "код 410" || row "/access-link/$path с неизвестным секретом" "не прошло" "код $c, ожидалось 410"
done
c=$(code "$API/public/audit/nonexistent-key"); [[ "$c" == 404 || "$c" == 422 || "$c" == 400 ]] && row "/public/audit/<неизвестный ключ>" "прошло" "код $c" || row "/public/audit/<неизвестный ключ>" "не прошло" "код $c, ожидалось 404 или 422"
h=$(hdrs "$API/public/audit/nonexistent-key" -H 'Origin: https://evil.example')
printf '%s' "$h" | grep -qi '^access-control-allow-credentials: *true' && row "audit: credentials для чужого источника" "не прошло" "allow-credentials: true" || row "audit: credentials для чужого источника" "прошло" "нет"

echo
echo "не прошло: $fails"
(( fails == 0 ))
