#!/usr/bin/env bash
# Проверка режимов launch-setup.sh --restore, --restore-finish, --rotate-token-key и отказа первой настройки на бакете с копиями (Issue #631,
# аудит A5-04, A3-03). Нужны root, PostgreSQL (запущен), age, rclone. Все пути временные; systemctl, apt-get, sudo и python релиза заменены
# заглушками, хранилище папкой; echo-backup и PostgreSQL настоящие. Полный прогон на настоящем сервере описан в PR.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); readonly T; chmod 755 "$T"
fail() { echo "ПРОВАЛ: $*" >&2; [[ ! -s "$T/out" ]] || tail -n 25 "$T/out" >&2; exit 1; }
pgq() { runuser -u postgres -- psql -X -qAt -v ON_ERROR_STOP=1 -d "${2:-postgres}" -c "$1"; }
shm=/dev/shm/echo-age-key.test-$$   # приманки для уборки ключа age (раздел 3б)
trap 'rm -rf -- "${T:?}"' EXIT
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='echo' OR datname LIKE 'echo\_%'")" ]] || fail "базы echo* уже есть: нужен чистый PostgreSQL"
made_role=0
drop_dbs() { local d; for d in $(pgq "SELECT datname FROM pg_database WHERE datname='echo' OR datname LIKE 'echo\_%'"); do runuser -u postgres -- dropdb --if-exists --force "$d" >/dev/null 2>&1 || true; done; }
trap 'drop_dbs; [[ $made_role == 0 ]] || pgq "DROP ROLE IF EXISTS echo_app" >/dev/null 2>&1 || true; rm -rf -- "${T:?}" "$shm".*' EXIT
if [[ -z "$(pgq "SELECT 1 FROM pg_roles WHERE rolname='echo_app'")" ]]; then pgq "CREATE ROLE echo_app NOLOGIN"; made_role=1; fi

# --- заглушки ---
mkdir -p "$T/bin" "$T/ops" "$T/remote"
real_runuser=$(command -v runuser)
cat > "$T/bin/runuser" <<SHIM
#!/bin/bash
# пользователи echo и echo-deploy в проверке не заводятся: их команды идут от root; postgres настоящий
u=\$2; shift 2; [[ "\$1" != -m ]] || shift; [[ "\$1" != -- ]] || shift
[[ "\$u" == postgres ]] && exec $real_runuser -u postgres -- "\$@"
if [[ "\$1" == sudo ]]; then [[ "\$*" == *"echo-ctl status"* ]]; exit; fi
exec "\$@"
SHIM
cat > "$T/bin/systemctl" <<SHIM
#!/bin/bash
echo "\$*" >> "$T/systemctl.log"
case "\$*" in
  "stop echo-api.service") $real_runuser -u postgres -- psql -X -qAt -d postgres -c "SELECT count(*) FROM pg_database WHERE datname='echo_restored'" > "$T/stop-state" ;;
  *"enable --now echo-backup.timer"*) touch "$T/timer" ;;
  *"disable --now echo-backup.timer"*) rm -f "$T/timer" ;;
  "is-active -q echo-api.service") [[ -e "$T/api-active" ]]; exit ;;
  "is-active -q "*) exit 3 ;;
  "show -p ActiveState --value echo-backup.service") if [[ -e "$T/backup-busy" ]]; then echo activating; else echo inactive; fi ;;
  "restart echo-api.service") cp "$T/srv/etc/echo/token.env" "$T/api-token"; exit ;;
  "show -p ActiveState --value echo-publisher.service")
    if [[ -s "$T/oldjob" ]]; then
      n=\$(cat "$T/oldjob"); echo activating
      if (( n > 1 )); then echo \$((n-1)) > "$T/oldjob"; else rm -f "$T/oldjob"; fi
    else echo inactive; fi ;;
  "show -p ActiveState"*) echo inactive ;;
  "show -p InvocationID"*) echo id1 ;;
esac
exit 0
SHIM
cat > "$T/bin/curl" <<SHIM
#!/bin/bash
if [[ "\$*" == *127.0.0.1:8000/health* ]]; then
  # api-dead: не отвечает; api-dead-after: не отвечает, когда прежний ключ уже убран; health-slow: отвечает не с первого раза
  [[ ! -e "$T/api-dead" ]] || exit 22
  if [[ -e "$T/api-dead-after" ]] && ! grep -q '^TOKEN_ENC_KEY_PREV=' "$T/srv/etc/echo/token.env"; then exit 22; fi
  if [[ -s "$T/health-slow" ]]; then n=\$(cat "$T/health-slow"); if (( n > 1 )); then echo \$((n-1)) > "$T/health-slow"; else rm -f "$T/health-slow"; fi; exit 22; fi
  exit 0
