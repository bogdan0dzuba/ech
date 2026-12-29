#!/bin/bash
# Разовая настройка запуска кабинета на сервере (Issue #18, #34, #48; docs/LAUNCH-CABINET.md). Запускает владелец от root.
# Безопасно повторять. Bootstrap НЕ повторяет. Не открывает порты, не трогает SSH, Caddy, базу и данные.
# Что делает: ставит age и rclone, root-скрипты echo-ctl и echo-backup, unit-файлы API и копий, правило sudo для echo-ctl,
# настраивает копии в Beget S3 (ключи S3 спрашивает скрытым вводом), проверяет полный круг копия-восстановление,
# создает ключ шифрования токенов TOKEN_ENC_KEY. Два ключа (age и токенов) показывает ОДИН раз: сохраните в менеджер паролей.
# Режимы (Issue #631, порядок действий в docs/BACKUP.md):
#   (без параметров)       первый запуск или повтор на работающем сервере
#   --restore [--set МЕТКА] [--token-key-lost]   новый сервер вместо потерянного: прежние ключи и копия из хранилища; новых ключей не создает,
#                          таймер копий не включает
#   --restore-finish       после выката релиза: проверить ключ, сделать восстановленную базу боевой, первая копия, включить таймер
#   --rotate-token-key     сменить TOKEN_ENC_KEY (плановая смена или утечка)
set +x
set -Eeuo pipefail
umask 077
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin DEBIAN_FRONTEND=noninteractive

fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }
trap 'printf "Настройка остановлена на строке %s. Проверьте причину, затем можно запустить снова.\n" "$LINENO" >&2' ERR

mode=setup; set_id=latest; key_lost=0
case "${1:-}" in
  --restore)
    mode=restore; shift
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --set) [[ "${2:-}" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || fail "--set: метка комплекта вида ГГГГММДДTЧЧММССZ"; set_id=$2; shift 2 ;;
        --token-key-lost) key_lost=1; shift ;;
        *) fail "неизвестный параметр: $1" ;;
      esac
    done ;;
  --restore-finish) mode=finish; shift ;;
  --rotate-token-key) mode=rotate; shift ;;
  --dry-run)
    cat <<'PLAN'
План (изменения не выполняются):
- Установить пакеты age и rclone.
- Положить /opt/echo/bin/echo-ctl и /opt/echo/bin/echo-backup (root), unit-файлы echo-api, echo-backup, правило sudo для echo-ctl.
- Если нет /etc/echo/backup.env: спросить данные хранилища Beget S3 (ключи скрытым вводом), создать ключ age,
  проверить круг копия-шифрование-S3-скачивание-восстановление-сверка, один раз показать приватный ключ age и сверить его с тем, что вы вставите обратно, затем сделать первую копию.
- Если нет /etc/echo/token.env: создать TOKEN_ENC_KEY (root:echo, 0640), показать один раз и сверить с тем, что вы вставите обратно.
- Спросить ваш логин на Яндексе (не секрет): клиент «Echo AI» и allowlist регистрации.
- Включить таймер копий (ежедневно 02:30) и службу echo-api (запуск только после миграций).
Сервер потерян и нужен новый: --restore, затем выкат, затем --restore-finish (docs/BACKUP.md, «Полная потеря сервера»).
PLAN
    exit 0 ;;
  "") ;;
  *) fail "неизвестный параметр" ;;
esac
[[ $# -eq 0 ]] || fail "лишние параметры"
[[ $(id -u) -eq 0 ]] || fail "нужен root"
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 26.04 ]] || fail "требуется Ubuntu 26.04"
[[ -t 0 ]] || fail "нужен интерактивный терминал: скрипт спрашивает ключи хранилища"
id echo-deploy >/dev/null 2>&1 && id echo >/dev/null 2>&1 || fail "нет пользователей echo-deploy и echo (сначала bootstrap)"
[[ -f /etc/echo/database.env && -x /opt/echo/bin/deploy-switch ]] || fail "сервер не настроен bootstrap-ом"
src=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
for f in deploy-switch echo-ctl echo-backup echo-api.service echo-backup.service echo-backup.timer sudoers-echo-deploy; do [[ -f "$src/$f" ]] || fail "рядом нет $f (нужен весь каталог ops)"; done
bash -n "$src/echo-ctl"; bash -n "$src/echo-backup"; bash -n "$src/deploy-switch"; visudo -cf "$src/sudoers-echo-deploy" >/dev/null
for d in /opt/echo /opt/echo/bin; do
  [[ -d "$d" && ! -L "$d" && $(stat -c '%u' "$d") == 0 && $(stat -c '%a' "$d") =~ ^[0-7][0-5][0-5]$ ]] || fail "$d должен принадлежать root и быть закрыт для записи другим"
done
install -d -m 0700 -o root -g root /run/echo
exec 9>/run/echo/echo-launch-setup.lock
flock -n 9 || fail "уже выполняется"
# Приватный ключ age от запуска, убитого без ловушки (SIGKILL, нехватка памяти, Issue #1349): затирается здесь, под блокировкой, живых запусков нет.
# /dev/shm доступен на запись всем: берутся только обычные файлы root, чужие файлы и ссылки не трогаются.
for f in /dev/shm/echo-age-key.*; do
  [[ -f "$f" && ! -L "$f" && -O "$f" ]] || continue
  shred -u -- "$f" 2>/dev/null || rm -f -- "$f"
  log "Убран приватный ключ age, оставшийся от прерванного запуска: $f"
done

