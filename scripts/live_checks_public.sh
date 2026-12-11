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
code() { curl -sS -m 20 -o /dev/null -w '%{http_code}' "$@" 2>/dev/null || echo 000; }
hdrs() { curl -sS -m 20 -D - -o /dev/null "$@" 2>/dev/null | tr -d '\r'; }
body() { curl -sS -m 20 "$@" 2>/dev/null; }

echo '| Пункт | Результат | Подробности |'
echo '|---|---|---|'

# 0.1 /health с версией релиза
h=$(body "$API/health"); ver=$(printf '%s' "$h" | sed -n 's/.*"version" *: *"\([0-9a-f]*\)".*/\1/p')
site_ver=$(body "$SITE/version.txt" | tr -d '[:space:]')
if [[ -n "$ver" && "$ver" == "$site_ver" ]]; then row "0.1 /health и версия релиза" "прошло" "версия API совпадает с сайтом: ${ver:0:7}"
else row "0.1 /health и версия релиза" "не прошло" "api='${ver:-нет}' сайт='${site_ver:-нет}'"; fi

# 1.1 без сессии данные не отдаются (кабинет и админка): только 401/403 и пустые тела
for path in /api/me /api/articles /api/brief /api/admin/clients /api/admin/admins /api/admin/audit /api/admin/finance /api/publishing/status; do
  c=$(code "$API$path"); b=$(body "$API$path" | head -c 300)
  if [[ "$c" == 401 || "$c" == 403 ]]; then
    if printf '%s' "$b" | grep -Eqi '@|token|secret|password|login"'; then row "1.x $path без сессии" "не прошло" "код $c, в теле похоже на данные"
    else row "1.x $path без сессии" "прошло" "код $c"; fi
  elif [[ "$c" == 404 ]]; then row "1.x $path без сессии" "нет данных" "маршрута нет (код 404)"
  else row "1.x $path без сессии" "не прошло" "код $c, ожидалось 401 или 403"; fi
done

# 1.5 чужой Origin на изменяющий запрос: 403
c=$(code -X POST -H 'Origin: https://evil.example' -H 'Content-Type: application/json' "$API/api/auth/logout")
[[ "$c" == 403 ]] && row "1.5 POST с чужим Origin" "прошло" "код 403" || row "1.5 POST с чужим Origin" "не прошло" "код $c, ожидалось 403"
c=$(code -X POST -H 'Origin: https://evil.example' -H 'Content-Type: application/json' "$API/api/admin/clients/1/publishing/pause")
[[ "$c" == 403 || "$c" == 401 ]] && row "1.5б POST админки с чужим Origin" "прошло" "код $c" || row "1.5б POST админки с чужим Origin" "не прошло" "код $c"

# 4.1 CORS кабинета: чужой источник не получает разрешения, свой получает, cookie не отдаются JS
h=$(hdrs -X OPTIONS -H 'Origin: https://evil.example' -H 'Access-Control-Request-Method: GET' "$API/api/me")
if printf '%s' "$h" | grep -qi '^access-control-allow-origin: *\*\|^access-control-allow-origin: https://evil'; then row "4.1 CORS: чужой источник" "не прошло" "разрешение выдано"
else row "4.1 CORS: чужой источник" "прошло" "разрешения нет"; fi
h=$(hdrs -X OPTIONS -H "Origin: $APP" -H 'Access-Control-Request-Method: GET' "$API/api/me")
if printf '%s' "$h" | grep -qi "^access-control-allow-origin: $APP"; then row "4.1б CORS: кабинет" "прошло" "разрешен только $APP"; else row "4.1б CORS: кабинет" "не прошло" "нет разрешения для кабинета"; fi
h=$(hdrs "$API/api/me")
if printf '%s' "$h" | grep -qi '^set-cookie:'; then row "4.1в cookie без входа" "не прошло" "ответ без сессии ставит cookie"; else row "4.1в cookie без входа" "прошло" "cookie нет"; fi
printf '%s' "$h" | grep -qi '^cache-control:.*no-store' && row "4.1г Cache-Control API" "прошло" "no-store" || row "4.1г Cache-Control API" "нет данных" "заголовка no-store нет в ответе 401"

# Режим регистрации и способы входа без секретов
m=$(body "$API/api/auth/methods" | head -c 400)
if printf '%s' "$m" | grep -Eq '^\{'; then row "1.2 способы входа (публично)" "прошло" "ответ JSON"; elif [[ -z "$m" ]]; then row "1.2 способы входа (публично)" "нет данных" "пустой ответ или нет маршрута"; else row "1.2 способы входа (публично)" "нет данных" "ответ не JSON"; fi

# Публичные страницы: справочник обновлений, заглушки
for u in "$SITE/obnovleniya/" "$SITE/" "$APP/"; do
  c=$(code "$u"); [[ "$c" == 200 ]] && row "страница $u" "прошло" "код 200" || row "страница $u" "не прошло" "код $c"
done
c=$(code "$API/public/audit/nonexistent-key"); [[ "$c" == 404 || "$c" == 422 || "$c" == 400 ]] && row "/public/audit/<неизвестный ключ>" "прошло" "код $c" || row "/public/audit/<неизвестный ключ>" "не прошло" "код $c, ожидалось 404 или 422"
h=$(hdrs "$API/public/audit/nonexistent-key" -H 'Origin: https://evil.example')
printf '%s' "$h" | grep -qi '^access-control-allow-credentials: *true' && row "audit: credentials для чужого источника" "не прошло" "allow-credentials: true" || row "audit: credentials для чужого источника" "прошло" "нет"

echo
echo "не прошло: $fails"
(( fails == 0 ))
