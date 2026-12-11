#!/bin/bash
# Разовая настройка запуска кабинета на сервере (Issue #18, #34, #48; docs/LAUNCH-CABINET.md). Запускает владелец от root.
# Безопасно повторять. Bootstrap НЕ повторяет. Не открывает порты, не трогает SSH, Caddy, базу и данные.
# Что делает: ставит age и rclone, root-скрипты echo-ctl и echo-backup, unit-файлы API и копий, правило sudo для echo-ctl,
# настраивает копии в Beget S3 (ключи S3 спрашивает скрытым вводом), проверяет полный круг копия-восстановление,
# создает ключ шифрования токенов TOKEN_ENC_KEY. Два ключа (age и токенов) показывает ОДИН раз: сохраните в менеджер паролей.
set +x
set -Eeuo pipefail
umask 077
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin DEBIAN_FRONTEND=noninteractive

fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }
trap 'printf "Настройка остановлена на строке %s. Проверьте причину, затем можно запустить снова.\n" "$LINENO" >&2' ERR

case "${1:-}" in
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
ebk=/opt/echo/bin/echo-backup
confirmed=/var/backups/echo/key-confirmed

log "3/6. Копии базы вне сервера (Beget S3, шифрование age)"
rm -f -- "$pending"
if [[ -f "$conf" && ! -f "$confirmed" ]]; then
  log "Найдена прежняя настройка без подтвержденного ключа: она отброшена, настройка начинается заново."
  rm -f -- "$conf" /var/backups/echo/restore-verified
fi
if [[ -f "$conf" ]]; then
  log "$conf уже есть и ключ подтвержден: настройку хранилища пропускаю"
  if [[ ! -f /var/backups/echo/remote-ok ]]; then
    log "Первой проверенной копии в хранилище еще нет: делаю ее сейчас"
    "$ebk" run && "$ebk" verify-remote || fail "копия не прошла: исправьте причину (доступ к S3) и запустите снова"
  fi
else
  read -r -p "Адрес S3 (https://...): " endpoint
  read -r -p "Имя бакета: " bucket
  read -r -p "Регион (Enter, если не нужен): " region
  read -r -s -p "ID ключа доступа (ввод скрыт): " keyid; echo
  read -r -s -p "Секретный ключ доступа (ввод скрыт): " secret; echo
  [[ "$endpoint" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || fail "адрес S3 должен быть вида https://host"
  [[ "$bucket" =~ ^[a-z0-9][a-z0-9.-]{2,62}$ ]] || fail "неверное имя бакета"
  [[ -z "$region" || "$region" =~ ^[A-Za-z0-9-]{1,30}$ ]] || fail "неверный регион"
  [[ "$keyid" =~ ^[A-Za-z0-9_.-]{4,128}$ && "$secret" =~ ^[A-Za-z0-9_./+=-]{8,200}$ ]] || fail "ключи в неожиданном формате"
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
  {
    printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_S3_ENDPOINT=%s\nBACKUP_S3_BUCKET=%s\n' "$recipient" "$endpoint" "$bucket"
    [[ -z "$region" ]] || printf 'BACKUP_S3_REGION=%s\n' "$region"
    printf 'BACKUP_S3_KEY_ID=%s\nBACKUP_S3_SECRET=%s\n' "$keyid" "$secret"
  } | install -T -m 0600 -o root -g root /dev/stdin "$pending"
  unset keyid secret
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

log "4/6. Ключ шифрования токенов клиентов (TOKEN_ENC_KEY)"
tok=/etc/echo/token.env
rm -f -- "$tok.pending"
if [[ -f "$tok" ]]; then
  log "$tok уже есть (создается только после подтвержденного сохранения), не меняю"
else
  key=$(head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '=')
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
log "Готово. Дальше все через GitHub Actions («Запуск API»): проверка, миграции, ключи, запуск. Ключи в чат не присылайте."
