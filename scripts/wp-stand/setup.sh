#!/usr/bin/env bash
# Локальный тестовый WordPress для проверки публикатора (Issue #367). Только localhost, без платных ресурсов и внешних аккаунтов.
# Нужно: Ubuntu 24.04 или совместимая система с apt, root. WordPress берется из пакета Ubuntu (universe), база MariaDB.
# Использование: scripts/wp-stand/setup.sh up | reseed | down | status   (каталог стенда: WP_STAND_DIR, по умолчанию /tmp/wpstand)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${WP_STAND_DIR:-/tmp/wpstand}"
export WP_STAND_WWW="$DIR/www" WP_STAND_CREDS="${WP_STAND_CREDS:-$DIR/creds.json}"
SOCK="$DIR/run/m.sock"

case "${1:-up}" in
  down)
    pkill -f "php -S 127.0.0.1:8088" || true
    [ -f "$DIR/run/m.pid" ] && kill "$(cat "$DIR/run/m.pid")" 2>/dev/null || true
    echo "стенд остановлен"; exit 0;;
  status)
    curl -fsS -m 5 http://127.0.0.1:8088/wp-json/ >/dev/null && echo "WordPress отвечает" || { echo "WordPress не отвечает"; exit 1; }; exit 0;;
  reseed)  # новые пароли приложений (проверка отзыва в live_check.py расходует пароль Автора)
    php "$HERE/seed.php" 2>&1 | grep -v sendmail; exit 0;;
  up) ;;
  *) echo "up | reseed | down | status"; exit 2;;
esac

if ! command -v mariadbd >/dev/null || [ ! -d /usr/share/wordpress ]; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends mariadb-server wordpress >/dev/null
fi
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
define('AUTOMATIC_UPDATER_DISABLED', true); define('DISABLE_WP_CRON', true);
if (!defined('ABSPATH')) define('ABSPATH', __DIR__ . '/');
require_once ABSPATH . 'wp-settings.php';
PHP
php "$HERE/seed.php" 2>&1 | grep -v sendmail
cd "$DIR/www"
setsid -f php -S 127.0.0.1:8088 -t "$DIR/www" "$HERE/router.php" >"$DIR/php.log" 2>&1 </dev/null
for _ in $(seq 1 15); do curl -fsS -m 3 http://127.0.0.1:8088/wp-json/ >/dev/null 2>&1 && break; sleep 1; done
echo "стенд поднят: http://127.0.0.1:8088, доступы в $WP_STAND_CREDS (0600)"
