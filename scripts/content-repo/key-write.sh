#!/usr/bin/env bash
# Запись ключа ech-content (deploy key) из секрета в файл раннера: content-deliver.yml (CONTENT_REPO_KEY) и content-input.yml
# (CONTENT_WRITE_KEY). Текст ключа приходит только в переменной окружения KEY_TEXT (не аргументом: аргументы видны в списке
# процессов) и никуда не печатается. Каталог <каталог> уже создан работой с правами 700.
# Что исправляется без участия человека (в ключах OpenSSH и PEM этого не бывает, поэтому исправление не портит верный ключ):
# - символы CR (переводы строк Windows), пробелы в конце строк и пустые строки;
# - секрет без строк -----BEGIN/END OPENSSH PRIVATE KEY----- (вставлено только тело): тело ключа OpenSSH всегда начинается
#   с base64 от «openssh-key-v1» (b3BlbnNzaC1rZXktdjE), по этому признаку строки BEGIN/END добавляются, а тело, вставленное
#   одной строкой или через пробелы, разбивается по 70 знаков, как у ssh-keygen. 18.12.2026 оба секрета были вставлены так (Refs #830).
# Итог в файл <каталог>/cleaned одной строкой «cleaned=0|1 wrapped=0|1» для разбора отказа (key-diagnose.sh). Код 0 всегда, кроме
# сбоя записи: пригоден ли ключ, решают git и key-diagnose.sh.
set -euo pipefail
d=${1:?}
: "${KEY_TEXT:?}"
umask 077
printf '%s\n' "$KEY_TEXT" | tr -d '\r' | sed -e 's/[[:blank:]]*$//' -e '/^$/d' > "$d/key.tmp"
cleaned=0
printf '%s\n' "$KEY_TEXT" | cmp -s - "$d/key.tmp" || cleaned=1
wrapped=0
if ! grep -q '^-----BEGIN ' "$d/key.tmp" && head -n 1 "$d/key.tmp" | grep -q '^b3BlbnNzaC1rZXktdjE' \
   && ! grep -qv '^[A-Za-z0-9+/=[:blank:]]*$' "$d/key.tmp"; then
  { echo "-----BEGIN OPENSSH PRIVATE KEY-----"; tr -d '\n[:blank:]' < "$d/key.tmp" | fold -w 70; echo; echo "-----END OPENSSH PRIVATE KEY-----"; } > "$d/key.wrap"
  mv -f "$d/key.wrap" "$d/key.tmp"
  wrapped=1
fi
mv -f "$d/key.tmp" "$d/key"
chmod 600 "$d/key"
echo "cleaned=$cleaned wrapped=$wrapped" > "$d/cleaned"
