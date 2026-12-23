#!/usr/bin/env bash
# Разовая установка на выделенном сервере Echo AI. Не меняет SSH-аутентификацию.
set +x
set -Eeuo pipefail
umask 077
export LC_ALL=C
export DEBIAN_FRONTEND=noninteractive
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }
trap 'printf "Настройка остановлена на строке %s. Проверьте причину перед повторным запуском.\n" "$LINENO" >&2' ERR

case "${1:-}" in
  --dry-run)
    cat <<'PLAN'
План (только чтение, изменения не выполняются):
- Проверить Ubuntu 26.04, root, systemd и существующего echo-deploy.
- Установить PostgreSQL, Python 3.14, Caddy из официального репозитория.
- Настроить обновления безопасности, UFW (22/80/443) и fail2ban.
- Создать и включить файл подкачки 2 ГиБ, добавить запись fstab.
- Создать службу echo, каталоги релизов, данных и резервных копий.
- Ограничить PostgreSQL локальными адресами; создать базу и роль приложения.
- Сохранить пароль только в закрытом файле на сервере.
- Установить ограниченные правила sudo для echo-deploy; не менять SSH root.
- До Caddyfile поставить echo-ai-bots.socket и echo-ai-bots.service и запустить сокет: он держит адрес журнала роботов 127.0.0.1:9124 (без держателя Caddy пишет записи журнала в journald, Issue 611).
- Поставить Caddyfile для echo-ai.tech, www, app, api (HTTPS Let's Encrypt, Caddy выпускает сертификаты сам после запуска).
- Установить /opt/echo/bin/deploy-switch (переключение и откат релиза) и sudoers только на него.
- Не развертывать сайт и приложение.
PLAN
    exit 0 ;;
  --help|-h) echo "Использование: bash ops/bootstrap.sh [--dry-run]"; exit 0 ;;
  "") ;;
  *) fail "неизвестный параметр" ;;
esac
[[ $# -eq 0 ]] || fail "лишние параметры"
[[ $(id -u) -eq 0 ]] || fail "для установки требуется root"
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 26.04 ]] || fail "требуется Ubuntu 26.04"
[[ -d /run/systemd/system ]] || fail "требуется запущенный systemd"
id echo-deploy >/dev/null 2>&1 || fail "сначала создайте и проверьте SSH-пользователя echo-deploy"
[[ $(id -u echo-deploy) -ne 0 ]] || fail "echo-deploy не должен быть root"
src=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ -f "$src/Caddyfile" && -f "$src/deploy-switch" && -f "$src/sudoers-echo-deploy" && -f "$src/systemd/echo-ai-bots.socket" && -f "$src/systemd/echo-ai-bots.service" ]] || fail "рядом со скриптом нет Caddyfile, deploy-switch, sudoers-echo-deploy или systemd/echo-ai-bots.{socket,service} (нужен весь каталог ops)"
bash -n "$src/deploy-switch" || fail "deploy-switch с ошибкой синтаксиса"
cd /
exec 9>/run/lock/echo-bootstrap.lock
flock -n 9 || fail "уже выполняется другая настройка"
workdir=$(mktemp -d)
trap 'rm -rf -- "$workdir"' EXIT

# Записываем только заранее известные конфигурационные файлы.
write_file() {
  local target=$1 mode=$2 owner=$3 group=$4 tmp
  [[ ! -L "$target" ]] || fail "отказ от записи через симлинк: $target"
  tmp=$(mktemp)
  cat > "$tmp"
  if [[ -f "$target" ]] && cmp -s "$tmp" "$target"; then
    chown "$owner:$group" "$target"
    chmod "$mode" "$target"
    rm -f -- "$tmp"
    return
  fi
  install -T -m "$mode" -o "$owner" -g "$group" "$tmp" "$target"
  rm -f -- "$tmp"
}
apt_run() { apt-get -o Acquire::Retries=3 -o DPkg::Lock::Timeout=120 "$@"; }

log "1/7. Системные пакеты"
apt_run update
apt_run install -y --no-install-recommends \
  ca-certificates curl gnupg debian-keyring debian-archive-keyring apt-transport-https \
  sudo ufw fail2ban python3-systemd unattended-upgrades openssl iproute2 \
  python3 python3-venv postgresql postgresql-client util-linux
python3 -c 'import sys; assert sys.version_info[:2] >= (3, 14)' || log "Предупреждение: Python старше 3.14, проверить перед выкатом приложения"
# Официальный канал стабильных выпусков Caddy:
# https://caddyserver.com/docs/install
curl --fail --silent --show-error --location --retry 3 \
  https://dl.cloudsmith.io/public/caddy/stable/gpg.key -o "$workdir/caddy.key"