fi
printf 'HTTP/1.1 403 Forbidden\r\nDate: %s\r\n\r\n' "\$(LC_ALL=C /usr/bin/date -u '+%a, %d %b %Y %H:%M:%S GMT')"
SHIM
cat > "$T/bin/rclone" <<SHIM
#!/bin/bash
[[ ! -e "$T/copy-fail" || "\$*" != *eb:backups/echo/sets/set-* || "\$1" != copyto ]] || exit 1
[[ ! -e "$T/selftest-fail" || "\$*" != *eb:backups/echo/selftest/* || "\$1" != copyto ]] || exit 1
a=(); for x in "\$@"; do [[ "\$x" == eb:* ]] && { b=\${x#eb:}; x="$T/remote/\$b"; }; a+=("\$x"); done
exec /usr/bin/rclone "\${a[@]}"
SHIM
for f in apt-get visudo sleep; do printf '#!/bin/bash\nexit 0\n' > "$T/bin/$f"; done
cat > "$T/bin/id" <<'SHIM'
#!/bin/bash
[[ "$1" == echo || "$1" == echo-deploy ]] && exit 0
exec /usr/bin/id "$@"
SHIM
cat > "$T/bin/install" <<'SHIM'
#!/bin/bash
# владельцев echo в проверке нет: параметры -o и -g заменяются на root, режим настоящий
a=(); while [[ $# -gt 0 ]]; do case "$1" in -o|-g) a+=("$1" root); shift 2 ;; *) a+=("$1"); shift ;; esac; done
exec /usr/bin/install "${a[@]}"
SHIM
chmod 755 "$T/bin"/*
paths() {  # боевые пути -> временные ($T/srv это «сервер», его каталог сменяется в new_server)
  sed -e "s#/etc/echo#$T/srv/etc/echo#g" -e "s#/opt/echo#$T/srv/opt/echo#g" -e "s#/var/lib/echo#$T/srv/lib/echo#g" -e "s#/var/backups/echo#$T/srv/bk/echo#g" -e "s#/run/echo#$T/srv/run/echo#g" \
      -e "s#/etc/systemd/system#$T/srv/units#g" -e "s#/etc/sudoers.d#$T/srv/sudoers.d#g" \
      -e "s#PATH=/usr/sbin:/usr/bin:/sbin:/bin#PATH=$T/bin:/usr/sbin:/usr/bin:/sbin:/bin#" -e "s#^CURL=.*#CURL=$T/bin/curl#"
}
for f in deploy-switch echo-api.service echo-backup.service echo-backup.timer sudoers-echo-deploy echo-ctl; do cp "$here/$f" "$T/ops/$f"; done
paths < "$here/echo-backup" > "$T/ops/echo-backup"
paths < "$here/launch-setup.sh" | sed -e '/^\. \/etc\/os-release$/d' -e '/VERSION_ID/d' -e '/^\[\[ -t 0 \]\]/d' -e 's/root:echo:640/root:root:640/' > "$T/ops/launch-setup.sh"
! grep -nE '(^|[^a-zA-Z0-9_./-])/(etc|opt|var/lib|var/backups|run)/echo' "$T/ops/launch-setup.sh" "$T/ops/echo-backup" || fail "в копии остались боевые пути"
sha=$(printf 'a%.0s' {1..40})
printf 'lock\n' > "$T/lock"; vid=$(sha256sum "$T/lock" | cut -c1-40)
cat > "$T/python" <<SHIM
#!/bin/bash
# python релиза: «зашифрованные поля» лежат в таблице enc(k text), k это ключ, которым поле зашифровано
db=\${DATABASE_URL##*/}
q() { runuser -u postgres -- psql -X -qAt -v ON_ERROR_STOP=1 -d "\$db" -c "\$1"; }
case "\$*" in
  "-m echo_api.backup_check")
    [[ ! -e "$T/schema-bad" ]] || { echo "ИТОГ: нет данных: проверка не выполнена (ProgrammingError), это не значит, что токены нечитаемы"; exit 3; }
    # прежний ключ уже убран (в token.env только новый): поле, записанное прежним ключом, или сама проверка не выполняется
    if [[ -z "\${TOKEN_ENC_KEY_PREV:-}" && -s "$T/stale-write" && "\$TOKEN_ENC_KEY" != "\$(cat "$T/stale-write")" ]]; then
      q "INSERT INTO enc VALUES ('\$(cat "$T/stale-write")')"
    fi
    if [[ -z "\${TOKEN_ENC_KEY_PREV:-}" && -s "$T/check-broken" && "\$TOKEN_ENC_KEY" != "\$(cat "$T/check-broken")" ]]; then
      echo "ИТОГ: нет данных: проверка не выполнена (OperationalError)"; exit 3
    fi
    n=\$(q "SELECT count(*) FROM enc") || exit 3; bad=\$(q "SELECT count(*) FROM enc WHERE k NOT IN ('\$TOKEN_ENC_KEY','\${TOKEN_ENC_KEY_PREV:-}')")
    (( n > 0 )) || { echo "yandex: проверено 0, нечитаемых 0"; echo "ИТОГ: нет данных: в базе нет зашифрованных значений, расшифровку проверить нечем"; exit 3; }
    echo "yandex: проверено \$n, нечитаемых \$bad"; (( bad == 0 )) ;;
  "-m echo_api.rewrap")
    [[ ! -e "$T/rewrap-fail" ]] || exit 1
    n=\$(q "WITH u AS (UPDATE enc SET k='\$TOKEN_ENC_KEY' WHERE k='\${TOKEN_ENC_KEY_PREV:-}' RETURNING 1) SELECT count(*) FROM u")
    [[ ! -e "$T/late-write" ]] || { q "INSERT INTO enc VALUES ('\$TOKEN_ENC_KEY_PREV')"; }
    bad=\$(q "SELECT count(*) FROM enc WHERE k NOT IN ('\$TOKEN_ENC_KEY','\${TOKEN_ENC_KEY_PREV:-}')")
    echo "перешифровано полей: \$n, нечитаемых: \$bad"; (( bad == 0 )) ;;
  "-m echo_api.publishing restore-hold --since "*) echo "\$db \$5" > "$T/hold"; echo "restore_hold yes marked 0" ;;
  *) echo "неожиданный вызов python: \$*" >&2; exit 9 ;;
