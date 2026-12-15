<?php
// Установка WordPress и тестовых пользователей (роли Автор, Редактор, администратор), по одному паролю приложения на каждого.
// Файл с паролями создает в WP_STAND_CREDS с правами 0600, значения не печатает.
$root = getenv('WP_STAND_WWW');
$_SERVER['HTTP_HOST'] = '127.0.0.1:8088';
$_SERVER['SERVER_NAME'] = '127.0.0.1';
$_SERVER['REQUEST_URI'] = '/';
define('WP_INSTALLING', true);
require $root . '/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/upgrade.php';
if (!is_blog_installed()) {
    wp_install('Echo test', 'admin_test', 'admin@example.test', false, '', wp_generate_password(24));
}
update_option('permalink_structure', '/%postname%/');
update_option('blog_public', 0);          // noindex на время тестов
update_option('template', 'echo-stand');
update_option('stylesheet', 'echo-stand');
$out = [];
foreach (['author_test' => 'author', 'editor_test' => 'editor'] as $login => $role) {
    $u = get_user_by('login', $login);
    $id = $u ? $u->ID : wp_insert_user(['user_login' => $login, 'user_pass' => wp_generate_password(24), 'user_email' => "$login@example.test", 'role' => $role]);
    [$pw] = WP_Application_Passwords::create_new_application_password($id, ['name' => 'echo-stand-' . time()]);
    $out[$login] = $pw;
}
$admin = get_user_by('login', 'admin_test');
[$pw] = WP_Application_Passwords::create_new_application_password($admin->ID, ['name' => 'echo-stand-' . time()]);
$out['admin_test'] = $pw;
$path = getenv('WP_STAND_CREDS');
umask(0077);
file_put_contents($path, json_encode($out));
chmod($path, 0600);
echo "seeded\n";
