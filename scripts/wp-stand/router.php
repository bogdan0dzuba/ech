<?php
// Маршрутизатор встроенного сервера PHP: красивые ссылки WordPress (/slug/) без Apache.
$root = getenv('WP_STAND_WWW');
if (($_SERVER['HTTP_HOST'] ?? '') === '127.0.0.1:8443') { $_SERVER['HTTPS'] = 'on'; }   // пришли через tls_front.py
$p = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
$f = $root . $p;
if ($p !== '/' && is_file($f)) {
    return false;
}
if ($p !== '/' && is_dir($f) && is_file($f . '/index.php')) {
    return false;
}
$_SERVER['SCRIPT_NAME'] = '/index.php';
chdir($root);
require $root . '/index.php';
