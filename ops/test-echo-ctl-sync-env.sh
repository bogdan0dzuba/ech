#!/usr/bin/env bash
# Issue 336: echo-ctl sync-env переносит в api.env только разрешенные имена (в том числе ключи приложения Google); Google необязателен.
# Ветка sync-env выполняется как есть; подменены только stat, install и log (root и боевой каталог не нужны).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
BLOCK=$(sed -n '/^  sync-env)$/,/^    log "sync-env/p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$BLOCK" ]] || fail "ветка sync-env не найдена в echo-ctl"
grep -q 'install -T -m 0640 -o root -g echo "\$tmp" "\$ETC/api.env"' <<< "$BLOCK" || fail "ветка sync-env изменилась: проверьте подмену install"
# shellcheck disable=SC2034  # ETC и SECRETS_SRC читает выполняемая через eval ветка sync-env
ETC=$T/etc; mkdir "$ETC"; SECRETS_SRC=$T/secrets.env
log() { :; }
die() { echo "die: $*" >&2; exit 1; }
stat() { echo "echo-deploy:600"; }                                  # проверка владельца и прав (root не нужен)
install() { command install -T -m 0640 "${@: -2:1}" "${@: -1}"; }   # без -o root -g echo
sync() { ( set -- sync-env "$@"; eval "$BLOCK" ) 2>&1; }

BASE=$'YANDEX_CLIENT_ID=yid\nYANDEX_CLIENT_SECRET=ysecret\nOAUTH_STATE_KEY=0123456789abcdef0123456789abcdef\n'
GOOGLE=$'GOOGLE_CLIENT_ID=123-abc.apps.googleusercontent.com\nGOOGLE_CLIENT_SECRET=GOCSPX-a_b-c\n'
EXTRA=$'WORDSTAT_API_KEY=w\nPSI_API_KEY=p\nGOOGLE_CLIENT_SECRET_X=x\nGOOGLE_REFRESH_TOKEN=r\nLD_PRELOAD=/x\nCONNECTION_ENCRYPTION_KEY=k\nTOKEN_ENC_KEY=t\n'
names() { cut -d= -f1 "$ETC/api.env" | sort | tr '\n' ' '; }

# 1. с ключами Google: оба попадают в api.env, чужие имена нет
printf '%s' "$BASE$GOOGLE$EXTRA" > "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync) || fail "sync-env с Google завершился ошибкой: $out"
[[ "$(names)" == "GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "набор имен: $(names)"
grep -qx 'GOOGLE_CLIENT_SECRET=GOCSPX-a_b-c' "$ETC/api.env" || fail "значение Google не перенесено"

# 2. без ключей Google (подключение Google выключено, google_available=false): sync-env проходит, имен Google в api.env нет
printf '%s' "$BASE$EXTRA" > "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync) || fail "sync-env без Google завершился ошибкой: $out"
[[ "$(names)" == "OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "без Google набор имен: $(names)"

# 3. только одно из двух имен Google: переносится как есть (пара проверяется кодом приложения, не sync-env)
printf '%s' "$BASE"$'GOOGLE_CLIENT_ID=only-id\n' > "$SECRETS_SRC"; rm -f "$ETC/api.env"
sync >/dev/null || fail "одно имя Google отвергнуто"
[[ "$(names)" == "GOOGLE_CLIENT_ID OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "одно имя Google: $(names)"

# 4. недопустимые символы и повтор в значениях Google: отказ, api.env не изменен
printf 'KEEP=1\n' > "$ETC/api.env"
for bad in 'GOOGLE_CLIENT_SECRET=a b' 'GOOGLE_CLIENT_SECRET=a;id' 'GOOGLE_CLIENT_ID=$(id)' 'GOOGLE_CLIENT_ID=' "GOOGLE_CLIENT_ID=$(printf 'a%.0s' $(seq 1 301))"; do
  printf '%s' "$BASE" > "$SECRETS_SRC"; printf '%s\n' "$bad" >> "$SECRETS_SRC"
  if sync >/dev/null; then fail "принято значение: ${bad:0:40}"; fi
  [[ "$(cat "$ETC/api.env")" == "KEEP=1" ]] || fail "api.env изменен после отказа: ${bad:0:40}"
done
printf '%s' "$BASE$GOOGLE" > "$SECRETS_SRC"; printf 'GOOGLE_CLIENT_ID=dup\n' >> "$SECRETS_SRC"
if sync >/dev/null; then fail "повтор GOOGLE_CLIENT_ID принят"; fi

# 5. нет обязательных имен Яндекса: Google их не заменяет
printf '%s' "$GOOGLE" > "$SECRETS_SRC"
if sync >/dev/null; then fail "принят secrets.env без Яндекса"; fi
echo "echo-ctl sync-env: все проверки прошли"
