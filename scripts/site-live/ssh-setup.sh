#!/usr/bin/env bash
# SSH к серверу (хост echo в ~/.ssh/config) и ключ чтения echo-ai-blog для заданий блога echo-ai.tech (решение 895, часть 5б).
# Секреты только в окружении шага (SSH_HOST, SSH_USER, SSH_PRIVATE_KEY, SSH_KNOWN_HOSTS, ECHO_BLOG_READ_KEY) и не печатаются.
# Ключ чтения (deploy key без права записи) пишет scripts/content-repo/key-write.sh; ключ узла github.com закреплен в
# scripts/content-repo/github-known-hosts. Нет ключа: BLOG_GIT_SSH не задается, fetch.sh собирает блог из выложенного.
# Зависший сервер или GitHub не держат задание до его предела: ConnectTimeout и ServerAliveInterval у обоих подключений.
# В GITHUB_ENV: BLOG_REPO, а при ключе BLOG_GIT_SSH и BLOG_KEY_DIR. Код 1: нет секретов SSH или сервер не отвечает.
set -euo pipefail
set +x
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
for v in SSH_HOST SSH_USER SSH_PRIVATE_KEY SSH_KNOWN_HOSTS; do
  [[ -n "${!v:-}" ]] || { echo "::error::нет секрета $v окружения production"; exit 1; }
done
mkdir -p ~/.ssh && chmod 700 ~/.ssh
(umask 077
 printf '%s\n' "$SSH_PRIVATE_KEY" > ~/.ssh/id_deploy
 printf '%s\n' "$SSH_KNOWN_HOSTS" > ~/.ssh/known_hosts
 printf 'Host echo\n  HostName %s\n  User %s\n  IdentityFile ~/.ssh/id_deploy\n  IdentitiesOnly yes\n  ConnectTimeout 20\n  ServerAliveInterval 15\n  ServerAliveCountMax 4\n' "$SSH_HOST" "$SSH_USER" > ~/.ssh/config)
read -r -a opts <<< "${SSH_OPTS:-}"
ssh "${opts[@]}" echo 'echo "подключение есть"' || { echo "::error::сервер не отвечает по SSH"; exit 1; }
echo "BLOG_REPO=bogdan0dzuba/echo-ai-blog" >> "$GITHUB_ENV"
if [[ -n "${ECHO_BLOG_READ_KEY:-}" ]]; then
  d=$RUNNER_TEMP/bk
  install -d -m 700 "$d"
  KEY_TEXT="$ECHO_BLOG_READ_KEY" bash "$here/../content-repo/key-write.sh" "$d"
  cp "$here/../content-repo/github-known-hosts" "$d/known_hosts"
  echo "BLOG_GIT_SSH=ssh -i $d/key -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 -o UserKnownHostsFile=$d/known_hosts -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4" >> "$GITHUB_ENV"
  echo "BLOG_KEY_DIR=$d" >> "$GITHUB_ENV"
else
  echo "::notice::ECHO_BLOG_READ_KEY не задан (шаг владельца, docs/SITE-REPO-ISOLATION.md, раздел 7): блог echo-ai.tech собирается из выложенного"
fi
