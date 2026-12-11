#!/usr/bin/env bash
# Живая проверка sysupdate_verify.py настоящим OIDC-токеном GitHub и настоящими ключами GitHub (решение 62).
# Только в GitHub Actions с permissions id-token: write; на форках токена нет, тогда проверка пропускается с пометкой.
# Политика здесь закреплена на этот запуск (ref ветки PR и этот файл workflow), боевая политика закреплена на main и sysupdate.yml.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [[ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ]]; then echo "::notice::OIDC-токен недоступен (форк): живая проверка пропущена"; exit 0; fi
T=$(mktemp -d); chmod 755 "$T"; trap 'sudo rm -rf "$T"' EXIT
mkdir "$T/x"
"$here/pack-ops.sh" "$T/x/echo-ops.tar"
hash=$(sha256sum "$T/x/echo-ops.tar" | cut -d' ' -f1)
token=$(curl -sSf --max-time 30 -H "Authorization: bearer ${ACTIONS_ID_TOKEN_REQUEST_TOKEN}" \
  "${ACTIONS_ID_TOKEN_REQUEST_URL}&audience=echo-sysupdate:apply:${hash}" | jq -r .value)
echo "::add-mask::${token}"
printf '%s\n' "$token" > "$T/x/token"
# утверждения без подписи и без самого токена: какие поля есть (для сверки с политикой)
cut -d. -f2 <<< "$token" | tr '_-' '/+' | base64 -d 2>/dev/null | jq -c '{ref, sha, workflow_sha, workflow_ref, job_workflow_ref, event_name, environment, runner_environment, repository_id, repository_owner_id}' || true
policy() {  # policy REF ENV -> файл политики root 0644
  sudo tee "$T/policy" > /dev/null <<P
iss=https://token.actions.githubusercontent.com
jwks=https://token.actions.githubusercontent.com/.well-known/jwks
aud_prefix=echo-sysupdate:
repository=${GITHUB_REPOSITORY}
repository_id=${GITHUB_REPOSITORY_ID}
repository_owner_id=${GITHUB_REPOSITORY_OWNER_ID}
ref=$1
workflow_ref=${GITHUB_WORKFLOW_REF}
environment=$2
events=pull_request,workflow_dispatch,push
runner_environment=github-hosted
P
  sudo chmod 644 "$T/policy"
}
# verify удаляет архив и токен из каталога загрузки: перед каждой попыткой кладем копии заново
cp "$T/x/echo-ops.tar" "$T/tar.keep"; cp "$T/x/token" "$T/token.keep"
verify() {
  cp "$T/tar.keep" "$T/x/echo-ops.tar"; cp "$T/token.keep" "$T/x/token"
  sudo rm -rf "$T/w"; sudo install -d -m 0700 "$T/w"
  sudo /usr/bin/python3 -I "$here/sysupdate_verify.py" verify "${1:-apply}" "$T/x" "$T/w" "$T/policy" "$T/applied"
}
policy "$GITHUB_REF" -
verify || { echo "ПРОВАЛ: настоящий токен GitHub не прошел проверку"; exit 1; }
echo "ok: настоящий токен и ключи GitHub приняты"
policy refs/heads/main -
if verify 2>&1; then echo "ПРОВАЛ: токен ветки принят политикой main"; exit 1; fi
echo "ok: токен ветки отвергнут политикой main"
policy "$GITHUB_REF" sysupdate
if verify 2>&1; then echo "ПРОВАЛ: токен без окружения принят политикой с окружением"; exit 1; fi
echo "ok: окружение проверяется"
policy "$GITHUB_REF" -
if verify check 2>&1; then echo "ПРОВАЛ: токен apply принят для check"; exit 1; fi
echo "ok: назначение токена проверяется"
printf 'x' >> "$T/tar.keep"
if verify 2>&1; then echo "ПРОВАЛ: измененный архив принят"; exit 1; fi
echo "ok: измененный архив отвергнут"
[[ ! -e "$T/x/token" ]] || { echo "ПРОВАЛ: токен остался в каталоге загрузки"; exit 1; }
echo "ok: токен убран из каталога загрузки"
echo "sysupdate OIDC: все проверки прошли"
