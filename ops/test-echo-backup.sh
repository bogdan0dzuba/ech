#!/usr/bin/env bash
# Проверка echo-backup на временных путях: нужен root, PostgreSQL (запущен), age, rclone. Хранилище заменено папкой.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); chmod 755 "$T"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/dir" "$T/remote" "$T/clients/clients/c1" "$T/etc"
echo "документ клиента" > "$T/clients/clients/c1/a.txt"
age-keygen -o "$T/key" 2>/dev/null
rec=$(age-keygen -y "$T/key")
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_REMOTE=%s\n' "$rec" "$T/remote" > "$T/backup.env"; chmod 600 "$T/backup.env"
sed -e "s#^CONF=.*#CONF=$T/backup.env#" -e "s#^DIR=.*#DIR=$T/dir#" -e "s#^CLIENTS_ROOT=.*#CLIENTS_ROOT=$T/clients#" -e "s#^SECRET_DIR=.*#SECRET_DIR=$T/etc#" \
    -e "s#install -d -m 0750 -o echo -g echo#install -d -m 0750#" "$here/echo-backup" > "$T/eb"
chmod +x "$T/eb"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
pgq() { runuser -u postgres -- psql -X -qAt -d postgres -c "$1"; }
runuser -u postgres -- true 2>/dev/null || fail "нет пользователя postgres"
# роль приложения нужна, чтобы проверить владельца таблиц после восстановления
if [[ -z "$(pgq "SELECT 1 FROM pg_roles WHERE rolname='echo_app'")" ]]; then
  runuser -u postgres -- psql -X -q -d postgres -c "CREATE ROLE echo_app NOLOGIN"
  made_role=1