esac
SHIM
chmod 755 "$T/python"
new_server() {  # пустой сервер после bootstrap; прежний отложен в сторону
  if [[ -d "$T/srv" ]]; then mv "$T/srv" "$(mktemp -d "$T/lost.XXXXXX")/srv"; fi
  rm -f "$T/timer" "$T/api-active" "$T/api-token" "$T/oldjob" "$T/hold" "$T/schema-bad" "$T/rewrap-fail" "$T/late-write" \
    "$T/stop-state" "$T/copy-fail" "$T/api-dead" "$T/api-dead-after" "$T/health-slow" "$T/stale-write" "$T/check-broken" "$T/selftest-fail"
  mkdir -p "$T/srv/etc/echo" "$T/srv/opt/echo/bin" "$T/srv/lib/echo/clients" "$T/srv/bk/echo" "$T/srv/run/echo" "$T/srv/units" "$T/srv/sudoers.d"
  printf 'DATABASE_URL=postgresql+psycopg://echo_app:%064d@127.0.0.1:5432/echo\n' 0 > "$T/srv/etc/echo/database.env"
  cp "$here/deploy-switch" "$T/srv/opt/echo/bin/deploy-switch"; chmod 755 "$T/srv/opt/echo/bin/deploy-switch"
  : > "$T/systemctl.log"; drop_dbs; runuser -u postgres -- createdb -O echo_app echo
}
deploy() {  # выкат релиза и install
  mkdir -p "$T/srv/opt/echo/releases/$sha/api" "$T/srv/opt/echo/venvs/$vid/bin"; cp "$T/lock" "$T/srv/opt/echo/releases/$sha/api/requirements.lock"
  ln -sfn "$T/srv/opt/echo/releases/$sha" "$T/srv/opt/echo/current"; cp "$T/python" "$T/srv/opt/echo/venvs/$vid/bin/python"
}
E=$T/srv/etc/echo
setup() { bash "$T/ops/launch-setup.sh" "$@" > "$T/out" 2>&1; }
refuse() {  # refuse ТЕКСТ ВВОД ПАРАМЕТРЫ...: отказ с этим текстом
  local want=$1 input=$2; shift 2
  printf '%b' "$input" | setup "$@" && fail "принято, а должно быть отвергнуто ($want)"
  grep -q -- "$want" "$T/out" || fail "нет сообщения «$want»"
}
start() {  # start ВВОД ПАРАМЕТРЫ...: запуск с открытым вводом (fd 7), чтобы вставлять обратно показанные ключи
  local input=$1; shift
  rm -f "$T/in"; mkfifo "$T/in"; : > "$T/out"
  bash "$T/ops/launch-setup.sh" "$@" < "$T/in" > "$T/out" 2>&1 &
  pid=$!; exec 7> "$T/in"; printf '%b' "$input" >&7
}
shown=""
key_shown() {  # key_shown ЗАГОЛОВОК: ключ, показанный под заголовком
  local _; shown=""
  for _ in $(seq 1 600); do
    shown=$(sed -n "/^==== $1/{n;p;q}" "$T/out"); [[ -z "$shown" ]] || return 0
    kill -0 "$pid" 2>/dev/null || return 0
    /usr/bin/sleep 0.1
  done
}
finish() { local rc=0; exec 7>&-; wait "$pid" || rc=$?; return "$rc"; }
tok_of() { sed -n "s/^$1=//p" "$E/token.env"; }
snap() { (cd "$T/remote" && find . -type f -exec sha256sum {} + | sort -k2); }
nsets() { find "$T/remote/backups/echo/sets" -name '*.manifest' | wc -l; }
S3="https://s3.test.invalid\nbackups\n\nkeyid1234\nsecret-value-1\n"