# --- Восстановление после потери сервера и смена ключа (Issue #631) ---
mark=/etc/echo/restore-pending                  # пока этот файл есть без switched=1, echo-backup run отказывает: пустая база не вытеснит копии
restored_db=echo_restored
restored_files=/var/backups/echo-restored-files
tok=/etc/echo/token.env
ebk=/opt/echo/bin/echo-backup
mark_get() { sed -n "s/^$1=//p" "$mark" 2>/dev/null | tail -n 1; }
mark_set() {  # mark_set ИМЯ ЗНАЧЕНИЕ: строка маркера, замена целым файлом
  { grep -v "^$1=" "$mark" 2>/dev/null || true; printf '%s=%s\n' "$1" "$2"; } | install -T -m 0600 -o root -g root /dev/stdin "$mark.tmp"
  mv -T -- "$mark.tmp" "$mark"
}
sql() { runuser -u postgres -- env PGOPTIONS='-c search_path=pg_catalog,pg_temp' psql -X -qAt -v ON_ERROR_STOP=1 -d "$1" -c "$2"; }
db_exists() { [[ "$(sql postgres "SELECT 1 FROM pg_database WHERE datname='$1'")" == 1 ]]; }
db_tables() { sql "$1" "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')"; }
token_line() { sed -n "s/^$1=//p" "$tok" | tail -n 1; }
token_ok() { [[ "$1" =~ ^[A-Za-z0-9_+/-]{43}=?$ ]]; }   # 32 байта в base64 или base64url, как принимает crypto.py
token_write() {  # token_write КЛЮЧ [ПРЕЖНИЙ]: файл заменяется целиком
  { printf 'TOKEN_ENC_KEY=%s\n' "$1"; [[ -z "${2:-}" ]] || printf 'TOKEN_ENC_KEY_PREV=%s\n' "$2"; } | install -T -m 0640 -o root -g echo /dev/stdin "$tok.pending"
  mv -T -- "$tok.pending" "$tok"
}
new_token_key() { head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '='; }
set_epoch() { date -u -d "${1:0:4}-${1:4:2}-${1:6:2} ${1:9:2}:${1:11:2}:${1:13:2}" +%s; }
rel_api=""; rel_bin=""; rel_url=""
release_ready() {  # каталог api, python и адрес базы текущего релиза; вызывать до release_py и не в подоболочке, чтобы отказ остановил скрипт
  local cur
  cur=$(basename "$(readlink -f /opt/echo/current 2>/dev/null || true)")
  [[ "$cur" =~ ^[0-9a-f]{40}$ ]] || fail "нет текущего релиза: сначала выкат"
  rel_api=/opt/echo/releases/$cur/api
  [[ -f "$rel_api/requirements.lock" ]] || fail "в релизе $cur нет api"
  rel_bin=/opt/echo/venvs/$(sha256sum "$rel_api/requirements.lock" | cut -c1-40)/bin/python
  [[ -x "$rel_bin" ]] || fail "нет окружения Python релиза $cur: сначала «Запуск API», действие install-api"
  rel_url=$(sed -n 's/^DATABASE_URL=//p' /etc/echo/database.env)
  [[ "$rel_url" =~ ^postgresql\+psycopg://echo_app:[a-f0-9]{64}@127\.0\.0\.1:5432/echo$ ]] || fail "неожиданный формат /etc/echo/database.env"
}
release_py() {  # release_py БАЗА аргументы...: python текущего релиза от пользователя echo; ключи и пароль базы только в окружении процесса
  local db=$1 line; shift
  ( while IFS= read -r line || [[ -n "$line" ]]; do
      [[ ! "$line" =~ ^TOKEN_ENC_KEY(_PREV)?=[A-Za-z0-9_+/=-]{43,88}$ ]] || export "${line?}"
    done < "$tok"
    export DATABASE_URL="${rel_url%/echo}/$db" PYTHONPATH="$rel_api" PYTHONDONTWRITEBYTECODE=1 HOME=/var/lib/echo
    exec runuser -u echo -m -- /bin/sh -c 'cd "$1" && shift && exec "$@"' sh "$rel_api" "$rel_bin" "$@" 8>&- 9>&- )
}
unreadable=""; fields=""
count_unreadable() {  # count_unreadable БАЗА: в fields сколько зашифрованных полей прочитано или нет, в unreadable сколько не читается ключами token.env; проверка не выполнена: остановка
  local out rc=0
  out=$(release_py "$1" -m echo_api.backup_check 2>&1) || rc=$?
  fields=$(sed -n 's/^[a-z_]*: проверено \([0-9]*\), нечитаемых [0-9]*$/\1/p' <<< "$out" | awk '{s+=$1} END{print s+0}')
  unreadable=$(sed -n 's/^[a-z_]*: проверено [0-9]*, нечитаемых \([0-9]*\)$/\1/p' <<< "$out" | awk '{s+=$1} END{print s+0}')
  case "$rc" in
    0|1) (( fields > 0 )) && { (( rc == 0 && unreadable == 0 )) || (( rc == 1 && unreadable > 0 )); } && return 0 ;;
    3) [[ "$out" != *"в базе нет зашифрованных значений"* ]] || return 0 ;;
  esac
  sed -E 's#(postgresql[^ ]*://)[^ ]*#\1***#' <<< "$out" >&2
  fail "проверка зашифрованных полей базы $1 не выполнена (код $rc). Если в выводе ошибка базы, схема копии не совпала с кодом: выкатите тот же релиз, что работал до аварии"
}
ctl_lock() {  # общая блокировка с echo-ctl: миграции, запуск API и доставки в это время не идут
  exec 8>/run/echo/echo-ctl.lock
  flock -w 900 8 || fail "другая команда echo-ctl еще выполняется"
}
# --- конец раздела ---

if [[ "$mode" == setup || "$mode" == rotate ]] && [[ -e "$mark" || -L "$mark" ]]; then
  fail "идет восстановление сервера ($mark): продолжите --restore или --restore-finish (docs/BACKUP.md, «Полная потеря сервера»)"
