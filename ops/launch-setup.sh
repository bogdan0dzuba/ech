#!/usr/bin/env bash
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
  проверить круг копия-шифрование-S3-скачивание-восстановление-сверка, сделать первую копию, один раз показать приватный ключ age.
- Если нет /etc/echo/token.env: создать TOKEN_ENC_KEY (root:echo, 0640), один раз показать для сохранения владельцем.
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
for f in echo-ctl echo-backup echo-api.service echo-backup.service echo-backup.timer sudoers-echo-deploy; do [[ -f "$src/$f" ]] || fail "рядом нет $f (нужен весь каталог ops)"; done
bash -n "$src/echo-ctl"; bash -n "$src/echo-backup"; visudo -cf "$src/sudoers-echo-deploy" >/dev/null
for d in /opt/echo /opt/echo/bin; do
  [[ -d "$d" && ! -L "$d" && $(stat -c '%u' "$d") == 0 && $(stat -c '%a' "$d") =~ ^[0-7][0-5][0-5]$ ]] || fail "$d должен принадлежать root и быть закрыт для записи другим"
done
exec 9>/run/lock/echo-launch-setup.lock
flock -n 9 || fail "уже выполняется"

log "1/5. Пакеты age и rclone"
apt-get -o Acquire::Retries=3 -o DPkg::Lock::Timeout=120 update -qq
apt-get -o DPkg::Lock::Timeout=120 install -y -qq --no-install-recommends age rclone python3-venv >/dev/null
command -v age >/dev/null && command -v age-keygen >/dev/null && command -v rclone >/dev/null || fail "age или rclone не установились"

log "2/5. Скрипты, unit-файлы, sudo"
put() { local f=$1 dest=$2 mode=$3; [[ ! -L "$dest" ]] || fail "симлинк: $dest"; install -T -m "$mode" -o root -g root "$src/$f" "$dest"; }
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
install -d -m 0750 -o echo -g echo /var/lib/echo/clients
systemctl daemon-reload

confirm_saved() {  # confirm_saved ИМЯ
  local ans
  for _ in 1 2 3; do
    read -r -p "Сохранили $1 в менеджер паролей? Введите saved (или show, чтобы показать еще раз): " ans
    [[ "$ans" == saved ]] && return 0
    [[ "$ans" == show ]] && return 2
  done
  return 1
}

log "3/5. Копии базы вне сервера (Beget S3, шифрование age)"
conf=/etc/echo/backup.env
if [[ -f "$conf" ]]; then
  log "$conf уже есть: настройку хранилища пропускаю (проверка: echo-ctl backup-verify)"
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
  trap 'shred -u "$keyfile" 2>/dev/null || rm -f "$keyfile"; rm -rf -- "$tmp"' EXIT
  age-keygen -o "$keyfile" 2>/dev/null
  recipient=$(age-keygen -y "$keyfile")
  {
    printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_S3_ENDPOINT=%s\nBACKUP_S3_BUCKET=%s\n' "$recipient" "$endpoint" "$bucket"
    [[ -z "$region" ]] || printf 'BACKUP_S3_REGION=%s\n' "$region"
    printf 'BACKUP_S3_KEY_ID=%s\nBACKUP_S3_SECRET=%s\n' "$keyid" "$secret"
  } | install -T -m 0600 -o root -g root /dev/stdin "$conf"
  unset keyid secret
  ok=0
  if /opt/echo/bin/echo-backup selftest "$keyfile" && /opt/echo/bin/echo-backup run && /opt/echo/bin/echo-backup verify-remote; then ok=1; fi
  if [[ "$ok" != 1 ]]; then
    rm -f -- "$conf"
    fail "проверка копий не прошла (см. сообщения выше); настройка хранилища отменена, запустите снова после исправления"
  fi
  while :; do
    printf '\n==== ПРИВАТНЫЙ КЛЮЧ AGE (показывается один раз; без него копии не расшифровать) ====\n'
    grep '^AGE-SECRET-KEY-' "$keyfile"
    printf '==== конец ключа ====\n'
    rc=0; confirm_saved "приватный ключ age" || rc=$?
    [[ $rc == 0 ]] && break
    [[ $rc == 2 ]] && continue
    rm -f -- "$conf"; fail "ключ не подтвержден: настройка отменена, запустите снова (будет создан новый ключ)"
  done
  shred -u "$keyfile" 2>/dev/null || rm -f "$keyfile"
  log "Копии настроены, восстановление проверено."
fi
systemctl enable --now echo-backup.timer >/dev/null

log "4/5. Ключ шифрования токенов клиентов (TOKEN_ENC_KEY)"
tok=/etc/echo/token.env
if [[ -f "$tok" ]]; then
  log "$tok уже есть, не меняю"
else
  key=$(head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '=')
  [[ ${#key} -eq 43 ]] || fail "ключ создан неверно"
  printf 'TOKEN_ENC_KEY=%s\n' "$key" | install -T -m 0640 -o root -g echo /dev/stdin "$tok"
  while :; do
    printf '\n==== TOKEN_ENC_KEY (показывается один раз; потеря = клиенты подключают Яндекс заново) ====\n%s\n==== конец ключа ====\n' "$key"
    rc=0; confirm_saved "TOKEN_ENC_KEY" || rc=$?
    [[ $rc == 0 ]] && break
    [[ $rc == 2 ]] && continue
    log "Ключ в файле $tok остался, но копии у вас нет: потеря файла = потеря токенов. Сохраните его при следующем запуске: удалите $tok и запустите снова."
    break
  done
  unset key
fi
[[ $(stat -c '%U:%G:%a' "$tok") == root:echo:640 ]] || fail "права $tok неверные"

log "5/5. Служба API: включена в автозапуск, запустится только после миграций"
systemctl enable echo-api.service >/dev/null 2>&1 || true
log ""
log "Готово. Дальше все через GitHub Actions («Запуск API»): проверка, миграции, ключи, запуск. Ключи в чат не присылайте."
