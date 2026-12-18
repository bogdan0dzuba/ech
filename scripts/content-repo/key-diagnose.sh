#!/usr/bin/env bash
# Разбор отказа ключа ech-content (deploy key) для публичного журнала: content-deliver.yml и content-input.yml вызывают его,
# когда git не смог прочитать ech-content. Репозиторий ech публичный, журнал видят все (решения 67 и 83), поэтому печатаются
# только фиксированные слова, число строк файла ключа и отпечаток ОТКРЫТОЙ части (он не секрет: GitHub показывает его на
# странице Deploy keys, по нему владелец сверяет, тот ли ключ добавлен). Текст ошибок ssh, имя репозитория из приветствия
# GitHub и содержимое ключа не печатаются никогда.
# Запуск: key-diagnose.sh <файл закрытого ключа> <known_hosts> <владелец/репозиторий>. Код всегда 0: это только пояснение.
set -u
key=${1:?}; kh=${2:?}; repo=${3:?}
tmp=$(mktemp -d) || exit 0
trap 'rm -rf "$tmp"' EXIT

lines=$(wc -l < "$key" | tr -d ' ')
if grep -q $'\r' "$key"; then cr="есть (перевод строки Windows)"; else cr="нет"; fi
first=$(head -n 1 "$key" | tr -d '\r')
case "$first" in
  "-----BEGIN OPENSSH PRIVATE KEY-----") kind="закрытый OpenSSH" ;;
  "-----BEGIN RSA PRIVATE KEY-----"|"-----BEGIN EC PRIVATE KEY-----"|"-----BEGIN PRIVATE KEY-----") kind="закрытый PEM" ;;
  ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*|sk-*) kind="ОТКРЫТАЯ часть вместо закрытой (в секрет нужен файл без .pub)" ;;
  "") kind="пустая первая строка (лишний пробел или перевод строки в начале)" ;;
  -----BEGIN*PRIVATE\ KEY-----?*) kind="закрытый ключ вставлен одной строкой (переводы строк потеряны)" ;;
  *) kind="не распознан (первая строка не -----BEGIN ... PRIVATE KEY-----)" ;;
esac
echo "разбор ключа: вид: $kind; строк: $lines; символы CR: $cr"

if ssh-keygen -y -P '' -f "$key" > "$tmp/pub" 2> "$tmp/err"; then
  echo "разбор ключа: читается: да"
  fp=$(ssh-keygen -l -E sha256 -f "$tmp/pub" 2>/dev/null | grep -oE 'SHA256:[A-Za-z0-9+/=]+' | head -n 1)
  echo "разбор ключа: отпечаток открытой части: ${fp:-не получен} (сверить с Settings -> Deploy keys репозитория ech-content)"
else
  if grep -qiE 'passphrase' "$tmp/err"; then
    echo "разбор ключа: читается: нет, ключ с паролем (нужна пара без пароля: ssh-keygen -N \"\")"
  else
    echo "разбор ключа: читается: нет, файл ключа поврежден или вставлен не целиком (нужно от -----BEGIN до -----END ...----- включительно, с переводами строк)"
  fi
  exit 0
fi

rc=0
ssh -i "$key" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 \
    -o UserKnownHostsFile="$kh" -o ConnectTimeout=20 -T git@github.com > "$tmp/out" 2>&1 < /dev/null || rc=$?
if grep -qF "Hi $repo!" "$tmp/out"; then
  echo "разбор ключа: GitHub: ключ принят и относится к этому репозиторию (отказ не из-за ключа: доступ, пустой репозиторий или сбой GitHub)"
elif grep -qE '^Hi [^ ]+!' "$tmp/out"; then
  echo "разбор ключа: GitHub: ключ принят, но добавлен к ДРУГОМУ репозиторию или учетной записи (Deploy keys нужно добавить именно в ech-content)"
elif grep -qF 'Permission denied (publickey)' "$tmp/out"; then
  echo "разбор ключа: GitHub: ключ отвергнут (открытой части нет среди Deploy keys ни одного репозитория или ключ отозван)"
elif grep -qiE 'host key verification failed|REMOTE HOST IDENTIFICATION' "$tmp/out"; then
  echo "разбор ключа: GitHub: ключ узла github.com не совпал с закрепленным (scripts/content-repo/github-known-hosts)"
elif grep -qiE 'timed out|could not resolve|connection refused|network is unreachable|connection closed' "$tmp/out"; then
  echo "разбор ключа: GitHub: нет соединения с github.com по SSH"
else
  echo "разбор ключа: GitHub: ответ не распознан (код ssh $rc)"
fi
exit 0
