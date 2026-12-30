#!/usr/bin/env bash
# Локальный тестовый WordPress для проверки публикатора (Issue #367). Только localhost, без платных ресурсов и внешних аккаунтов.
# Нужно: Ubuntu 24.04 или совместимая система с apt, root. WordPress берется из пакета Ubuntu (universe), база MariaDB.
# Службы apache2 и mariadb системы не используются; те из них, что поставил этот запуск, отключаются.
# Стенд слушает только 127.0.0.1: 8088 (PHP, http), 8443 (https через tls_front.py, самоподписанный сертификат), 33306 (база).
# Использование: scripts/wp-stand/setup.sh up | reseed | down | status   (каталог стенда: WP_STAND_DIR, по умолчанию /tmp/wpstand)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(realpath -m "${WP_STAND_DIR:-/tmp/wpstand}")"   # без «..» и символических ссылок до проверок ниже
export WP_STAND_WWW="$DIR/www" WP_STAND_CREDS="${WP_STAND_CREDS:-$DIR/creds.json}"
SOCK="$DIR/run/m.sock"

# сторожа: на продуктовом сервере и в чужих каталогах стенд не работает
if [ -e /opt/echo ] || [ -e /etc/caddy ] || [ -e /etc/echo ]; then
  echo "отказ: это похоже на продуктовый сервер (есть /opt/echo, /etc/caddy или /etc/echo)"; exit 3