fi
cleanup_role() { if [[ "${made_role:-0}" == 1 ]]; then runuser -u postgres -- psql -X -q -d postgres -c "DROP ROLE IF EXISTS echo_app" >/dev/null 2>&1 || true; fi; }
trap 'cleanup_role; rm -rf "$T"' EXIT
# 1. полный круг на пробной базе
"$T/eb" selftest "$T/key" 2>/dev/null || fail "selftest"
[[ -s "$T/dir/restore-verified" ]] || fail "нет отметки restore-verified"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname LIKE 'echo_selftest%'")" ]] || fail "пробные базы не удалены"
[[ -z "$(ls "$T/remote/selftest" 2>/dev/null)" ]] || fail "пробные файлы в хранилище не удалены"
"$T/eb" gate 2>/dev/null && fail "gate прошел без подтверждения ключа (B3)" || true
"$T/eb" confirm-key 2>/dev/null || fail "confirm-key"
"$T/eb" gate 2>/dev/null || fail "gate после confirm-key"
sed "s#^BACKUP_AGE_RECIPIENT=.*#BACKUP_AGE_RECIPIENT=$(age-keygen 2>/dev/null | sed -n 's/^# public key: //p')#" "$T/backup.env" > "$T/backup2.env"; chmod 600 "$T/backup2.env"
sed "s#^CONF=.*#CONF=$T/backup2.env#" "$T/eb" > "$T/eb3"; chmod +x "$T/eb3"
"$T/eb3" gate 2>/dev/null && fail "gate принят для другого ключа" || true
# 2. чужой ключ отвергается
age-keygen -o "$T/other" 2>/dev/null
"$T/eb" selftest "$T/other" 2>/dev/null && fail "принят чужой ключ" || true
# 3. копия базы echo: создаем базу echo (пустую и с данными) только если ее нет
if [[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='echo'")" ]]; then
  runuser -u postgres -- createdb echo
  trap 'runuser -u postgres -- dropdb --if-exists echo; runuser -u postgres -- dropdb --if-exists echo_restored >/dev/null 2>&1 || true; cleanup_role; rm -rf "$T"' EXIT
  "$T/eb" run 2>/dev/null || fail "run на пустой базе"
  runuser -u postgres -- psql -X -q -d echo -c "CREATE TABLE t(id int, v text); INSERT INTO t SELECT g, 'x'||g FROM generate_series(1,100) g; CREATE SCHEMA finance; CREATE TABLE finance.fin_x(id int, amount bigint); INSERT INTO finance.fin_x VALUES (1,100),(2,200),(3,300);"
  "$T/eb" run 2>/dev/null || fail "run"
  # B2: каталог clients подменен симлинком: root не идет по нему и не меняет владельца цели
  mkdir "$T/victim"; chown 12345:12345 "$T/victim"; mv "$T/clients/clients" "$T/clients/clients.real"; ln -s "$T/victim" "$T/clients/clients"
  "$T/eb" run 2>/dev/null && fail "run принял симлинк вместо каталога clients" || true
  [[ "$(stat -c %u "$T/victim")" == 12345 ]] || fail "владелец цели симлинка изменен"
  rm "$T/clients/clients"; mv "$T/clients/clients.real" "$T/clients/clients"
  [[ -s "$T/dir/last-ok" ]] || fail "нет last-ok"
  # выписки админки (docs/ADMIN.md, раздел 3) входят в копию файлов; симлинк вместо каталога admin отвергается
  mkdir -p "$T/clients/admin/finance"; echo "выписка" > "$T/clients/admin/finance/stmt.csv"
  "$T/eb" run 2>/dev/null || fail "run с каталогом admin"
  fnew=$(ls -1 "$T/remote/files"/*.tar.age | tail -n1)
  age -d -i "$T/key" "$fnew" | tar -tf - > "$T/members" || fail "архив файлов не читается"
  grep -q '^admin/finance/stmt.csv$' "$T/members" || fail "выписка не вошла в копию файлов"
  grep -q '^clients/c1/a.txt$' "$T/members" || fail "файлы клиентов не вошли в копию файлов"
  # секрет ключа повтора (publisher.env) входит в копию файлов, если он есть; симлинк вместо файла отвергается
  grep -q '^publisher.env$' "$T/members" && fail "publisher.env в копии, хотя файла не было"
  printf 'ECHO_MARKER_SECRET=%s\n' "$(head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '=')" > "$T/etc/publisher.env"; chmod 640 "$T/etc/publisher.env"
  "$T/eb" run 2>/dev/null || fail "run с publisher.env"
  fnew=$(ls -1 "$T/remote/files"/*.tar.age | tail -n1)
  age -d -i "$T/key" "$fnew" | tar -tf - > "$T/members" || fail "архив файлов не читается (publisher.env)"
  grep -q '^publisher.env$' "$T/members" || fail "publisher.env не вошел в копию файлов"
  age -d -i "$T/key" "$fnew" | tar -xOf - publisher.env | grep -qE '^ECHO_MARKER_SECRET=[A-Za-z0-9_-]{43}$' || fail "в копии publisher.env искажен"
  secval=$(cut -d= -f2 "$T/etc/publisher.env")
  ! grep -aqF "$secval" "$fnew" || fail "в зашифрованной копии виден открытый текст секрета"
  [[ -z "$(find "$T/dir" -maxdepth 1 -name '.stage.*' -print -quit)" ]] || fail "после копии остался промежуточный каталог с секретом"
  mv "$T/etc/publisher.env" "$T/etc/publisher.real"; ln -s "$T/etc/publisher.real" "$T/etc/publisher.env"
  "$T/eb" run 2>/dev/null && fail "run принял симлинк вместо publisher.env" || true
  rm "$T/etc/publisher.env"; mv "$T/etc/publisher.real" "$T/etc/publisher.env"
  mv "$T/clients/admin" "$T/clients/admin.real"; ln -s "$T/victim" "$T/clients/admin"
  "$T/eb" run 2>/dev/null && fail "run принял симлинк вместо каталога admin" || true
  rm "$T/clients/admin"; mv "$T/clients/admin.real" "$T/clients/admin"
  ls "$T/remote/db"/*.age >/dev/null || fail "копия базы не в хранилище"
  ls "$T/remote/files"/*.age >/dev/null || fail "копия клиентов не в хранилище"
  "$T/eb" verify-remote 2>/dev/null || fail "verify-remote"
  # открытого текста в копии нет
  newest=$(ls -1 "$T/remote/db"/*.dump.age | tail -n1)
  ! grep -aq 'x42' "$newest" || fail "в копии виден открытый текст"
  # восстановление в новую базу и сверка
  rest=$("$T/eb" restore "$newest" "$T/key" echo_restored 2>/dev/null) || fail "restore"
  grep -q '^public.t 100 ' <<< "$rest" || fail "восстановленная таблица t не 100 строк"
  grep -q '^finance.fin_x 3 ' <<< "$rest" || fail "таблица схемы finance не видна в сверке восстановления"
  [[ "$(pgq "SELECT 1")" == 1 ]]; [[ "$(runuser -u postgres -- psql -X -qAt -d echo_restored -c "SELECT tableowner FROM pg_tables WHERE tablename='t'")" == echo_app ]] || fail "таблицы после restore не у echo_app"
  # поверх существующей и в echo восстановить нельзя
  "$T/eb" restore "$newest" "$T/key" echo_restored 2>/dev/null && fail "восстановление поверх существующей базы" || true
  "$T/eb" restore "$newest" "$T/key" echo 2>/dev/null && fail "восстановление в echo" || true
  # повреждение копии: verify-remote замечает
  printf 'x' >> "$newest"
  "$T/eb" verify-remote 2>/dev/null && fail "verify-remote принял поврежденный файл" || true
  # ротация: старые копии не воскресают, воскресенье живет 8 недель
  for d in 20260101 20260104 20260120; do : > "$T/remote/db/db-${d}T020000Z.dump.age"; : > "$T/remote/db/db-${d}T020000Z.dump.age.sha256"; done
  "$T/eb" run 2>/dev/null
  [[ ! -e "$T/remote/db/db-20260101T020000Z.dump.age" ]] || fail "старая копия не удалена"
fi
# 4. без настроек не работает
sed "s#^CONF=.*#CONF=$T/nope.env#" "$T/eb" > "$T/eb2"; chmod +x "$T/eb2"
"$T/eb2" run 2>/dev/null && fail "run без настроек" || true
echo "echo-backup: все проверки прошли"