fi
if [[ "$mode" == restore ]]; then
  [[ "$(mark_get switched)" != 1 ]] || fail "восстановленная база уже боевая: осталось --restore-finish"
  n=$(db_tables echo) || fail "база echo не читается"
  [[ "$n" == 0 ]] || fail "в базе echo есть таблицы ($n): восстановление идет только на новый сервер с пустой базой (что делать: docs/BACKUP.md, «Полная потеря сервера»)"
  # Маркер ставится раньше всего остального: с этого момента копии на сервере не делаются (аудит A5-04)
  [[ -e "$mark" ]] || mark_set started "$(date -u +%FT%TZ)"
  systemctl disable --now echo-backup.timer >/dev/null 2>&1 || true
fi

if [[ "$mode" == setup || "$mode" == restore ]]; then
log "1/6. Пакеты age и rclone"
apt-get -o Acquire::Retries=3 -o DPkg::Lock::Timeout=120 update -qq
apt-get -o DPkg::Lock::Timeout=120 install -y -qq --no-install-recommends age rclone python3-venv >/dev/null
command -v age >/dev/null && command -v age-keygen >/dev/null && command -v rclone >/dev/null || fail "age или rclone не установились"

log "2/6. Скрипты, unit-файлы, sudo"
put() { local f=$1 dest=$2 mode=$3; [[ ! -L "$dest" ]] || fail "симлинк: $dest"; install -T -m "$mode" -o root -g root "$src/$f" "$dest"; }
put deploy-switch /opt/echo/bin/deploy-switch 0755   # та же версия из репозитория, что ставит bootstrap (шебанг /bin/bash, блокировка в /run/echo)
put echo-ctl /opt/echo/bin/echo-ctl 0755
put echo-backup /opt/echo/bin/echo-backup 0755
put echo-api.service /etc/systemd/system/echo-api.service 0644
put echo-backup.service /etc/systemd/system/echo-backup.service 0644
put echo-backup.timer /etc/systemd/system/echo-backup.timer 0644
tmp=$(mktemp -d); trap 'rm -rf -- "$tmp"; printf "Настройка остановлена на строке %s.\n" "$LINENO" >&2' ERR; trap 'rm -rf -- "$tmp"' EXIT
install -m 0440 -o root -g root "$src/sudoers-echo-deploy" "$tmp/sudoers"
visudo -cf "$tmp/sudoers" >/dev/null
install -T -m 0440 -o root -g root "$tmp/sudoers" /etc/sudoers.d/echo-deploy
visudo -c >/dev/null
if runuser -u echo-deploy -- sudo -n /usr/bin/id >/dev/null 2>&1; then fail "echo-deploy получил лишние права sudo"; fi
runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl status >/dev/null 2>&1 || fail "echo-deploy не может запускать echo-ctl через sudo (правило не сработало)"
if runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl nonsense >/dev/null 2>&1; then fail "echo-ctl принял неизвестную команду"; fi
install -d -m 0755 -o root -g root /opt/echo/venvs
[[ -d /var/lib/echo/clients && ! -L /var/lib/echo/clients ]] || fail "нет /var/lib/echo/clients (создает bootstrap) или это симлинк: root не создает каталоги внутри /var/lib/echo, им владеет служба"
systemctl daemon-reload
fi

# Подтверждение сохранения ключа: владелец вставляет сохраненный ключ обратно (ввод скрыт), скрипт сверяет.
# Опечатка при переносе в менеджер паролей иначе обнаружилась бы только при аварии.
# confirm_key ИМЯ КОМАНДА_СВЕРКИ: КОМАНДА_СВЕРКИ получает введенную строку первым аргументом, код 0 = совпало.
confirm_key() {
  local name=$1 check=$2 typed n=0
  while (( n < 5 )); do
    n=$((n+1))
    read -r -s -p "Вставьте сохраненный $name еще раз (ввод скрыт; show покажет ключ снова): " typed; echo
    [[ "$typed" == show ]] && return 2
    if "$check" "$typed"; then return 0; fi
    log "Не совпало с ключом на сервере: проверьте, что в менеджере паролей сохранен ровно этот ключ."
    return 2
  done
  return 1
}
check_age() { [[ -n "$1" && "$(printf '%s\n' "$1" | age-keygen -y 2>/dev/null)" == "$recipient" ]]; }
check_tok() { [[ -n "$1" && "$1" == "$key" ]]; }
show_and_confirm() {  # show_and_confirm ЗАГОЛОВОК ИМЯ ЗНАЧЕНИЕ_ДЛЯ_ПОКАЗА ФУНКЦИЯ_СВЕРКИ
  local rc tries=0
  while (( tries < 5 )); do
    tries=$((tries+1))
    printf '\n==== %s ====\n%s\n==== конец ключа ====\n' "$1" "$3"
    rc=0; confirm_key "$2" "$4" || rc=$?
    [[ $rc == 0 ]] && return 0
    [[ $rc == 1 ]] && return 1
  done
  return 1
}

pending=/etc/echo/backup.env.pending
conf=/etc/echo/backup.env
confirmed=/var/backups/echo/key-confirmed

