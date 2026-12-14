#!/usr/bin/env bash
# Проверка ops/upload-chunks.sh с поддельным ssh (bash -c в локальном каталоге): куски, докачка, повтор, чужие куски, порча.
# shellcheck disable=SC2034  # rc читается внутри eval в chk
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail=0
chk() { if eval "$1"; then echo "ok: $2"; else echo "ОШИБКА: $2"; fail=1; fi; }

head -c 1000003 /dev/urandom > "$T/f"
mkdir -p "$T/srv"
# поддельный ssh: первый аргумент команда выполняется локально; счетчик вызовов, сбой по файлу-метке
cat > "$T/fakessh" <<'S'
#!/usr/bin/env bash
echo x >> "$FAKE_LOG"
if [[ -f "$FAKE_FAIL" ]]; then rm -f "$FAKE_FAIL"; exit 255; fi
exec bash -c "$1"
S
chmod +x "$T/fakessh"
export FAKE_LOG="$T/log" FAKE_FAIL="$T/failonce"
export UPLOAD_DIR_RE='^/.*/up$'
export UPLOAD_SSH="$T/fakessh" CHUNK_BYTES=100000 CHUNK_TRIES=3
rd="$T/srv/up"   # путь подходит под шаблон ^/[A-Za-z0-9._/-]+$

# 1. чистая загрузка
bash "$here/upload-chunks.sh" "$T/f" "$rd" > "$T/out" 2>&1; rc=$?
chk '[[ $rc == 0 ]]' "загрузка: код 0"
chk '[[ $(ls "$rd" | wc -l) == 11 ]]' "11 кусков"
chk 'cmp -s <(cat "$rd"/p.*) "$T/f"' "конкатенация равна файлу"

# 2. повтор: ничего не передается заново
: > "$T/log"
bash "$here/upload-chunks.sh" "$T/f" "$rd" > "$T/out" 2>&1; rc=$?
chk '[[ $rc == 0 ]] && grep -q "передано 0, уже было 11" "$T/out"' "повторный запуск: все куски уже на сервере"

# 3. докачка: удален один кусок и обрезан другой
rm "$rd/p.0003"; head -c 10 "$rd/p.0005" > "$rd/x" && mv "$rd/x" "$rd/p.0005"
bash "$here/upload-chunks.sh" "$T/f" "$rd" > "$T/out" 2>&1; rc=$?
chk '[[ $rc == 0 ]] && grep -q "передано 2, уже было 9" "$T/out"' "докачка: переданы только недостающие"
chk 'cmp -s <(cat "$rd"/p.*) "$T/f"' "после докачки файл цел"

# 4. один сбой соединения: повтор куска
rm -rf "$rd"; touch "$T/failonce"
bash "$here/upload-chunks.sh" "$T/f" "$rd" > "$T/out" 2>&1; rc=$?
chk '[[ $rc == 0 ]]' "один сбой: загрузка прошла"

# 5. чужие лишние куски от другого файла: хэш не совпадает, каталог очищен, код 1
rm -rf "$rd"; mkdir -p "$rd"; echo junk > "$rd/p.0099"
bash "$here/upload-chunks.sh" "$T/f" "$rd" > "$T/out" 2>&1; rc=$?
chk '[[ $rc == 1 ]] && [[ ! -e "$rd" ]]' "лишний кусок: отказ и очистка каталога"
bash "$here/upload-chunks.sh" "$T/f" "$rd" > "$T/out" 2>&1; rc=$?
chk '[[ $rc == 0 ]]' "повтор после очистки проходит"

# 6. постоянный сбой: код 1 после лимита попыток
rm -rf "$rd"
cat > "$T/failssh" <<'S'
#!/usr/bin/env bash
case "$1" in *"cat > p."*) exit 255;; esac
exec bash -c "$1"
S
chmod +x "$T/failssh"
UPLOAD_SSH="$T/failssh" bash "$here/upload-chunks.sh" "$T/f" "$rd" > "$T/out" 2>&1; rc=$?
chk '[[ $rc == 1 ]] && grep -q "не передан за 3 попыток" "$T/out"' "постоянный сбой: код 1"

# 6б. поздний .part от оборванной попытки не мешает и не попадает в сверку
rm -rf "$rd"; mkdir -p "$rd"; echo late > "$rd/p.0003.part"
bash "$here/upload-chunks.sh" "$T/f" "$rd" > "$T/out" 2>&1; rc=$?
chk '[[ $rc == 0 ]]' "лишний .part игнорируется"

# 7. недопустимый каталог и нет файла
bash "$here/upload-chunks.sh" "$T/f" "/tmp/a b; rm" > /dev/null 2>&1; chk '[[ $? == 2 ]]' "каталог с пробелом и ; отвергнут"
for bad in / /opt/echo/releases /opt/echo/releases/.. /home/echo-deploy/.ssh "/opt/echo/releases/$(printf 'g%.0s' {1..40}).up-123456789abc" "/opt/echo/releases/$(printf '0%.0s' {1..40}).up-123456789abc/../x" "/opt/echo/releases/$(printf '0%.0s' {1..40}).up-123456789ab"; do
  UPLOAD_DIR_RE='' bash "$here/upload-chunks.sh" "$T/f" "$bad" > /dev/null 2>&1; chk '[[ $? == 2 ]]' "строгий шаблон отвергает $bad"
done
d40=$(printf '0%.0s' {1..40})
re=$(sed -n "s/^dir_re=\${UPLOAD_DIR_RE:-'\(.*\)'}\$/\1/p" "$here/upload-chunks.sh")
chk '[[ "/opt/echo/releases/$d40.up-123456789abc" =~ $re ]]' "боевой каталог кусков подходит под шаблон"
chk '[[ "/opt/echo/content-ext/$d40.up-123456789abc" =~ $re ]]' "каталог кусков статей ech-content подходит под шаблон"
for bad in "/opt/echo/content-ext" "/opt/echo/content-ext/$d40" "/opt/echo/content-ext/$d40.up-123456789abc/../x" "/opt/echo/content-extra/$d40.up-123456789abc" "/opt/echo/$d40.up-123456789abc"; do
  chk '! [[ "$bad" =~ $re ]]' "шаблон отвергает $bad"
done
bash "$here/upload-chunks.sh" "$T/нет" "$rd" > /dev/null 2>&1; chk '[[ $? == 2 ]]' "нет файла: код 2"

exit $fail
