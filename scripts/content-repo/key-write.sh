#!/usr/bin/env bash
# Запись ключа ech-content (deploy key) из секрета в файл раннера: content-deliver.yml (CONTENT_REPO_KEY) и content-input.yml
# (CONTENT_WRITE_KEY). Текст ключа приходит только в переменной окружения KEY_TEXT (не аргументом: аргументы видны в списке
# процессов) и никуда не печатается. Каталог <каталог> уже создан работой с правами 700.
# Что исправляется без участия человека (верный незашифрованный ключ OpenSSH или PEM от этого не меняется):
# - символы CR (переводы строк Windows), пробелы в конце строк, пустые строки в начале и в конце (пустая строка внутри
#   остается: она обязательна в зашифрованном PEM после DEK-Info, иначе разбор назвал бы такой ключ поврежденным, а не «с паролем»);
# - секрет без строки -----BEGIN OPENSSH PRIVATE KEY----- (вставлено только тело, с END или без) и ключ OpenSSH, вставленный одной
#   строкой целиком: тело ключа OpenSSH всегда начинается с base64 от «openssh-key-v1» (b3BlbnNzaC1rZXktdjE), по этому признаку
#   ключ собирается заново: BEGIN, тело по 70 знаков, как у ssh-keygen, END. 18.12.2026 оба секрета были вставлены только телом (Refs #830).
# Итог в файл <каталог>/cleaned одной строкой «cleaned=0|1 wrapped=0|1» для разбора отказа (key-diagnose.sh); перевод строки в конце
# секрета очисткой не считается. Код 0 всегда, кроме сбоя записи: пригоден ли ключ, решают git и key-diagnose.sh.
set -euo pipefail
d=${1:?}
: "${KEY_TEXT:?}"
umask 077
k=$KEY_TEXT
while [[ $k == *$'\n' ]]; do k=${k%$'\n'}; done
BEGIN="-----BEGIN OPENSSH PRIVATE KEY-----"; END="-----END OPENSSH PRIVATE KEY-----"
# пустые строки в начале (sed) и в конце (awk печатает пустые строки, только если за ними есть непустая)
printf '%s\n' "$k" | tr -d '\r' | sed -e 's/[[:blank:]]*$//' | sed -e '/./,$!d' \
  | awk 'NF { for (; n > 0; n--) print ""; print; next } { n++ }' > "$d/key.tmp"
cleaned=0
printf '%s\n' "$k" | cmp -s - "$d/key.tmp" || cleaned=1
wrapped=0
body=""
if ! grep -q '^-----BEGIN ' "$d/key.tmp"; then
  # только тело или тело со строкой END в конце
  body=$(sed -e "\$ {/^$END\$/d}" "$d/key.tmp")
elif [ "$(wc -l < "$d/key.tmp")" -eq 1 ]; then
  # ключ целиком одной строкой: BEGIN, тело и END через пробелы
  line=$(cat "$d/key.tmp")
  if [[ $line == "$BEGIN"[[:blank:]]*[[:blank:]]"$END" ]]; then body=${line#"$BEGIN"}; body=${body%"$END"}; fi
fi
if [[ -n $body ]] && [[ $(printf '%s' "$body" | tr -d '\n[:blank:]') =~ ^b3BlbnNzaC1rZXktdjE[A-Za-z0-9+/=]*$ ]]; then
  { echo "$BEGIN"; printf '%s' "$body" | tr -d '\n[:blank:]' | fold -w 70; echo; echo "$END"; } > "$d/key.wrap"
  mv -f "$d/key.wrap" "$d/key.tmp"
  wrapped=1
fi
mv -f "$d/key.tmp" "$d/key"
chmod 600 "$d/key"
echo "cleaned=$cleaned wrapped=$wrapped" > "$d/cleaned"