gpg --batch --yes --dearmor -o "$workdir/caddy.gpg" "$workdir/caddy.key"
install -m 0644 -o root -g root "$workdir/caddy.gpg" \
  /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl --fail --silent --show-error --location --retry 3 \
  https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o "$workdir/caddy.list"
grep -q 'dl.cloudsmith.io/public/caddy/stable' "$workdir/caddy.list" || fail "неожиданный источник Caddy"
grep -q 'signed-by=/usr/share/keyrings/caddy-stable-archive-keyring.gpg' \
  "$workdir/caddy.list" || fail "источник Caddy без ожидаемого ключа"
install -m 0644 -o root -g root "$workdir/caddy.list" /etc/apt/sources.list.d/caddy-stable.list
apt_run update
apt_run install -y --no-install-recommends caddy

log "2/7. Межсетевой экран и защита SSH"
# Не закрыть себе вход: порт sshd должен быть 22 (правило ufw ниже только для него).
sshport=$(sshd -T 2>/dev/null | awk '$1 == "port" {print $2}' | sort -u | tr '\n' ' ')
[[ "$sshport" == "22 " ]] || fail "sshd слушает не только порт 22 ($sshport); брандмауэр не включаю"
# Не сбрасываем чужие правила: при неожиданной конфигурации остановиться.
rules=$(ufw show added)
while IFS= read -r rule; do
  case "$rule" in
    "ufw allow 22/tcp"|"ufw allow 80/tcp"|"ufw allow 443/tcp") ;;
    ufw\ *) fail "обнаружено стороннее правило UFW; требуется проверка владельцем" ;;
  esac
done <<< "$rules"
ufw default deny incoming
ufw default allow outgoing
ufw default deny routed
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
if ! ufw status | grep -q '^Status: active'; then
  ufw --force enable
fi
write_file /etc/fail2ban/jail.d/echo-sshd.local 0644 root root <<'CONF'
[sshd]
enabled = true
backend = systemd
port = 22
CONF
fail2ban-client -t
systemctl enable fail2ban.service
systemctl restart fail2ban.service
# Type=simple может перейти в active раньше появления сокета управления.
# Проверяем готовность клиента, а не ждем фиксированное время.
timeout 30 bash -c 'until fail2ban-client ping >/dev/null 2>&1; do sleep 1; done'
fail2ban-client status sshd >/dev/null
# SSH-конфигурацию, пароль root и authorized_keys не изменяем.

log "3/7. Подкачка"
[[ ! -L /var/lib/echo-swap ]] || fail "каталог подкачки является симлинком"
install -d -m 0700 -o root -g root /var/lib/echo-swap
swapfile=/var/lib/echo-swap/swapfile
[[ ! -L "$swapfile" ]] || fail "файл подкачки является симлинком"
if [[ ! -e "$swapfile" ]]; then
  touch "$swapfile"
  chmod 0600 "$swapfile"
  if ! fallocate -l 2G "$swapfile"; then
    dd if=/dev/zero of="$swapfile" bs=1M count=2048 status=none
  fi
  mkswap "$swapfile"
fi
[[ -f "$swapfile" && $(stat -c '%s' "$swapfile") == 2147483648 ]] || fail "неожиданный размер файла подкачки"
[[ $(blkid -p -s TYPE -o value "$swapfile") == swap ]] || fail "существующий файл не является подкачкой"
chown root:root "$swapfile"
chmod 0600 "$swapfile"
if ! swapon --show=NAME --noheadings | grep -Fxq "$swapfile"; then
  swapon "$swapfile"
fi
if ! awk -v p="$swapfile" '$1 == p && $3 == "swap" {found=1} END {exit !found}' /etc/fstab; then
  if grep -Fq "$swapfile" /etc/fstab; then
    fail "неожиданная запись подкачки в fstab"
  fi
  printf '%s none swap sw 0 0\n' "$swapfile" >> /etc/fstab
fi

log "4/7. Пользователи и каталоги"
if ! id echo >/dev/null 2>&1; then
  useradd --system --user-group --home-dir /var/lib/echo --shell /usr/sbin/nologin echo
fi
[[ $(id -u echo) -gt 0 && $(id -u echo) -lt 1000 ]] || fail "echo должен быть системным пользователем"
[[ $(getent passwd echo | cut -d: -f7) == /usr/sbin/nologin ]] || fail "echo не должен иметь интерактивный вход"
getent group echo >/dev/null || fail "отсутствует группа echo"
for path in /opt/echo /opt/echo/bin /opt/echo/releases /opt/echo/site-builds /opt/echo/shared /var/lib/echo /var/lib/echo/clients /var/lib/echo-blogs /var/backups/echo /etc/echo; do
  [[ ! -L "$path" ]] || fail "неожиданный симлинк: $path"
