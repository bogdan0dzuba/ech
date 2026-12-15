#!/usr/bin/env bash
# Загрузка большого файла на сервер кусками с повтором и докачкой (Issue 263).
# Зачем: 11.12 одно длинное соединение ssh с релизом (около 45 МБ) падало до 30-50 КБ/с и не укладывалось в 20 минут, хотя новые
# короткие соединения шли на 7 МБ/с. Куски по 2 МБ идут отдельными соединениями; удачные куски на сервере не повторяются.
#
# Использование: UPLOAD_SSH='ssh -o ... echo' ops/upload-chunks.sh ФАЙЛ УДАЛЕННЫЙ_КАТАЛОГ
# Итог: на сервере в каталоге лежат куски p.0000, p.0001, ... (временные .part не в счет); их конкатенация равна файлу (проверено sha256 на сервере).
# Ничего не распаковывает и не запускает на сервере, кроме mkdir, cat, stat, mv, sha256sum в указанном каталоге.
set -euo pipefail

file=${1:?файл}
rdir=${2:?удаленный каталог}
ssh_cmd=${UPLOAD_SSH:?UPLOAD_SSH: команда ssh с адресом}
chunk=${CHUNK_BYTES:-2097152}
tries=${CHUNK_TRIES:-6}
chunk_timeout=${CHUNK_TIMEOUT:-240}

# При несовпадении хэша каталог удаляется целиком, поэтому по умолчанию допустим только каталог кусков релиза или статей ech-content
# (content-deliver.yml, Issue 348), без «..», без «/». UPLOAD_DIR_RE переопределяют только тесты.
dir_re=${UPLOAD_DIR_RE:-'^/opt/echo/(releases|content-ext)/[0-9a-f]{40}\.up-[0-9a-f]{12}$'}
[[ "$rdir" =~ $dir_re ]] || { echo "upload-chunks: недопустимый каталог" >&2; exit 2; }
[[ -f "$file" ]] || { echo "upload-chunks: нет файла $file" >&2; exit 2; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
split -b "$chunk" -d -a 4 "$file" "$work/p."
want=$(sha256sum < "$file" | cut -d' ' -f1)
total=$(stat -c %s "$file")

# shellcheck disable=SC2086
remote() { timeout "$chunk_timeout" $ssh_cmd "$@"; }
# Управляющие команды (без данных на входе) тоже повторяются: одиночный сбой соединения не должен ронять загрузку.
ctl() {
  local t
  for ((t = 1; t <= tries; t++)); do
    remote "$@" < /dev/null && return 0
    sleep $((t * 2))
  done
  return 1
}

ctl "mkdir -p '$rdir'" || { echo "upload-chunks: не удалось создать каталог на сервере" >&2; exit 1; }

declare -A have=()
while read -r size name; do
  [[ "$name" =~ ^p\.[0-9]{4}$ ]] && have[$name]=$size
done < <(remote "cd '$rdir' && stat -c '%s %n' p.[0-9][0-9][0-9][0-9] 2>/dev/null || true" < /dev/null)

n=0; sent=0; skipped=0
for part in "$work"/p.*; do
  name=${part##*/}
  size=$(stat -c %s "$part")
  n=$((n + 1))
  if [[ "${have[$name]:-}" == "$size" ]]; then skipped=$((skipped + 1)); continue; fi
  ok=0
  for ((t = 1; t <= tries; t++)); do
    if remote "set -e; cd '$rdir'; cat > $name.part; [ \"\$(stat -c %s $name.part)\" = $size ]; mv -f $name.part $name" < "$part"; then
      ok=1; break
    fi
    echo "upload-chunks: кусок $name, попытка $t из $tries не удалась" >&2
    sleep $((t * 2))
  done
  (( ok )) || { echo "upload-chunks: кусок $name не передан за $tries попыток" >&2; exit 1; }
  sent=$((sent + 1))
  echo "upload-chunks: $name передан ($n из $(ls "$work" | wc -l))"
done

# На сервере не должно быть лишних кусков (остались от другого файла): сверка набора и общего хэша.
got=$(ctl_out=$(mktemp) && for ((t = 1; t <= tries; t++)); do
  if remote "cd '$rdir' && cat p.[0-9][0-9][0-9][0-9] | sha256sum | cut -d' ' -f1" < /dev/null > "$ctl_out"; then cat "$ctl_out"; break; fi
  sleep $((t * 2))
done; rm -f "$ctl_out")
if [[ "$got" != "$want" ]]; then
  echo "upload-chunks: хэш на сервере не совпал с локальным (файл $total байт); каталог $rdir очищен, повторите запуск" >&2
  ctl "rm -rf -- '$rdir'" || true
  exit 1
fi
echo "upload-chunks: готово, кусков $n (передано $sent, уже было $skipped), sha256 совпал"
