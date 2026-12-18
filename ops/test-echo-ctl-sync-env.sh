#!/usr/bin/env bash
# Issue 336, 757: echo-ctl sync-env и gh-app-key. sync-env переносит в api.env только разрешенные имена (в том числе ключи приложения Google); Google необязателен.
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
eval "$(grep -E '^GH_KEY_NAME=' "$here/echo-ctl" | sed 's/   #.*$//')"
[[ $GH_KEY_NAME == ECHO_GH_APP_PRIVATE_KEY_B64 && -n $GH_KEY_RE ]] || fail "GH_KEY_NAME и GH_KEY_RE не найдены в echo-ctl"

BASE=$'YANDEX_CLIENT_ID=yid\nYANDEX_CLIENT_SECRET=ysecret\nOAUTH_STATE_KEY=0123456789abcdef0123456789abcdef\n'
GOOGLE=$'GOOGLE_CLIENT_ID=123-abc.apps.googleusercontent.com\nGOOGLE_CLIENT_SECRET=GOCSPX-a_b-c\n'
EXTRA=$'WORDSTAT_API_KEY=w\nPSI_API_KEY_X=p\nGOOGLE_CLIENT_SECRET_X=x\nGOOGLE_REFRESH_TOKEN=r\nLD_PRELOAD=/x\nCONNECTION_ENCRYPTION_KEY=k\nTOKEN_ENC_KEY=t\n'
names() { cut -d= -f1 "$ETC/api.env" | sort | tr '\n' ' '; }