done
install -d -m 0755 -o root -g root /opt/echo /opt/echo/bin
# Релизы не содержат секретов; Caddy сможет читать статику.
install -d -m 2755 -o echo-deploy -g echo /opt/echo/releases
install -d -m 0750 -o root -g echo /opt/echo/shared /etc/echo
install -d -m 0750 -o echo -g echo /var/lib/echo /var/lib/echo/clients
# Опубликованные блоги клиентов (только готовые страницы, без секретов): пишет echo-deploy (доставка из Actions), Caddy читает. Issue #105.
install -d -m 2755 -o echo-deploy -g echo /var/lib/echo-blogs
# Страницы echo-ai.tech со статьями блога (решение 895, часть 5а): сборки пишет echo-deploy, Caddy отдает их через симлинк
# /opt/echo/site-live (переключает echo-ctl site-live-set); пока сборок нет, симлинк ведет на сайт релиза.
install -d -m 2755 -o echo-deploy -g echo /opt/echo/site-builds
if [[ ! -L /opt/echo/site-live ]]; then
  [[ ! -e /opt/echo/site-live ]] || fail "/opt/echo/site-live не симлинк"
  ln -s /opt/echo/current/site /opt/echo/site-live
fi
install -d -m 0700 -o root -g root /var/backups/echo
# Журнал выкатов со стороны Actions (пишет echo-deploy); журнал переключений root ведет отдельно в /var/log/echo.
install -d -m 0750 -o echo-deploy -g echo-deploy /var/log/echo-deploy
install -d -m 0750 -o root -g root /var/log/echo