ask_storage() {  # данные хранилища скрытым вводом: endpoint, bucket, region, keyid, secret
  read -r -p "Адрес S3 (https://...): " endpoint
  read -r -p "Имя бакета: " bucket
  read -r -p "Регион (Enter, если не нужен): " region
  read -r -s -p "ID ключа доступа (ввод скрыт): " keyid; echo
  read -r -s -p "Секретный ключ доступа (ввод скрыт): " secret; echo
  [[ "$endpoint" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || fail "адрес S3 должен быть вида https://host"
  [[ "$bucket" =~ ^[a-z0-9][a-z0-9.-]{2,62}$ ]] || fail "неверное имя бакета"
  [[ -z "$region" || "$region" =~ ^[A-Za-z0-9-]{1,30}$ ]] || fail "неверный регион"
  [[ "$keyid" =~ ^[A-Za-z0-9_.-]{4,128}$ && "$secret" =~ ^[A-Za-z0-9_./+=-]{8,200}$ ]] || fail "ключи в неожиданном формате"
}
write_storage() {  # настройки копий во временный файл $pending; ключи из памяти убираются
  {
    printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_S3_ENDPOINT=%s\nBACKUP_S3_BUCKET=%s\n' "$recipient" "$endpoint" "$bucket"
    [[ -z "$region" ]] || printf 'BACKUP_S3_REGION=%s\n' "$region"
    printf 'BACKUP_S3_KEY_ID=%s\nBACKUP_S3_SECRET=%s\n' "$keyid" "$secret"
  } | install -T -m 0600 -o root -g root /dev/stdin "$pending"
  unset keyid secret
}

key_prev=""; key_kind=""
ask_token_key() {  # прежний TOKEN_ENC_KEY скрытым вводом, только в память (пишет put_token_key); без него восстановление не идет: новый ключ сделал бы все подключения клиентов нечитаемыми
  local typed
  key_prev=""
  if (( key_lost )); then
    log "ВНИМАНИЕ: --token-key-lost. Создается НОВЫЙ ключ: клиенты подключат Яндекс, Google, WordPress и другие доступы заново, люди с паролем войдут по коду из письма, админы со вторым фактором войдут по коду восстановления или после сброса (docs/ADMIN.md)."
    read -r -p "Прежнего TOKEN_ENC_KEY точно нет? Напишите: ключа нет: " typed
    [[ "$typed" == "ключа нет" ]] || fail "не подтверждено, ничего не создано"
    key=$(new_token_key); [[ ${#key} -eq 43 ]] || fail "ключ создан неверно"
    show_and_confirm "НОВЫЙ TOKEN_ENC_KEY (показывается один раз)" "TOKEN_ENC_KEY" "$key" check_tok || fail "ключ не подтвержден: файл не создан, запустите снова"
    key_kind=lost
  else
    read -r -s -p "Прежний TOKEN_ENC_KEY из менеджера паролей (ввод скрыт): " key; echo
    [[ -n "$key" ]] || fail "без прежнего TOKEN_ENC_KEY восстановление не идет: найдите ключ. Если он потерян навсегда, запустите с --token-key-lost"
    token_ok "$key" || fail "это не похоже на TOKEN_ENC_KEY (43 знака)"
    # Копия, снятая при незаконченной смене ключа, содержит поля под обоими ключами
    read -r -s -p "Второй TOKEN_ENC_KEY, если смена ключа не была закончена: первым введен новый, здесь старый (ввод скрыт; Enter, если нет): " typed; echo
    [[ -z "$typed" ]] || token_ok "$typed" || fail "второй ключ не похож на TOKEN_ENC_KEY (43 знака)"
    [[ "$typed" == "$key" ]] || key_prev=$typed
    unset typed
    key_kind=given
  fi
}
put_token_key() {  # token.env из ответов ask_token_key; отметка key значит «этот token.env записан восстановлением»
  mark_set key "$key_kind"; token_write "$key" "$key_prev"; unset key; key_prev=""
}

restore_server() {  # --restore: прежние ключи и копия из хранилища в отдельную базу и каталог; боевой она станет в --restore-finish
  local typed n label ts
  ts=$(date -u +%Y%m%dT%H%M%SZ)
  if [[ "$(mark_get restored)" == 1 ]]; then
    # Сам маркер уборка не удаляет: на нем держится отказ echo-backup run, иначе копия пустой базы стала бы последней в хранилище.
    # Явно назван другой комплект (сумма прежнего не сошлась с журналом GitHub, Issue #410): молча оставить прежний нельзя
    if [[ "$set_id" != latest && "$set_id" != "$(mark_get set)" ]]; then
      [[ "$(mark_get switched)" != 1 ]] || fail "комплект $(mark_get set) уже стал боевым: другой комплект этим скриптом не поставить"
      fail "уже восстановлен другой комплект: $(mark_get set). Чтобы отказаться от него (копия в хранилище цела), уберите его и запустите снова: runuser -u postgres -- dropdb --if-exists $restored_db; rm -rf -- $restored_files; sed -i -e '/^restored=/d' -e '/^set=/d' $mark"
    fi
    log "Комплект $(mark_get set) уже восстановлен в базу $restored_db. Можно ввести TOKEN_ENC_KEY заново, если он был не тот."
    ask_token_key; put_token_key
    return 0
  fi
  if db_exists "$restored_db" || [[ -e "$restored_files" ]]; then
    fail "остались база $restored_db или каталог $restored_files от прерванного восстановления (копия в хранилище цела). Уберите их и запустите снова: runuser -u postgres -- dropdb --if-exists $restored_db; rm -rf -- $restored_files"
  fi
  # Настройки и ключи этого сервера не трогаются, пока не получены все ответы и копия не восстановлена: запуск по ошибке их не ломает (#1349)
  rm -f -- "$pending" "$tok.pending"
  log "Нужны данные ПРЕЖНЕГО хранилища копий и два прежних ключа из менеджера паролей: приватный ключ age и TOKEN_ENC_KEY."
  ask_storage
  keyfile=$(mktemp /dev/shm/echo-age-key.XXXXXX)
  # shellcheck disable=SC2317,SC2329
  abort_restore() { shred -u "$keyfile" 2>/dev/null || rm -f "$keyfile"; rm -f -- "$pending" "$tok.pending"; rm -rf -- "$tmp"; }
  trap abort_restore EXIT; trap 'exit 130' INT TERM HUP
  read -r -s -p "Приватный ключ age, строка AGE-SECRET-KEY-... (ввод скрыт): " typed; echo
  [[ -n "$typed" ]] || fail "без прежнего приватного ключа age копии не расшифровать: новый ключ не создается"
  printf '%s\n' "$typed" > "$keyfile"; unset typed
  recipient=$(age-keygen -y "$keyfile" 2>/dev/null) || fail "это не приватный ключ age"
  [[ "$recipient" =~ ^age1[a-z0-9]{50,}$ ]] || fail "в ключе age не одна строка"
  write_storage
  label=$("$ebk" --conf "$pending" sets) || fail "список копий не получен: проверьте адрес, бакет и ключи хранилища"
  [[ -n "$label" ]] || fail "в хранилище нет завершенных комплектов копий: проверьте бакет"
  log "Комплекты в хранилище (новые сверху, время UTC):"; head -n 5 <<< "$label"
  if [[ "$set_id" == latest ]]; then
    set_id=$(head -n 1 <<< "$label")
    [[ "$set_id" != *" "* ]] || fail "новейшая метка из будущего: у потерянного или этого сервера неверные часы. Проверьте время (timedatectl), уберите комплекты «из будущего» в панели хранилища (docs/BACKUP.md, «Часы») или укажите комплект явно: --restore --set МЕТКА"
  fi
  log "Восстанавливаю комплект $set_id (ему $(( ($(date -u +%s) - $(set_epoch "$set_id")) / 3600 )) ч)."
  ask_token_key
  "$ebk" --conf "$pending" restore-set "$set_id" "$keyfile" "$restored_db" "$restored_files" > "$tmp/digest" || fail "комплект $set_id не восстановлен (причина выше)"
  n=$(db_tables "$restored_db"); (( n > 0 )) || fail "в восстановленной базе нет таблиц"
  log "Восстановлено таблиц: $n, строк: $(awk '{s+=$2} END{print s+0}' "$tmp/digest")."
  # Прежние ключи подошли. Настройка с новыми ключами, сделанная на этом сервере по ошибке, не удаляется, а откладывается: базы у нее нет (проверено выше)
  [[ -z "$(mark_get key)" ]] || rm -f -- "$tok"   # записан прерванным --restore: заменяется введенным сейчас
  for typed in "$conf" "$tok"; do
    [[ ! -e "$typed" ]] || { mv -T -- "$typed" "$typed.before-restore-$ts"; log "Прежний $typed этого сервера отложен: $typed.before-restore-$ts"; }
  done
  rm -f -- "$confirmed"   # вместе с настройкой и до selftest: тот пишет отметку восстановления уже для прежнего ключа age
  # Секрет меток публикатора: без него уже вышедшие посты не опознать (решение 74)
  if [[ -f "$restored_files/publisher.env" ]]; then
    [[ "$(wc -l < "$restored_files/publisher.env")" == 1 ]] && grep -qE '^ECHO_MARKER_SECRET=[A-Za-z0-9_-]{43}$' "$restored_files/publisher.env" || fail "publisher.env в копии неожиданного вида"
    if [[ -e /etc/echo/publisher.env ]] && ! cmp -s "$restored_files/publisher.env" /etc/echo/publisher.env; then
      mv -T -- /etc/echo/publisher.env "/etc/echo/publisher.env.before-restore-$ts"; log "Секрет публикатора этого сервера отложен: publisher.env.before-restore-$ts"
    fi
    install -T -m 0640 -o root -g echo "$restored_files/publisher.env" /etc/echo/publisher.env
  else
    log "ВНИМАНИЕ: в копии нет publisher.env: если публикатор работал, вышедшие посты не опознаются (docs/BACKUP.md)"
  fi
  # Полный круг копий прежним ключом: дает отметку восстановления, без которой echo-ctl не запустит API
  "$ebk" --conf "$pending" selftest "$keyfile" || fail "проверка копий на новом сервере не прошла (см. выше)"
  mv -T -- "$pending" "$conf"
  "$ebk" confirm-key
  put_token_key
  mark_set set "$set_id"; mark_set restored 1
  shred -u "$keyfile" 2>/dev/null || rm -f "$keyfile"
  trap 'rm -rf -- "$tmp"' EXIT; trap - INT TERM HUP
}

finish_restore() {  # --restore-finish: проверка ключа, переключение баз, файлы, запрет публикатора, первая копия, таймер
  local set_done n old typed
  [[ -f "$mark" && ! -L "$mark" && "$(mark_get restored)" == 1 ]] || fail "нечего заканчивать: сначала --restore"
  set_done=$(mark_get set); set_epoch "$set_done" >/dev/null || fail "в $mark нет метки комплекта"
  release_ready
  ctl_lock
  if [[ "$(mark_get switched)" != 1 ]]; then
    if db_exists "$restored_db"; then
      n=$(db_tables echo) || fail "база echo не читается"
      [[ "$n" == 0 ]] || fail "в базе echo появились таблицы ($n): миграции до переключения не запускают (docs/BACKUP.md, «Полная потеря сервера»)"
      log "Проверяю, что TOKEN_ENC_KEY читает подключения клиентов из копии"
      count_unreadable "$restored_db"
      if (( unreadable > 0 )); then
        if [[ "$(mark_get key)" == lost ]]; then
          log "ВНИМАНИЕ: прежний ключ потерян, не читаются $unreadable из $fields полей: клиентам подключать доступы заново."
        else
          (( unreadable < fields )) || fail "ключ не читает ни одного из $fields зашифрованных полей: в token.env не тот TOKEN_ENC_KEY. Введите прежний ключ: --restore; ничего не переключено"
          # часть полей могла испортиться еще до аварии: верный ключ не должен упираться в отказ навсегда
          log "ВНИМАНИЕ: ключ не читает $unreadable из $fields полей. Если смена ключа не была закончена, запустите --restore и введите оба ключа. Если поля не читались и до аварии, можно продолжать: эти доступы клиенты подключат заново."
          read -r -p "Продолжить с нечитаемыми полями? Напишите: продолжить: " typed || true
          [[ "$typed" == продолжить ]] || fail "не подтверждено, ничего не переключено"
        fi
      elif (( fields == 0 )); then log "Зашифрованных полей в копии нет, ключ проверить не на чем."
      else log "Прочитаны все $fields полей."; fi
      systemctl stop echo-api.service >/dev/null 2>&1 || true
      # Файлы распаковывает пользователь echo: root не пишет в каталог, которым владеет служба
      set -- clients; [[ ! -d "$restored_files/admin" ]] || set -- clients admin
      tar -C "$restored_files" -cf - "$@" | runuser -u echo -- /bin/sh -c 'umask 027; exec tar -C /var/lib/echo --no-overwrite-dir --no-same-permissions -xf -' || fail "файлы клиентов не перенесены"
      old=echo_empty_$(date -u +%Y%m%d%H%M%S)
      runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 -1 -d postgres -c "ALTER DATABASE echo RENAME TO $old" -c "ALTER DATABASE $restored_db RENAME TO echo" \
        || fail "базы не переключены (к ним есть подключения?): остановите службы echo-* и запустите снова"
      log "Восстановленная база стала боевой; пустая осталась под именем $old."
    fi
    n=$(db_tables echo) || fail "база echo не читается"
    (( n > 0 )) || fail "в базе echo нет таблиц, а $restored_db нет: восстановление не завершить, начните с --restore (уберите $mark)"
    # Посты, вышедшие после копии, базе не известны: публикатор молчит до сверки человеком (решения 86, 1259)
    release_py echo -m echo_api.publishing restore-hold --since "$(date -u -d "@$(set_epoch "$set_done")" +%FT%T+00:00)" || fail "запрет публикатора не включен"
    mark_set switched 1
  fi
  log "Первая копия нового сервера"
  "$ebk" run || fail "копия не прошла: исправьте причину и запустите --restore-finish снова"
  # Копия боевой базы есть: дальше сервер живет обычным порядком, проверка хранилища таймер уже не держит
  systemctl enable --now echo-backup.timer >/dev/null
  rm -f -- "$mark"
  "$ebk" verify-remote || fail "восстановление закончено, таймер копий включен, но проверка хранилища не прошла. Если в списке ($ebk sets) есть метка «из будущего», уберите этот комплект в панели хранилища и выполните $ebk verify-remote: до этого миграции не пойдут"
  if [[ -n "$(token_line TOKEN_ENC_KEY_PREV)" ]]; then log "Действуют два ключа шифрования: закончите смену, --rotate-token-key."; fi
  log ""
  log "Готово: база и файлы комплекта $set_done боевые, копии идут, публикатор под запретом до сверки."
  log "Дальше по docs/BACKUP.md, «Полная потеря сервера». После проверки кабинета удалите лишнее: $restored_files (данные клиентов) и базу echo_empty_*."
}

restart_api() {  # после смены token.env: перезапуск, если служба работала, и ожидание ответа
  local _
  systemctl is-active -q echo-api.service || return 0
  systemctl restart echo-api.service || return 1
  for _ in $(seq 1 30); do
    if curl -fsS -m 3 -o /dev/null http://127.0.0.1:8000/health 2>/dev/null; then return 0; fi
    sleep 1
  done
  return 1
}
wait_old_jobs() {  # разовые службы, начатые с прежним ключом, могли бы записать им новое значение уже после перешифровки
  local u id until=$(( SECONDS + 2100 ))
  for u in echo-token-health echo-notify echo-publisher; do
    id=$(systemctl show -p InvocationID --value "$u.service" 2>/dev/null || true)
    while [[ "$(systemctl show -p ActiveState --value "$u.service" 2>/dev/null)" =~ ^(active|activating|deactivating|reloading)$ \
          && "$(systemctl show -p InvocationID --value "$u.service" 2>/dev/null)" == "$id" ]]; do
      (( SECONDS < until )) || fail "служба $u не закончила работу за 35 минут: действуют оба ключа, запустите --rotate-token-key снова"
      log "Жду окончания службы $u"; sleep 10
    done
  done
}

rotate_token_key() {  # --rotate-token-key: новый ключ, перешифровка, копия, прежний ключ убирается с сервера; прерванную смену повторный запуск продолжает
  local old new base out rc=0 left typed fresh=0
  [[ -f "$tok" && ! -L "$tok" && $(stat -c '%U:%G:%a' "$tok") == root:echo:640 ]] || fail "нет $tok (root:echo, 0640)"
  release_ready
  # служба копии типа oneshot во время работы «activating», is-active для нее не годится
  [[ ! "$(systemctl show -p ActiveState --value echo-backup.service 2>/dev/null)" =~ ^(active|activating)$ ]] || fail "идет копия: повторите через несколько минут"
  old=$(token_line TOKEN_ENC_KEY_PREV); new=$(token_line TOKEN_ENC_KEY)
  token_ok "$new" || fail "в $tok нет действующего TOKEN_ENC_KEY"
  if [[ -n "$old" ]]; then
    token_ok "$old" || fail "TOKEN_ENC_KEY_PREV в $tok неверного вида"
    log "Найдена незаконченная смена ключа: продолжаю с того же места, новый ключ прежний."
  else
    old=$new; key=$(new_token_key); [[ ${#key} -eq 43 && "$key" != "$old" ]] || fail "ключ создан неверно"
    # Вопросы человеку до общей блокировки: выкаты и доставки в это время не ждут
    new=$key; key=$old
    read -r -s -p "Прежний TOKEN_ENC_KEY из менеджера паролей, он нужен для старых копий (ввод скрыт; Enter, если не сохранен: будет показан): " typed; echo
    if [[ "$typed" != "$old" ]]; then
      show_and_confirm "ПРЕЖНИЙ TOKEN_ENC_KEY (сохраните: копии, снятые до смены, читаются только им)" "прежний TOKEN_ENC_KEY" "$old" check_tok || fail "прежний ключ не сохранен: ничего не изменено"
    fi
    key=$new
    show_and_confirm "НОВЫЙ TOKEN_ENC_KEY (показывается один раз; прежний не удаляйте)" "новый TOKEN_ENC_KEY" "$key" check_tok || fail "ключ не подтвержден: ничего не изменено"
    unset key typed; fresh=1
  fi
  ctl_lock   # команды echo-ctl, начатые с прежним ключом, закончены
  [[ "$fresh" == 0 || ( "$(token_line TOKEN_ENC_KEY)" == "$old" && -z "$(token_line TOKEN_ENC_KEY_PREV)" ) ]] || fail "$tok изменился во время смены: запустите снова"
  count_unreadable echo; base=$unreadable
  (( base == 0 )) || log "ВНИМАНИЕ: $base из $fields полей не читались и до смены, они такими и останутся."
  [[ "$fresh" == 0 ]] || token_write "$new" "$old"
  restart_api || fail "API не ответил после перезапуска. Действуют оба ключа, данные читаются; разберитесь со службой и запустите снова"
  flock -u 8   # новые команды echo-ctl уже берут оба ключа: выкаты и доставки не ждут старых служб
  wait_old_jobs
  ctl_lock
  log "Перешифровка"
  out=$(release_py echo -m echo_api.rewrap) || rc=$?; log "$out"
  out=$(release_py echo -m echo_api.rewrap) || rc=$?; log "Контрольный проход: $out"
  [[ "$out" == "перешифровано полей: 0, "* ]] || fail "перешифровка не закончена (код $rc): действуют оба ключа, запустите снова"
  log "Прежний ключ убирается с сервера"
  token_write "$new"
  if ! left=$(count_unreadable echo; printf '%s' "$unreadable") || (( left > base )); then
    token_write "$new" "$old"; restart_api || true
    fail "без прежнего ключа читается не все (было нечитаемых $base, стало ${left:-нет данных}): прежний ключ возвращен, запустите снова"
  fi
  restart_api || fail "API не ответил после перезапуска: ключ уже сменен, проверьте службу (journalctl -u echo-api)"
  "$ebk" run && "$ebk" verify-remote || fail "ключ сменен, но свежая копия не прошла: исправьте причину и сделайте копию («Запуск API», backup-run)"
  log ""
  log "Готово: новый TOKEN_ENC_KEY действует, свежая копия сделана."
  log "Прежний ключ храните в менеджере паролей с пометкой «действовал до $(date -u +%d.%m.%Y)» не меньше 70 суток: им зашифрованы поля в копиях, снятых раньше."
}

case "$mode" in
  finish) finish_restore; exit 0 ;;
  rotate) rotate_token_key; exit 0 ;;
esac

if [[ "$mode" == restore ]]; then
log "3/6. Копия из хранилища прежнего сервера"
restore_server
else
log "3/6. Копии базы вне сервера (Beget S3, шифрование age)"
rm -f -- "$pending"
if [[ -f "$conf" && ! -f "$confirmed" ]]; then
  log "Найдена прежняя настройка без подтвержденного ключа: она отброшена, настройка начинается заново."
  rm -f -- "$conf" /var/backups/echo/restore-verified
fi
if [[ -f "$conf" ]]; then
  log "$conf уже есть и ключ подтвержден: настройку хранилища пропускаю"
  # Пустая база, а последняя копия в хранилище снята не этим сервером: backup.env остался от отмененного восстановления (Issue #1349)
  n=$(db_tables echo) || fail "база echo не читается"
  if [[ "$n" == 0 ]]; then
    label=$("$ebk" sets) || fail "список копий в хранилище не получен: проверьте доступ к хранилищу и запустите снова"
    label=$(head -n 1 <<< "$label")
    [[ -z "$label" || "$label" == "$(sed -n 's/.* set=\([0-9TZ]*\) .*/\1/p' /var/backups/echo/last-ok 2>/dev/null)" ]] \
      || fail "база этого сервера пуста, а в хранилище из $conf последнюю копию ($label) снял не он: копии пустой базы вытеснили бы прежние. Прежний сервер потерян: запустите с --restore. Восстановление отменяется: отложите $conf под другое имя и запустите снова (понадобится другой, пустой бакет)"
  fi
  if [[ ! -f /var/backups/echo/remote-ok ]]; then
    log "Первой проверенной копии в хранилище еще нет: делаю ее сейчас"
    "$ebk" run && "$ebk" verify-remote || fail "копия не прошла: исправьте причину (доступ к S3) и запустите снова"
  fi
else
  ask_storage
  keyfile=/dev/shm/echo-age-key.$$
  # Любое прерывание (Ctrl-C, обрыв SSH, ошибка) до подтверждения ключа убирает все следы настройки: копий с потерянным ключом не будет.
  # После подтверждения ключа (backup_done=1) настройка остается: сбой первой копии не должен стирать то, что владелец уже сохранил.
  abort_backup() {
    shred -u "$keyfile" 2>/dev/null || rm -f "$keyfile"
    rm -f -- "$pending"
    if [[ "${backup_done:-0}" != 1 ]]; then rm -f -- "$conf" /var/backups/echo/restore-verified /var/backups/echo/key-confirmed; fi
    rm -rf -- "$tmp"
  }
  trap abort_backup EXIT
  trap 'exit 130' INT TERM HUP
  age-keygen -o "$keyfile" 2>/dev/null
  recipient=$(age-keygen -y "$keyfile")
  write_storage
  # Новый сервер и бакет, где уже есть копии: скорее всего, прежний сервер потерян. Новые ключи и копия пустой базы здесь были бы ошибкой (аудит A5-04)
  n=$(db_tables echo) || fail "база echo не читается"
  if [[ "$n" == 0 ]]; then
    label=$("$ebk" --conf "$pending" sets) || fail "список копий в хранилище не получен: проверьте адрес, бакет и ключи"
    [[ -z "$label" ]] || fail "база этого сервера пуста, а в бакете уже есть копии (последняя: $(head -n 1 <<< "$label")). Прежний сервер потерян: запустите с --restore. Нужен новый кабинет без прежних данных: возьмите другой, пустой бакет"
  fi
  # Пробный круг по отдельному файлу настроек; настоящих копий в хранилище пока нет.
  "$ebk" --conf "$pending" selftest "$keyfile" || fail "проверка копий не прошла (см. сообщения выше); настройка хранилища отменена"
  show_and_confirm "ПРИВАТНЫЙ КЛЮЧ AGE (показывается один раз; без него копии не расшифровать)" "приватный ключ age" "$(grep '^AGE-SECRET-KEY-' "$keyfile")" check_age \
    || fail "ключ не подтвержден: настройка отменена, запустите снова (будет создан новый ключ)"
  mv -T -- "$pending" "$conf"
  "$ebk" confirm-key
  backup_done=1
  "$ebk" run && "$ebk" verify-remote || fail "первая копия не прошла: исправьте и запустите снова (ключ подтвержден, повторять настройку не нужно)"
  shred -u "$keyfile" 2>/dev/null || rm -f "$keyfile"
  trap 'rm -rf -- "$tmp"' EXIT; trap - INT TERM HUP
  log "Копии настроены, восстановление проверено, ключ подтвержден."
fi
systemctl enable --now echo-backup.timer >/dev/null
fi

log "4/6. Ключ шифрования токенов клиентов (TOKEN_ENC_KEY)"
rm -f -- "$tok.pending"
if [[ -f "$tok" ]]; then
  log "$tok уже есть (создается только после подтвержденного сохранения), не меняю"
else
  key=$(new_token_key)
  [[ ${#key} -eq 43 ]] || fail "ключ создан неверно"
  trap 'rm -f -- "$tok.pending"; rm -rf -- "$tmp"' EXIT
  trap 'exit 130' INT TERM HUP
  printf 'TOKEN_ENC_KEY=%s\n' "$key" | install -T -m 0640 -o root -g echo /dev/stdin "$tok.pending"
  show_and_confirm "TOKEN_ENC_KEY (показывается один раз; потеря = клиенты подключают Яндекс заново)" "TOKEN_ENC_KEY" "$key" check_tok \
    || fail "ключ не подтвержден: файл не создан, запустите снова"
  mv -T -- "$tok.pending" "$tok"
  trap 'rm -rf -- "$tmp"' EXIT; trap - INT TERM HUP
  unset key
fi
[[ $(stat -c '%U:%G:%a' "$tok") == root:echo:640 ]] || fail "права $tok неверные"

log "5/6. Первый вход: логин владельца на Яндексе (не секрет; задается только здесь, не через CI)"
pub=/etc/echo/api-public.env
if [[ -f "$pub" ]] && grep -q '^ECHO_SUPERADMIN_YANDEX_LOGIN=' "$pub"; then
  log "$pub уже содержит логин владельца, не меняю"
else
  read -r -p "Ваш логин на Яндексе (как в профиле; Enter, чтобы пропустить): " login
  if [[ -n "$login" ]]; then
    [[ "$login" =~ ^[A-Za-z0-9.-]{1,60}$ ]] || fail "логин: только буквы, цифры, точка и дефис"
    low=${login,,}; dash=${low//./-}
    allow=$low; [[ "$dash" == "$low" ]] || allow="$low,$dash"
    { [[ -f "$pub" ]] && { grep -vE '^(ECHO_SUPERADMIN_YANDEX_LOGIN|ECHO_SIGNUP|ECHO_SIGNUP_ALLOWLIST)=' "$pub" || true; }
      printf 'ECHO_SUPERADMIN_YANDEX_LOGIN=%s\nECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=%s\n' "$low" "$allow"; } | install -T -m 0640 -o root -g echo /dev/stdin "$pub"
    log "Записано: клиент «Echo AI» для $low, регистрация allowlist (только этот логин)."
  else
    log "Пропущено: логин потом через консоль root (ECHO_SIGNUP_ALLOWLIST задается только в консоли root: echo-ctl set-public, не через CI)."
  fi
fi

log "6/6. Служба API: включена в автозапуск, запустится только после миграций"
systemctl enable echo-api.service >/dev/null 2>&1 || true
log ""
if [[ "$mode" == restore ]]; then
  log "Комплект $(mark_get set) восстановлен в базу $restored_db. Боевой она станет на последнем шаге, копии до него не делаются."
  log "Сначала сверьте строку «комплект … manifest_sha256=…» выше с журналом «Контроль резервных копий» в GitHub, передайте ее агенту (docs/BACKUP.md, «Сверка комплекта с журналом GitHub»)."
  log "Дальше: выкат того же коммита, что работал до аварии, «Запуск API» → install-api, затем здесь же --restore-finish (docs/BACKUP.md, «Полная потеря сервера»)."
  exit 0
fi
log "Готово. Дальше все через GitHub Actions («Запуск API»): проверка, миграции, ключи, запуск. Ключи в чат не присылайте."
