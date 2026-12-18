#!/usr/bin/env bash
# Разбор отказа ключа ech-content (deploy key) для публичного журнала: content-deliver.yml и content-input.yml вызывают его,
# когда git не смог прочитать ech-content. Репозиторий ech публичный, журнал видят все (решения 67 и 83), поэтому печатаются
# только фиксированные слова и число строк файла ключа. Отпечаток ключа не печатается (docs/COORDINATION.md, раздел 4а: отпечатки
# в журналы не идут); тот ли ключ добавлен, показывает класс ответа GitHub. Текст ошибок ssh, имя репозитория из приветствия
# GitHub и содержимое ключа не печатаются никогда.
# Запуск: key-diagnose.sh <файл закрытого ключа> <known_hosts> <владелец/репозиторий> [файл-отметка]. Отметку пишет key-write.sh:
# «cleaned=1», если при записи секрета убраны символы CR, пробелы в конце строк или пустые строки в начале и в конце (в файле ключа их уже нет),
# «wrapped=1», если в секрете не было строки BEGIN (или ключ OpenSSH был одной строкой) и работа собрала ключ заново. Код всегда 0.
set -u
key=${1:?}; kh=${2:?}; repo=${3:?}; mark=${4:-}
tmp=$(mktemp -d) || exit 0
trap 'rm -rf "$tmp"' EXIT

lines=$(wc -l < "$key" | tr -d ' ')
m=""; [ -n "$mark" ] && m=$(head -c 200 "$mark" 2>/dev/null || true)
if [[ " $m " == *" cleaned=1 "* ]]; then
  cr="были в секрете (переводы строк Windows, пробелы в конце строк или пустые строки), убраны работой"
elif grep -qE $'\r|[[:blank:]]$' "$key"; then cr="есть в файле ключа (переводы строк Windows или пробелы в конце строк)"
else cr="нет"; fi
first=$(head -n 1 "$key" | tr -d '\r')
case "$first" in
  "-----BEGIN OPENSSH PRIVATE KEY-----") kind="закрытый OpenSSH" ;;
  "-----BEGIN RSA PRIVATE KEY-----"|"-----BEGIN EC PRIVATE KEY-----"|"-----BEGIN PRIVATE KEY-----") kind="закрытый PEM" ;;
  ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*|sk-*) kind="ОТКРЫТАЯ часть вместо закрытой (в секрет нужен файл без .pub)" ;;
  "") kind="пустая первая строка (лишний пробел или перевод строки в начале)" ;;
  b3BlbnNzaC1rZXktdjE*) kind="тело ключа OpenSSH без строки -----BEGIN OPENSSH PRIVATE KEY-----" ;;
  -----BEGIN*PRIVATE\ KEY-----[[:blank:]]*)
    if [ "$lines" -le 1 ]; then kind="закрытый ключ вставлен одной строкой (переводы строк потеряны)"
    else kind="закрытый, но с лишними символами в первой строке"; fi ;;
  *) kind="не распознан (первая строка не -----BEGIN ... PRIVATE KEY-----)" ;;
esac
echo "разбор ключа: вид: $kind; строк: $lines; лишние символы: $cr"
if [[ " $m " == *" wrapped=1 "* ]]; then
  echo "разбор ключа: в секрете не было строки -----BEGIN OPENSSH PRIVATE KEY----- (или ключ был одной строкой), работа собрала ключ заново"
fi

if ssh-keygen -y -P '' -f "$key" > "$tmp/pub" 2> "$tmp/err"; then
  echo "разбор ключа: читается: да"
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
elif grep -qiE 'timed out|could not resolve|connection refused|connection reset|network is unreachable|connection closed' "$tmp/out"; then
  echo "разбор ключа: GitHub: нет соединения с github.com по SSH"
else
  echo "разбор ключа: GitHub: ответ не распознан (код ssh $rc)"
fi
exit 0
