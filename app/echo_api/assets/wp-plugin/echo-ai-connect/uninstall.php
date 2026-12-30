<?php
if (!defined('WP_UNINSTALL_PLUGIN')) {
    exit;
}
delete_option('echo_ai_connect');
delete_option('echo_ai_connect_user');
delete_option('echo_ai_connect_dzen_tag');
delete_option('echo_ai_connect_named');
delete_post_meta_by_key('_echo_ai_connect_was');
delete_option('echo_ai_connect_moved'); // объединенные статьи снова открываются по своим адресам
delete_post_meta_by_key('_echo_ai_connect_trashed');