# 1. с ключами Google: оба попадают в api.env, чужие имена нет
printf '%s' "$BASE$GOOGLE$EXTRA" > "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync) || fail "sync-env с Google завершился ошибкой: $out"
[[ "$(names)" == "GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "набор имен: $(names)"
grep -qx 'GOOGLE_CLIENT_SECRET=GOCSPX-a_b-c' "$ETC/api.env" || fail "значение Google не перенесено"

# 1а. PageSpeed (Issue #38): PSI_API_KEY переносится (бесплатный ключ, нужен echo-token-health), Вордстат нет
printf '%s' "$BASE"$'PSI_API_KEY=AIza-psi_key-1\nWORDSTAT_API_KEY=w\n' > "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync) || fail "sync-env с PSI_API_KEY завершился ошибкой: $out"
[[ "$(names)" == "OAUTH_STATE_KEY PSI_API_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "PageSpeed: набор имен $(names)"
grep -qx 'PSI_API_KEY=AIza-psi_key-1' "$ETC/api.env" || fail "значение PSI_API_KEY не перенесено"
[[ "$out" != *"AIza-psi_key-1"* ]] || fail "sync-env напечатал ключ PageSpeed"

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

# 5. GitHub App (Issue #757, решение 819): секрет клиента OAuth переносится из secrets.env; закрытый ключ из secrets.env НЕ берется
# (его читает ключ CI), а строка ключа, записанная в api.env командой gh-app-key, при sync-env сохраняется
KEYB64=$(printf -- '-----BEGIN RSA PRIVATE KEY-----\n%s\n-----END RSA PRIVATE KEY-----\n' "$(head -c 1200 /dev/zero | base64 -w0)" | base64 -w0)
GHS=$'ECHO_GH_APP_CLIENT_SECRET=0123456789abcdef0123456789abcdef01234567\n'
printf '%s' "$BASE$GHS" > "$SECRETS_SRC"; printf 'ECHO_GH_APP_PRIVATE_KEY_B64=%s\n' "$KEYB64" >> "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync) || fail "sync-env с GitHub App завершился ошибкой: $out"
[[ "$(names)" == "ECHO_GH_APP_CLIENT_SECRET OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "ключ GitHub App взят из secrets.env или секрет потерян: $(names)"
printf 'OLD=1\nECHO_GH_APP_PRIVATE_KEY_B64=%s\n' "$KEYB64" > "$ETC/api.env"
printf '%s' "$BASE$GHS" > "$SECRETS_SRC"
out=$(sync) || fail "sync-env при ключе в api.env завершился ошибкой: $out"
[[ "$(names)" == "ECHO_GH_APP_CLIENT_SECRET ECHO_GH_APP_PRIVATE_KEY_B64 OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "ключ GitHub App не сохранен при sync-env: $(names)"
grep -qx "ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64" "$ETC/api.env" || fail "ключ GitHub App сохранен не целиком"
for badline in "ECHO_GH_APP_PRIVATE_KEY_B64=${KEYB64:0:500}" "ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64"$'\nECHO_GH_APP_PRIVATE_KEY_B64='"$KEYB64"; do
  printf '%s\n' "$badline" > "$ETC/api.env"; before=$(cat "$ETC/api.env")
  if sync >/dev/null; then fail "принята испорченная строка ключа в api.env: ${badline:0:40}"; fi
  [[ "$(cat "$ETC/api.env")" == "$before" ]] || fail "api.env изменен после отказа"
done
printf 'KEEP=1\n' > "$ETC/api.env"
printf '%s' "$BASE" > "$SECRETS_SRC"; printf 'ECHO_GH_APP_CLIENT_SECRET=%s\n' "$KEYB64" >> "$SECRETS_SRC"
if sync >/dev/null; then fail "принят секрет GitHub App длиннее 300"; fi

# 5а. gh-app-key: ключ из stdin в api.env, прочие строки не трогаются, повтор заменяет; не base64 и не PEM отвергаются
GBLOCK=$(sed -n '/^  gh-app-key)$/,/^    log "gh-app-key/p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$GBLOCK" ]] || fail "ветка gh-app-key не найдена в echo-ctl"
grep -q 'install -T -m 0640 -o root -g echo "\$tmp" "\$ETC/api.env"' <<< "$GBLOCK" || fail "ветка gh-app-key изменилась: проверьте подмену install"
ghkey() { ( set -- gh-app-key; eval "$GBLOCK" ) 2>&1; }
printf 'A=1\nECHO_GH_APP_PRIVATE_KEY_B64=old\nB=2\n' > "$ETC/api.env"
out=$(printf '%s\n' "$KEYB64" | ghkey) || fail "gh-app-key отверг ключ: $out"
[[ "$out" != *"$KEYB64"* && "$out" != *"BEGIN"* ]] || fail "gh-app-key напечатал ключ"
[[ "$(grep -c '^ECHO_GH_APP_PRIVATE_KEY_B64=' "$ETC/api.env")" == 1 ]] || fail "ключ в api.env не один"
grep -qx "ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64" "$ETC/api.env" || fail "ключ не записан"
grep -qx 'A=1' "$ETC/api.env" && grep -qx 'B=2' "$ETC/api.env" || fail "прочие строки api.env потеряны"
NOTPEM=$(head -c 1500 /dev/zero | base64 -w0)
for bad in "" "-----BEGIN RSA PRIVATE KEY-----" "${KEYB64:0:500}" "$NOTPEM" "${KEYB64}\$(id)"; do
  before=$(cat "$ETC/api.env")
  if printf '%s\n' "$bad" | ghkey >/dev/null; then fail "gh-app-key принял: ${bad:0:40}"; fi
  [[ "$(cat "$ETC/api.env")" == "$before" ]] || fail "api.env изменен после отказа gh-app-key"
done
ln -s "$T/secrets.env" "$T/link"; ETC_SAVE=$ETC; ETC=$T/etc2; mkdir "$ETC"; ln -s "$T/link" "$ETC/api.env"
if printf '%s\n' "$KEYB64" | ghkey >/dev/null; then fail "gh-app-key записал через ссылку api.env"; fi
ETC=$ETC_SAVE

# 6. нет обязательных имен Яндекса: Google их не заменяет
printf '%s' "$GOOGLE" > "$SECRETS_SRC"
if sync >/dev/null; then fail "принят secrets.env без Яндекса"; fi
echo "echo-ctl sync-env: все проверки прошли"
