<?php
// Как у обычной темы: обложка записи (featured_media) поддерживается и выводится над текстом, <title> собирает WordPress.
add_action('after_setup_theme', function () {
    add_theme_support('post-thumbnails');
    add_theme_support('title-tag');
});
add_action('wp_enqueue_scripts', function () {
    wp_enqueue_style('echo-stand', get_stylesheet_uri(), array(), '1.1');
});