fi
case "$(basename "$DIR")" in wpstand*) ;; *) echo "отказ: WP_STAND_DIR должен заканчиваться на wpstand"; exit 3;; esac
case "$DIR" in /tmp/*|/var/tmp/*) ;; *) echo "отказ: WP_STAND_DIR только в /tmp или /var/tmp (после разбора .. и ссылок)"; exit 3;; esac

stop_stand() {
  pkill -f "php -S 127.0.0.1:8088" || true
  pkill -f "wp-stand/tls_front.py" || true
  pkill -f "mariadbd.*--datadir=$DIR/db" || true
  for _ in $(seq 1 20); do pgrep -f "mariadbd.*--datadir=$DIR/db" >/dev/null || break; sleep 1; done
}

case "${1:-up}" in
  down)
    stop_stand
    echo "стенд остановлен"; exit 0;;
  status)
    curl -fsS -m 5 http://127.0.0.1:8088/wp-json/ >/dev/null && echo "WordPress отвечает" || { echo "WordPress не отвечает"; exit 1; }; exit 0;;
  reseed)  # новые пароли приложений (проверка отзыва в live_check.py расходует пароль Автора)
    php "$HERE/seed.php" 2>&1 | grep -v sendmail; exit 0;;
  up) ;;
  *) echo "up | reseed | down | status"; exit 2;;
esac

# чужие apache2 и mariadb не трогаем: если они уже работают, отказываемся (стенд ставит и отключает свои)
if pgrep -x apache2 >/dev/null || pgrep -x apache2ctl >/dev/null; then echo "отказ: apache2 уже работает на этой машине"; exit 3; fi
# чужой mariadbd (или mysqld) отличаем по каталогу данных: свой процесс стенда рядом с чужим не маскирует чужой (замечание С10)
foreign_db() {
  local pid args
  for pid in $(pgrep -x mariadbd; pgrep -x mysqld); do
    args="$(tr '\0' ' ' </proc/$pid/cmdline 2>/dev/null || true)"
    [ -n "${args// /}" ] || continue   # пустая командная строка: зомби только что остановленного процесса, не чужой
    case "$args" in *"--datadir=$DIR/db"*) ;; *) return 0;; esac
  done
  return 1
}
if foreign_db; then echo "отказ: чужой mariadbd или mysqld уже работает на этой машине"; exit 3; fi
# слушает ли кто-то порт 80 на всех адресах: ss, а без него таблица ядра /proc/net/tcp (замечание С12)
port80() {
  if command -v ss >/dev/null; then ss -ltn 2>/dev/null | grep -qE '(0\.0\.0\.0|\*|\[::\]):80\s'; return; fi
  local f files=""
  for f in /proc/net/tcp /proc/net/tcp6; do [ -r "$f" ] && files="$files $f"; done   # tcp6 есть не везде
  [ -n "$files" ] || return 1
  # shellcheck disable=SC2086
  awk 'NR>1 && $4=="0A" && $2 ~ /^0+:0050$/ {f=1} END{exit !f}' $files
}
INSTALLED_NOW=0
# что было поставлено до нас: отключаем службы только у пакетов, которые поставил этот запуск (замечание С9)
had() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed"; }
HAD_APACHE=0; HAD_MARIADB=0
if had apache2; then HAD_APACHE=1; fi
if had mariadb-server; then HAD_MARIADB=1; fi
# наш policy-rc.d помечен: оставшийся после аварийного выхода убираем, чужой не трогаем
if [ -e /usr/sbin/policy-rc.d ] && grep -q "echo-wp-stand" /usr/sbin/policy-rc.d 2>/dev/null; then rm -f /usr/sbin/policy-rc.d; fi
if ! command -v mariadbd >/dev/null || [ ! -d /usr/share/wordpress ]; then
  INSTALLED_NOW=1
  # пакет wordpress тянет apache2 (порт 80 на всех адресах), mariadb-server сам стартует: на время установки службы не запускаем,
  # после установки отключаем (стенду нужны только наши процессы на 127.0.0.1)
  # свой policy-rc.d ставим и убираем только если его не было (чужой не трогаем)
  if [ ! -e /usr/sbin/policy-rc.d ]; then
    printf '#!/bin/sh\n# echo-wp-stand\nexit 101\n' >/usr/sbin/policy-rc.d; chmod +x /usr/sbin/policy-rc.d
    trap 'rm -f /usr/sbin/policy-rc.d' EXIT; OWN_PRC=1
  fi
  # --no-remove: установка стенда не удаляет чужие пакеты (например, MySQL вместо MariaDB), замечание С11
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-remove --no-install-recommends mariadb-server wordpress >/dev/null
  if [ "${OWN_PRC:-0}" = 1 ]; then rm -f /usr/sbin/policy-rc.d; trap - EXIT; fi
fi
if [ "$INSTALLED_NOW" = 1 ] && command -v systemctl >/dev/null && [ -d /run/systemd/system ]; then
  if [ "$HAD_APACHE" = 0 ]; then systemctl disable --now apache2 2>/dev/null || true; fi
  if [ "$HAD_MARIADB" = 0 ]; then systemctl disable --now mariadb 2>/dev/null || true; fi
fi
if port80; then
  if [ "$HAD_APACHE" = 0 ]; then pkill -x apache2 || true; sleep 1; fi
  if port80; then echo "отказ: порт 80 слушает не стенд, остановите службу вручную"; exit 4; fi
fi
stop_stand
rm -rf "$DIR"; mkdir -p "$DIR"/{db,run,www}
chown mysql:mysql "$DIR/db" "$DIR/run"
mariadb-install-db --user=mysql --datadir="$DIR/db" --skip-test-db >"$DIR/install-db.log" 2>&1
setsid -f mariadbd --user=mysql --datadir="$DIR/db" --socket="$SOCK" --pid-file="$DIR/run/m.pid" --port=33306 --bind-address=127.0.0.1 >"$DIR/mariadb.log" 2>&1 </dev/null
for _ in $(seq 1 30); do mariadb --socket="$SOCK" -e "select 1" >/dev/null 2>&1 && break; sleep 1; done
mariadb --socket="$SOCK" -e "CREATE DATABASE wp CHARACTER SET utf8mb4; CREATE USER 'wp'@'127.0.0.1' IDENTIFIED BY 'wp_test_only'; GRANT ALL ON wp.* TO 'wp'@'127.0.0.1';"
cp -rL /usr/share/wordpress/. "$DIR/www/"
rm -f "$DIR/www/wp-config.php"
mkdir -p "$DIR/www/wp-content/themes"
cp -r "$HERE/theme/echo-stand" "$DIR/www/wp-content/themes/"
cat >"$DIR/www/wp-config.php" <<'PHP'
<?php
define('DB_NAME', 'wp'); define('DB_USER', 'wp'); define('DB_PASSWORD', 'wp_test_only'); define('DB_HOST', '127.0.0.1:33306');
define('DB_CHARSET', 'utf8mb4'); $table_prefix = 'wp_';
define('WP_ENVIRONMENT_TYPE', 'local');   // пароли приложений работают по http только в локальной среде
// адрес сайта следует за тем, как к нему обратились: http://127.0.0.1:8088 напрямую или https://127.0.0.1:8443 через tls_front.py
$echo_host = (isset($_SERVER['HTTP_HOST']) && $_SERVER['HTTP_HOST'] === '127.0.0.1:8443') ? 'https://127.0.0.1:8443' : 'http://127.0.0.1:8088';
define('WP_HOME', $echo_host); define('WP_SITEURL', $echo_host);
define('WP_HTTP_BLOCK_EXTERNAL', true);   // стенд не ходит в сеть (oEmbed, обновления)
define('AUTOMATIC_UPDATER_DISABLED', true); define('DISABLE_WP_CRON', true);
if (!defined('ABSPATH')) define('ABSPATH', __DIR__ . '/');
require_once ABSPATH . 'wp-settings.php';
PHP
php "$HERE/seed.php" 2>&1 | grep -v sendmail
cd "$DIR/www"
# самоподписанный сертификат для https://127.0.0.1:8443 (только стенд, ключ в каталоге стенда с правами 0600)
mkdir -p "$DIR/tls"; umask 077
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -keyout "$DIR/tls/key.pem" -out "$DIR/tls/cert.pem" -subj "/CN=127.0.0.1" \
  -addext "subjectAltName=IP:127.0.0.1,DNS:localhost" -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,digitalSignature,keyCertSign" -addext "extendedKeyUsage=serverAuth" >/dev/null 2>&1
umask 022
# revalidate_freq=0: тесты правят плагин на ходу, а PHP по умолчанию до 2 секунд отдает прежний файл из кеша.
# Параметр стоит после адреса: stop_stand ищет процесс по строке «php -S 127.0.0.1:8088»
setsid -f php -S 127.0.0.1:8088 -d opcache.revalidate_freq=0 -t "$DIR/www" "$HERE/router.php" >"$DIR/php.log" 2>&1 </dev/null
setsid -f python3 "$HERE/tls_front.py" "$DIR/tls/cert.pem" "$DIR/tls/key.pem" >"$DIR/tls.log" 2>&1 </dev/null
for _ in $(seq 1 15); do curl -fsS -m 3 http://127.0.0.1:8088/wp-json/ >/dev/null 2>&1 && break; sleep 1; done
for _ in $(seq 1 10); do curl -fsS -m 3 --cacert "$DIR/tls/cert.pem" https://127.0.0.1:8443/wp-json/ >/dev/null 2>&1 && break; sleep 1; done
curl -fsS -m 3 http://127.0.0.1:8088/wp-json/ >/dev/null 2>&1 || { echo "ошибка: сайт на 8088 не отвечает (см. $DIR/php.log)"; exit 5; }
curl -fsS -m 3 --cacert "$DIR/tls/cert.pem" https://127.0.0.1:8443/wp-json/ >/dev/null 2>&1 || { echo "ошибка: https на 8443 не отвечает (см. $DIR/tls.log; порт занят?)"; exit 5; }
echo "стенд поднят: http://127.0.0.1:8088 и https://127.0.0.1:8443 (сертификат $DIR/tls/cert.pem), доступы в $WP_STAND_CREDS (0600)"