# --- 1. потерянный сервер: данные, файлы и две копии в хранилище ---
age-keygen -o "$T/key" 2>/dev/null; agekey=$(grep '^AGE-SECRET-KEY-' "$T/key"); rec=$(age-keygen -y "$T/key")
newkey() { head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '='; }
oldtok=$(newkey); marker=$(newkey)
new_server
pgq "CREATE TABLE enc(k text); ALTER TABLE enc OWNER TO echo_app; INSERT INTO enc SELECT '$oldtok' FROM generate_series(1,3); CREATE TABLE client(id int); INSERT INTO client VALUES (1),(2)" echo
mkdir -p "$T/srv/lib/echo/clients/c1" "$T/srv/lib/echo/admin/finance"; echo "файл клиента" > "$T/srv/lib/echo/clients/c1/a.txt"; echo "выписка" > "$T/srv/lib/echo/admin/finance/s.csv"
printf 'ECHO_MARKER_SECRET=%s\n' "$marker" > "$E/publisher.env"
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_S3_ENDPOINT=https://s3.test.invalid\nBACKUP_S3_BUCKET=backups\nBACKUP_S3_KEY_ID=keyid1234\nBACKUP_S3_SECRET=secret-value-1\n' "$rec" > "$E/backup.env"; chmod 600 "$E/backup.env"
bash "$T/ops/echo-backup" run 2>"$T/out" || fail "копия прежнего сервера"
pgq "INSERT INTO client VALUES (3)" echo; /usr/bin/sleep 1.2
bash "$T/ops/echo-backup" run 2>"$T/out" || fail "вторая копия прежнего сервера"
mapfile -t sets < <(bash "$T/ops/echo-backup" sets 2>/dev/null); [[ ${#sets[@]} == 2 ]] || fail "комплектов не два"
snap > "$T/remote.before"

# --- 2. новый сервер: первая настройка на бакете с копиями отказывает и ничего не создает (A5-04) ---
new_server
refuse 'в бакете уже есть копии' "$S3"
[[ ! -e "$E/backup.env" && ! -e "$E/token.env" && ! -e "$T/timer" ]] || fail "после отказа остались новые ключи или включен таймер"
snap | cmp -s - "$T/remote.before" || fail "отказ изменил хранилище"

# --- 3. восстановление без прежних ключей не идет, нового ключа не появляется ---
refuse 'без прежнего приватного ключа age' "$S3\n" --restore
refuse 'это не приватный ключ age' "${S3}AGE-SECRET-KEY-1ABC\n" --restore
refuse 'без прежнего TOKEN_ENC_KEY восстановление не идет' "$S3$agekey\n\n" --restore
refuse 'не похоже на TOKEN_ENC_KEY' "$S3$agekey\nкороткий\n" --restore
refuse 'не подтверждено' "$S3$agekey\nда\n" --restore --token-key-lost
refuse 'метка комплекта вида' "" --restore --set ../x
[[ ! -e "$E/backup.env" && ! -e "$E/token.env" && ! -e "$T/timer" && -f "$E/restore-pending" ]] || fail "отказ восстановления оставил ключи или таймер, либо нет маркера"
[[ -z "$(find /dev/shm -maxdepth 1 -name 'echo-age-key.*' -print -quit)" ]] || fail "ключ age остался в памяти"
age-keygen -o "$T/other" 2>/dev/null
refuse 'не подходит к комплекту' "$S3$(grep '^AGE-SECRET' "$T/other")\n$oldtok\n\n" --restore
[[ ! -e "$E/backup.env" ]] || fail "настройка с чужим ключом age сохранена"
refuse 'идет восстановление сервера' "$S3"
refuse 'идет восстановление сервера' "" --rotate-token-key
refuse 'нечего заканчивать' "" --restore-finish
snap | cmp -s - "$T/remote.before" || fail "отказы изменили хранилище"

# --- 3б. запуск по ошибке на настроенном сервере не ломает его настройки, пока копия не восстановлена; ключ age после SIGKILL убирается ---
own_rec=$(age-keygen -y "$T/other")
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_S3_ENDPOINT=https://s3.test.invalid\nBACKUP_S3_BUCKET=own\nBACKUP_S3_KEY_ID=keyid1234\nBACKUP_S3_SECRET=secret-value-1\n' "$own_rec" > "$E/backup.env"
printf 'TOKEN_ENC_KEY=%s\n' "$(newkey)" > "$E/token.env"; chmod 600 "$E/backup.env"; chmod 640 "$E/token.env"
printf 'ECHO_MARKER_SECRET=%s\n' "$(newkey)" > "$E/publisher.env"   # секрет этого сервера, не из копии
echo "подтверждение этого сервера" > "$T/srv/bk/echo/key-confirmed"; echo "проверка этого сервера" > "$T/srv/bk/echo/restore-verified"
own=(etc/echo/backup.env etc/echo/token.env etc/echo/publisher.env bk/echo/key-confirmed bk/echo/restore-verified)
(cd "$T/srv" && sha256sum "${own[@]}") > "$T/own.before"
own_same() { (cd "$T/srv" && sha256sum -c --quiet "$T/own.before") >/dev/null 2>&1 || fail "отказ --restore изменил настройки этого сервера ($1)"; }
echo "ключ прерванного запуска" > "$shm.left"; echo "чужая цель" > "$T/sentinel"; ln -s "$T/sentinel" "$shm.link"
echo "чужой файл" > "$shm.foreign"; chown 65534 "$shm.foreign"
refuse 'без прежнего приватного ключа age' "$S3\n" --restore
[[ ! -e "$shm.left" ]] || fail "ключ age от убитого запуска не убран"
[[ -L "$shm.link" && "$(cat "$T/sentinel")" == "чужая цель" && "$(cat "$shm.foreign")" == "чужой файл" ]] || fail "уборка тронула ссылку или чужой файл"
rm -f "$shm".*
own_same "нет ключа age"
refuse 'без прежнего TOKEN_ENC_KEY восстановление не идет' "$S3$agekey\n\n" --restore; own_same "нет TOKEN_ENC_KEY"
refuse 'не подходит к комплекту' "$S3$(grep '^AGE-SECRET' "$T/other")\n$oldtok\n\n" --restore; own_same "чужой ключ age"
# часы: новейшая метка из будущего не восстанавливается без явного выбора
: > "$T/remote/backups/echo/sets/set-29991231T000000Z.manifest"
refuse 'новейшая метка из будущего' "$S3$agekey\n" --restore; own_same "метка из будущего"
rm "$T/remote/backups/echo/sets/set-29991231T000000Z.manifest"
snap | cmp -s - "$T/remote.before" || fail "отказы изменили хранилище"
cp "$E/backup.env" "$T/own.backup"; cp "$E/token.env" "$T/own.token"; cp "$E/publisher.env" "$T/own.publisher"
deferred() {  # прежние настройки и чужой publisher.env этого сервера отложены, а не стерты
  local f old
  for f in backup.env:backup token.env:token publisher.env:publisher; do
    old=("$E/${f%:*}".before-restore-*); cmp -s "${old[0]}" "$T/own.${f#*:}" || fail "прежний ${f%:*} этого сервера не отложен ($1)"
  done
}
# копия восстановлена, а проверка копий не прошла: прежние настройки уже отложены вместе с подтверждением ключа
touch "$T/selftest-fail"; refuse 'проверка копий на новом сервере не прошла' "$S3$agekey\n$oldtok\n\n" --restore; rm "$T/selftest-fail"
deferred "сбой selftest"
[[ ! -e "$E/backup.env" && ! -e "$E/token.env" && ! -e "$T/srv/bk/echo/key-confirmed" ]] || fail "после сбоя selftest остались прежние настройки или подтверждение ключа"
runuser -u postgres -- dropdb echo_restored; rm -rf -- "$T/srv/bk/echo-restored-files"; rm -f "$E"/*.before-restore-*
cp -p "$T/own.backup" "$E/backup.env"; cp -p "$T/own.token" "$E/token.env"; cp -p "$T/own.publisher" "$E/publisher.env"

# --- 3а. сумма комплекта не сошлась с журналом GitHub (Issue #410): другой комплект не подменяется молча, напечатанная уборка позволяет его взять ---
printf '%b' "$S3$agekey\n$oldtok\n\n\n" | setup --restore --set "${sets[1]}" || fail "--restore --set"
deferred "успешное восстановление"
[[ -z "$(find /dev/shm -maxdepth 1 -name 'echo-age-key.*' -print -quit)" ]] || fail "после восстановления ключ age остался в памяти"
grep -q "комплект ${sets[1]}: manifest_sha256=$(sha256sum "$T/remote/backups/echo/sets/set-${sets[1]}.manifest" | cut -d' ' -f1);" "$T/out" || fail "--restore не показал сумму манифеста для сверки"
n410=$(pgq "SELECT count(*) FROM client" echo_restored)
refuse "уже восстановлен другой комплект: ${sets[1]}" "" --restore --set "${sets[0]}"
[[ "$n410" -gt 0 && "$(pgq "SELECT count(*) FROM client" echo_restored)" == "$n410" ]] || fail "отказ тронул восстановленную базу"
undo=$(sed -n 's/.*запустите снова: \(runuser .*\)$/\1/p' "$T/out"); [[ "$undo" == *dropdb*"rm -rf"*"sed -i"* ]] || fail "нет команд уборки"
bash -c "$undo" >/dev/null 2>&1 || fail "напечатанная уборка не выполнилась"
[[ -f "$E/restore-pending" && "$(pgq "SELECT count(*) FROM pg_database WHERE datname='echo_restored'")" == 0 ]] || fail "уборка неполная"
bash "$T/ops/echo-backup" run 2>"$T/out" && fail "после уборки сделана копия пустой базы"
grep -q 'идет восстановление' "$T/out" || fail "после уборки: нет причины отказа копии"
[[ "$(nsets)" == 2 ]] || fail "после уборки в хранилище появился новый комплект"

# отмена после уборки: backup.env прежнего хранилища остался (и после повторного --restore, прерванного на вопросе);
# обычный запуск на пустой базе не кладет в это хранилище копию и не включает таймер
refuse 'без прежнего приватного ключа age' "$S3\n" --restore --set "${sets[0]}"
mv "$E/restore-pending" "$T/pending.saved"
refuse 'последнюю копию' "" ; grep -q "отложите $E/backup.env" "$T/out" || fail "не сказано, что отложить"
[[ "$(nsets)" == 2 && ! -e "$T/timer" ]] || fail "отмена восстановления положила копию пустой базы в прежнее хранилище или включила таймер"
mv "$T/pending.saved" "$E/restore-pending"

# --- 4. восстановление прежними ключами; таймер выключен, копий нет, боевая база пуста ---
touch "$T/timer"   # таймер, включенный кем-то раньше, выключается
printf '%b' "$S3$agekey\n$oldtok\n\n\n" | setup --restore || fail "--restore"
[[ ! -e "$T/timer" ]] || fail "таймер копий включен до конца восстановления"
[[ "$(tok_of TOKEN_ENC_KEY)" == "$oldtok" ]] || fail "в token.env не прежний ключ"
grep -q "BACKUP_AGE_RECIPIENT=$rec" "$E/backup.env" || fail "получатель копий не прежний"
[[ "$(pgq "SELECT count(*) FROM client" echo_restored)" == 3 && "$(pgq "SELECT count(*) FROM pg_tables WHERE schemaname='public'" echo)" == 0 ]] || fail "восстановлено не в отдельную базу"
grep -qx "ECHO_MARKER_SECRET=$marker" "$E/publisher.env" || fail "секрет публикатора не возвращен"
! grep -qF -e "$oldtok" -e "$agekey" -e "$marker" -e secret-value-1 "$T/out" || fail "ключ напечатан"
bash "$T/ops/echo-backup" run 2>"$T/out" && fail "копия пустой базы сделана во время восстановления"
grep -q 'идет восстановление' "$T/out" || fail "нет причины отказа копии"
[[ -z "$(ls "$T/remote/backups/echo/selftest" 2>/dev/null)" ]] || fail "пробные файлы остались"
[[ "$(nsets)" == 2 ]] || fail "в хранилище изменилось число комплектов"

# --- 5. завершение: нет релиза, не та схема, не тот ключ, чужие таблицы; затем успех ---
refuse 'сначала выкат' "" --restore-finish
deploy
touch "$T/schema-bad"; refuse 'не выполнена' "" --restore-finish; rm "$T/schema-bad"
printf '%b' "$(newkey)\n\n\n" | setup --restore || fail "повторный ввод ключа"
refuse 'не читает ни одного из 3' "" --restore-finish
# часть полей под вторым ключом (копия во время незаконченной смены) или испорчена до аварии: оба ключа или явное согласие
second=$(newkey); pgq "UPDATE enc SET k='$second' WHERE ctid=(SELECT min(ctid) FROM enc)" echo_restored
printf '%b' "$oldtok\n\n\n" | setup --restore || fail "ввод одного ключа"
refuse 'не подтверждено, ничего не переключено' "\n" --restore-finish
grep -q 'не читает 1 из 3' "$T/out" || fail "нет числа нечитаемых полей"
printf '%b' "$oldtok\n$second\n\n" | setup --restore || fail "ввод двух ключей"
[[ "$(tok_of TOKEN_ENC_KEY_PREV)" == "$second" ]] || fail "второй ключ не записан"
pgq "UPDATE enc SET k='потерянный' WHERE k='$second'" echo_restored
printf '%b' "$oldtok\n\n\n" | setup --restore || fail "возврат верного ключа"
[[ -z "$(tok_of TOKEN_ENC_KEY_PREV)" ]] || fail "второй ключ остался"
pgq "CREATE TABLE stray(id int)" echo; refuse 'появились таблицы' "" --restore-finish; pgq "DROP TABLE stray" echo
[[ "$(pgq "SELECT count(*) FROM pg_database WHERE datname='echo_restored'")" == 1 && ! -e "$T/timer" ]] || fail "отказ завершения что-то переключил"
touch "$T/copy-fail"; refuse 'копия не прошла' 'продолжить\n' --restore-finish
[[ ! -e "$T/timer" && -f "$E/restore-pending" && "$(nsets)" == 2 ]] || fail "таймер копий включен раньше первой копии или снят маркер"
[[ "$(cat "$T/stop-state" 2>/dev/null)" == 1 ]] || fail "API не остановлен до переключения баз"
rm "$T/copy-fail"
setup --restore-finish </dev/null || fail "--restore-finish после сбоя копии"
[[ "$(pgq "SELECT count(*) FROM client" echo)" == 3 && "$(pgq "SELECT count(*) FROM pg_database WHERE datname LIKE 'echo\_empty\_%'")" == 1 ]] || fail "базы не переключены"
[[ "$(cat "$T/srv/lib/echo/clients/c1/a.txt")" == "файл клиента" && "$(cat "$T/srv/lib/echo/admin/finance/s.csv")" == "выписка" ]] || fail "файлы не перенесены"
s=${sets[0]}; [[ "$(cat "$T/hold")" == "echo ${s:0:4}-${s:4:2}-${s:6:2}T${s:9:2}:${s:11:2}:${s:13:2}+00:00" ]] || fail "запрет публикатора не с времени комплекта: $(cat "$T/hold")"
[[ -e "$T/timer" && ! -e "$E/restore-pending" ]] || fail "таймер не включен или остался маркер"
[[ "$(nsets)" == 3 ]] || fail "нет первой копии нового сервера"
bash "$T/ops/echo-backup" gate 2>/dev/null || fail "gate после восстановления"
refuse 'в базе echo есть таблицы' "" --restore
[[ -e "$T/timer" && ! -e "$E/restore-pending" ]] || fail "--restore на работающем сервере выключил таймер или поставил маркер"

# --- 6. смена ключа на работающем сервере (A3-03) ---
touch "$T/api-active"; echo 3 > "$T/oldjob"   # одно из трех полей нечитаемо и до смены (раздел 5)
touch "$T/backup-busy"; refuse 'идет копия' "" --rotate-token-key; rm "$T/backup-busy"
rotate() {  # rotate [ВВОД]: показанный ключ вводится обратно, как это сделал бы человек
  start "$oldtok\n" --rotate-token-key; key_shown 'НОВЫЙ TOKEN_ENC_KEY'; [[ -z "$shown" ]] || printf '%s\n' "${1:-$shown}" >&7; finish
}
rotate "не тот ключ" && fail "смена ключа без подтверждения"
start "\n" --rotate-token-key; key_shown 'ПРЕЖНИЙ TOKEN_ENC_KEY'; [[ "$shown" == "$oldtok" ]] || fail "несохраненный прежний ключ не показан"
finish && fail "смена ключа без сохраненного прежнего"
[[ "$(tok_of TOKEN_ENC_KEY)" == "$oldtok" && -z "$(tok_of TOKEN_ENC_KEY_PREV)" ]] || fail "неподтвержденный ключ записан"
touch "$T/rewrap-fail"; rotate && fail "сбой перешифровки принят"
newtok=$shown; [[ "$(tok_of TOKEN_ENC_KEY)" == "$newtok" && "$(tok_of TOKEN_ENC_KEY_PREV)" == "$oldtok" ]] || fail "при сбое перешифровки не остались оба ключа"
[[ ! -e "$T/oldjob" ]] || fail "смена не дождалась службы, начатой с прежним ключом"
rm "$T/rewrap-fail"
# кто-то продолжает писать прежним ключом: контрольный проход не ноль, прежний ключ остается
touch "$T/late-write"; refuse 'перешифровка не закончена' "" --rotate-token-key; rm "$T/late-write"
[[ "$(tok_of TOKEN_ENC_KEY_PREV)" == "$oldtok" ]] || fail "прежний ключ убран до конца перешифровки"
setup --rotate-token-key </dev/null || fail "продолжение смены ключа"
[[ "$(tok_of TOKEN_ENC_KEY)" == "$newtok" && -z "$(tok_of TOKEN_ENC_KEY_PREV)" ]] || fail "продолжение сменило ключ еще раз или не убрало прежний"
[[ "$(pgq "SELECT count(*) FROM enc WHERE k='$oldtok'" echo)" == 0 && "$(pgq "SELECT count(*) FROM enc WHERE k='$newtok'" echo)" -ge 3 ]] || fail "поля не перешифрованы"
cmp -s "$T/api-token" "$E/token.env" || fail "API не перезапущен с новым ключом"
[[ "$(nsets)" == 4 ]] || fail "после смены ключа нет свежей копии"
grep -q 'ВНИМАНИЕ: 1 из ' "$T/out" || fail "нет предупреждения о полях, нечитаемых до смены"
[[ "$(stat -c %a "$E/token.env")" == 640 ]] || fail "права token.env"

# --- 6а. рубежи смены ключа (Issue #1349) ---
cur=$newtok
rotate_from() {  # rotate_from: то же, что rotate, но прежний ключ это cur
  start "$cur\n" --rotate-token-key; key_shown 'НОВЫЙ TOKEN_ENC_KEY'; [[ -z "$shown" ]] || printf '%s\n' "$shown" >&7; finish
}
# token.env изменился, пока человек отвечал на вопросы: сменен сам ключ или появился второй
for change in "TOKEN_ENC_KEY=$(newkey)\n" "TOKEN_ENC_KEY=$cur\nTOKEN_ENC_KEY_PREV=$(newkey)\n"; do
  start "$cur\n" --rotate-token-key; key_shown 'НОВЫЙ TOKEN_ENC_KEY'
  printf '%b' "$change" > "$E/token.env"; cp "$E/token.env" "$T/token.changed"
  printf '%s\n' "$shown" >&7; finish && fail "смена ключа по изменившемуся token.env принята"
  grep -q 'изменился во время смены' "$T/out" || fail "нет отказа на изменившийся token.env"
  cmp -s "$E/token.env" "$T/token.changed" || fail "отказ переписал token.env"
  printf 'TOKEN_ENC_KEY=%s\n' "$cur" > "$E/token.env"
done
# после удаления прежнего ключа читается не все (запись прежним ключом) или проверка не выполнена: прежний ключ возвращается
for broken in stale-write check-broken; do
  printf '%s' "$cur" > "$T/$broken"
  rotate_from && fail "прежний ключ убран, хотя без него читается не все ($broken)"
  grep -q 'прежний ключ возвращен' "$T/out" || fail "нет сообщения о возврате прежнего ключа ($broken)"
  [[ "$(tok_of TOKEN_ENC_KEY)" != "$cur" && "$(tok_of TOKEN_ENC_KEY_PREV)" == "$cur" ]] || fail "прежний ключ не возвращен ($broken)"
  cmp -s "$T/api-token" "$E/token.env" || fail "API не перезапущен с обоими ключами ($broken)"
  rm "$T/$broken"; cur=$(tok_of TOKEN_ENC_KEY)
  setup --rotate-token-key </dev/null || fail "продолжение после возврата ключа ($broken)"
  [[ -z "$(tok_of TOKEN_ENC_KEY_PREV)" ]] || fail "прежний ключ остался после продолжения ($broken)"
done
# API не отвечает после перезапуска: смена останавливается с обоими ключами; отвечающий не с первого раза дожидаются
touch "$T/api-dead"; rotate_from && fail "смена ключа при молчащем API"
grep -q 'API не ответил после перезапуска. Действуют оба ключа' "$T/out" || fail "нет отказа на молчащий API"
[[ "$(tok_of TOKEN_ENC_KEY_PREV)" == "$cur" ]] || fail "прежний ключ убран при молчащем API"
rm "$T/api-dead"; cur=$(tok_of TOKEN_ENC_KEY); echo 3 > "$T/health-slow"
setup --rotate-token-key </dev/null || fail "API, ответивший с четвертого раза, принят за молчащий"
[[ ! -e "$T/health-slow" && -z "$(tok_of TOKEN_ENC_KEY_PREV)" ]] || fail "ответа API не дожидались"
touch "$T/api-dead-after"; rotate_from && fail "молчащий после смены API не замечен"
grep -q 'ключ уже сменен, проверьте службу' "$T/out" || fail "нет отказа на молчащий после смены API"
rm "$T/api-dead-after"

# --- 7. прежний ключ потерян навсегда: новый только по явному подтверждению, завершение идет с предупреждением ---
new_server
start "$S3$agekey\nключа нет\n" --restore --set "${sets[1]}" --token-key-lost
key_shown 'НОВЫЙ TOKEN_ENC_KEY'; printf '%s\n\n' "$shown" >&7; finish || fail "--restore --token-key-lost"
[[ "$(tok_of TOKEN_ENC_KEY)" == "$shown" && "$shown" != "$oldtok" && "$(pgq "SELECT count(*) FROM client" echo_restored)" == 2 ]] || fail "не новый ключ или не выбранный комплект"
deploy; setup --restore-finish </dev/null || fail "--restore-finish при потерянном ключе"
grep -q 'прежний ключ потерян, не читаются 3 из 3' "$T/out" || fail "нет предупреждения о нечитаемых полях"

# --- 8. обычная первая настройка на пустом бакете работает, как раньше; без первой копии таймера нет ---
new_server; mv "$T/remote/backups" "$T/remote.old"
touch "$T/copy-fail"
start "$S3"; key_shown 'ПРИВАТНЫЙ КЛЮЧ AGE'; printf '%s\n' "$shown" >&7; finish && fail "первая настройка без копии принята"
grep -q 'первая копия не прошла' "$T/out" || fail "нет отказа первой копии"
[[ ! -e "$T/timer" ]] || fail "таймер копий включен раньше первой копии"
rm "$T/copy-fail"
start ""; key_shown 'TOKEN_ENC_KEY'; printf '%s\n\n' "$shown" >&7; finish || fail "первая настройка"
# повтор на пустой базе со своей же копией в бакете проходит, и без отметки проверки хранилища тоже
rm -f "$T/srv/bk/echo/remote-ok"; /usr/bin/sleep 1.2
printf '\n' | setup || fail "повтор настройки на пустой базе отвергнут"
[[ -e "$T/timer" && "$(tok_of TOKEN_ENC_KEY)" == "$shown" && "$(nsets)" == 2 ]] || fail "первая настройка: таймер, ключ или копия"
echo "launch-setup: все проверки прошли"