log "5/7. PostgreSQL"
mapfile -t clusters < <(pg_lsclusters --no-header | awk '{print $1 " " $2 " " $3}')
[[ ${#clusters[@]} -eq 1 ]] || fail "ожидается один выделенный кластер PostgreSQL"
read -r pgver pgname pgport <<< "${clusters[0]}"
[[ "$pgname" == main && "$pgport" == 5432 ]] || fail "ожидается кластер main на локальном порту 5432"
systemctl enable --now postgresql.service
pg_ctlcluster "$pgver" "$pgname" status >/dev/null 2>&1 || pg_ctlcluster "$pgver" "$pgname" start
pg() { runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 -d postgres "$@"; }
# Значение сохраняется в postgresql.auto.conf и действует после перезапуска.
pg -c "ALTER SYSTEM SET listen_addresses = 'localhost';"
if [[ $(pg -Atc "SHOW listen_addresses;") != localhost ]]; then
  systemctl restart "postgresql@$pgver-$pgname.service"
fi
[[ $(pg -Atc "SHOW listen_addresses;") == localhost ]] || fail "PostgreSQL не ограничен localhost"

credential=/etc/echo/database.env
[[ ! -L "$credential" ]] || fail "файл доступа является симлинком"
prefix='DATABASE_URL=postgresql+psycopg://echo_app:'
suffix='@127.0.0.1:5432/echo'
if [[ -f "$credential" ]]; then
  [[ $(stat -c '%U:%G:%a' "$credential") == echo:echo:600 ]] || fail "небезопасные права файла доступа"
  IFS= read -r line < "$credential"
  [[ "$line" == "$prefix"*"$suffix" ]] || fail "неожиданный формат файла доступа"
  password=${line#"$prefix"}
  password=${password%"$suffix"}
  [[ "$password" =~ ^[a-f0-9]{64}$ ]] || fail "неожиданный формат пароля"
else
  password=$(openssl rand -hex 32)
  printf '%s%s%s\n' "$prefix" "$password" "$suffix" | write_file "$credential" 0600 echo echo
fi
# Не присваиваем существующую чужую базу приложению.
db_owner=$(pg -Atc "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='echo';")
[[ -z "$db_owner" || "$db_owner" == echo_app ]] || fail "база echo уже принадлежит другой роли"
# Секрет передается через stdin, не в аргументах и не в stdout/stderr.
# Запрещаем запись SQL с паролем в журнал этой сессии PostgreSQL.
if ! {
  printf '%s\n' "\\set db_password '$password'"
  cat <<'SQL'
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_min_duration_statement = -1;
SELECT 'CREATE ROLE echo_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='echo_app') \gexec
ALTER ROLE echo_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'db_password';
SELECT 'CREATE DATABASE echo OWNER echo_app ENCODING ''UTF8'' TEMPLATE template0'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname='echo') \gexec
SQL
} | pg >/dev/null 2>&1; then
  unset password line
  fail "не удалось настроить роль и базу; секреты не выводятся"
fi
if ! PGPASSWORD="$password" psql -X -h 127.0.0.1 -U echo_app -d echo -Atqc 'SELECT 1' >/dev/null 2>&1; then
  unset password line
  fail "не удалось подключиться к локальной базе под ролью приложения"
fi
unset password line
[[ $(pg -Atc "SELECT NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls) FROM pg_roles WHERE rolname='echo_app';") == t ]] || fail "роль приложения имеет лишние права"

log "6/7. Ограниченные административные разрешения"
visudo -c >/dev/null
switch=/opt/echo/bin/deploy-switch
[[ ! -L "$switch" ]] || fail "deploy-switch является симлинком"
# Всегда ставим версию из репозитория (безопасно повторять): root-скрипт принадлежит root, echo-deploy его не меняет.
write_file "$switch" 0755 root root < "$src/deploy-switch"
[[ -f "$switch" && $(stat -c '%u:%g:%a' "$switch") == 0:0:755 ]] || fail "небезопасный deploy-switch"
# Правило из репозитория (sudo-rs в Ubuntu 26.04 не понимает шаблоны в аргументах, см. ops/sudoers-echo-deploy).
cp -- "$src/sudoers-echo-deploy" "$workdir/sudoers"
visudo -cf "$workdir/sudoers" >/dev/null
write_file /etc/sudoers.d/echo-deploy 0440 root root < "$workdir/sudoers"
visudo -c >/dev/null
if runuser -u echo-deploy -- sudo -n /usr/bin/id >/dev/null 2>&1; then
  fail "echo-deploy уже обладает слишком широкими правами sudo"
fi

log "7/7. Caddy (HTTPS), обновления безопасности и службы"
write_file /etc/apt/apt.conf.d/52echo-security 0644 root root <<'APT'
#clear Unattended-Upgrade::Allowed-Origins;
#clear Unattended-Upgrade::Origins-Pattern;
Unattended-Upgrade::Allowed-Origins {
    "${distro_id}:${distro_codename}-security";
};
Unattended-Upgrade::Automatic-Reboot "false";
APT
write_file /etc/apt/apt.conf.d/20auto-upgrades 0644 root root <<'APT'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT
systemctl enable --now apt-daily.timer apt-daily-upgrade.timer
# Не затираем чужой Caddyfile: заменяем только штатный файл пакета или наш (метка echo-managed).
caddyfile=/etc/caddy/Caddyfile
[[ ! -L "$caddyfile" ]] || fail "Caddyfile является симлинком"
if [[ -s "$caddyfile" ]] && ! grep -q 'echo-managed\|Управляется ops/bootstrap.sh' "$caddyfile" \
   && ! grep -q 'Caddy.*default\|Welcome to Caddy\|^:80 {' "$caddyfile"; then
  fail "в /etc/caddy/Caddyfile чужая конфигурация; требуется проверка владельцем"
fi
caddy validate --config "$src/Caddyfile" --adapter caddyfile >/dev/null 2>&1 || fail "Caddyfile не прошел проверку"
# Журнал роботов в Caddyfile идет на 127.0.0.1:9124: адрес занимает сокет до Caddyfile (docs/AI-BOTS.md, раздел 2). Сокет без
# unit-файла службы systemd не запускает, поэтому ставятся оба; служба до выката API только ждет, не читая сокет.
write_file /etc/systemd/system/echo-ai-bots.service 0644 root root < "$src/systemd/echo-ai-bots.service"
write_file /etc/systemd/system/echo-ai-bots.socket 0644 root root < "$src/systemd/echo-ai-bots.socket"
systemctl daemon-reload
systemctl enable echo-ai-bots.service
systemctl enable --now echo-ai-bots.socket
systemctl is-active --quiet echo-ai-bots.socket || fail "echo-ai-bots.socket не запущен; Caddyfile не изменен"
write_file "$caddyfile" 0644 root root < "$src/Caddyfile"
systemctl enable --now caddy.service
systemctl reload caddy.service || systemctl restart caddy.service
systemctl is-active --quiet postgresql.service
systemctl is-active --quiet fail2ban.service
systemctl is-active --quiet caddy.service
# Автозапуск после перезагрузки.
for unit in postgresql fail2ban caddy ufw; do
  systemctl is-enabled --quiet "$unit.service" || fail "$unit не включен в автозапуск"
done
systemctl is-enabled --quiet echo-ai-bots.socket || fail "echo-ai-bots.socket не включен в автозапуск"
log "Первичная настройка завершена. SSH root сохранен. Сайт и приложение не развернуты: выкат делает deploy.yml."
log "Сертификаты Caddy получит сам при первом обращении к доменам (DNS уже указывает на сервер)."
