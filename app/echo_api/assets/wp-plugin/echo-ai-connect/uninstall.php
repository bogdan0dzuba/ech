<?php
if (!defined('WP_UNINSTALL_PLUGIN')) {
    exit;
}
delete_option('echo_ai_connect');
delete_option('echo_ai_connect_user');
