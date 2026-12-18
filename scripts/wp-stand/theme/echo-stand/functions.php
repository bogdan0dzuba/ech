<?php
// Как у обычной темы: обложка записи (featured_media) поддерживается и выводится над текстом.
add_action('after_setup_theme', function () {
    add_theme_support('post-thumbnails');
});
