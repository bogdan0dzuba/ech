#!/usr/bin/env bash
# Локальный тестовый WordPress для проверки публикатора (Issue #367). Только localhost, без платных ресурсов и внешних аккаунтов.
# Нужно: Ubuntu 24.04 или совместимая система с apt, root. WordPress берется из пакета Ubuntu (universe), база MariaDB.
# Службы apache2 и mariadb системы не используются и отключаются; стенд слушает только 127.0.0.1:8088 (PHP) и 127.0.0.1:33306 (база).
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
if pgrep -x mariadbd >/dev/null && ! pgrep -f "mariadbd.*--datadir=$DIR/db" >/dev/null; then echo "отказ: чужой mariadbd уже работает на этой машине"; exit 3; fi
INSTALLED_NOW=0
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
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends mariadb-server wordpress >/dev/null
  if [ "${OWN_PRC:-0}" = 1 ]; then rm -f /usr/sbin/policy-rc.d; trap - EXIT; fi
fi
if [ "$INSTALLED_NOW" = 1 ] && command -v systemctl >/dev/null && [ -d /run/systemd/system ]; then
  systemctl disable --now apache2 mariadb 2>/dev/null || true   # только то, что поставил этот запуск
fi
if ss -ltn 2>/dev/null | grep -qE '(0\.0\.0\.0|\*|\[::\]):80\s'; then
  pkill -x apache2 || true; sleep 1
  if ss -ltn | grep -qE '(0\.0\.0\.0|\*|\[::\]):80\s'; then echo "отказ: порт 80 слушает не стенд, остановите службу вручную"; exit 4; fi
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
define('WP_HOME', 'http://127.0.0.1:8088'); define('WP_SITEURL', 'http://127.0.0.1:8088');
define('WP_HTTP_BLOCK_EXTERNAL', true);   // стенд не ходит в сеть (oEmbed, обновления)
define('AUTOMATIC_UPDATER_DISABLED', true); define('DISABLE_WP_CRON', true);
if (!defined('ABSPATH')) define('ABSPATH', __DIR__ . '/');
require_once ABSPATH . 'wp-settings.php';
PHP
php "$HERE/seed.php" 2>&1 | grep -v sendmail
cd "$DIR/www"
setsid -f php -S 127.0.0.1:8088 -t "$DIR/www" "$HERE/router.php" >"$DIR/php.log" 2>&1 </dev/null
for _ in $(seq 1 15); do curl -fsS -m 3 http://127.0.0.1:8088/wp-json/ >/dev/null 2>&1 && break; sleep 1; done
echo "стенд поднят: http://127.0.0.1:8088, доступы в $WP_STAND_CREDS (0600)"
