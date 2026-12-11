#!/usr/bin/env bash
# Issue 18: вспомогательные функции echo-ctl backup-token-check (имя базы, разбор token.env). Root не нужен.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
die() { echo "die: $*" >&2; exit 1; }
eval "$(sed -n '/^restored_db_name() {/,/^}/p' "$here/echo-ctl")"
eval "$(sed -n '/^token_env() {/,/^}/p' "$here/echo-ctl")"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
K=$(head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=')
# имена баз
for n in echo_restored restore_20261211 abc; do (restored_db_name "$n") 2>/dev/null || fail "имя $n отвергнуто"; done
for n in echo postgres template0 template1 Echo_x 1abc ab 'a b' 'a;b' "a'b" 'a-b' '' "$(printf 'a%.0s' $(seq 1 60))"; do
  (restored_db_name "$n") 2>/dev/null && fail "имя '$n' принято" || true
done
# token.env
export ETC=$T
tok() { TOKEN_ENV_FILE=$T/token.env token_env; }
printf 'TOKEN_ENC_KEY=%s\n' "$K" > "$T/token.env"
[[ "$(tok)" == "TOKEN_ENC_KEY=$K" ]] || fail "один ключ не прочитан"
printf 'TOKEN_ENC_KEY=%s\nTOKEN_ENC_KEY_PREV=%s\n' "$K" "$K" > "$T/token.env"
[[ "$(tok | wc -l)" == 2 ]] || fail "два ключа не прочитаны"
printf '# комментарий\n\nTOKEN_ENC_KEY=%s\n' "$K" > "$T/token.env"; tok >/dev/null || fail "комментарий ломает разбор"
for bad in 'TOKEN_ENC_KEY=коротко' "TOKEN_ENC_KEY=$K;id" "TOKEN_ENC_KEY=\$(id)$K" "OTHER=$K" "export TOKEN_ENC_KEY=$K" "TOKEN_ENC_KEY=$K x" "TOKEN_ENC_KEY= $K"; do
  printf '%s\n' "$bad" > "$T/token.env"
  (tok) >/dev/null 2>&1 && fail "принята строка: $bad" || true
done
: > "$T/token.env"; (tok) >/dev/null 2>&1 && fail "пустой файл принят" || true
rm "$T/token.env"; ln -s /etc/hostname "$T/token.env"; (tok) >/dev/null 2>&1 && fail "симлинк принят" || true
echo "echo-ctl backup-token-check: все проверки прошли"
