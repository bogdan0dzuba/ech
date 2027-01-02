<?php
/**
 * Plugin Name: Echo AI Connect
 * Plugin URI: https://echo-ai.tech/
 * Description: Подключает сайт к Echo AI: по кнопке администратора создает отдельного пользователя с ролью «Автор», ставит код Яндекс Метрики и метатеги подтверждения прав Яндекса и Google, добавляет к записям Echo AI описание для поиска и разметку статьи Schema.org, если их на странице нет, и отдает эти записи лентой для Дзена. Исправлять старые записи сайта разрешает только отдельная отметка администратора. Произвольный код не принимает.
 * Version: 1.11.0
 * Requires at least: 5.6
 * Requires PHP: 7.2
 * Author: Echo AI
 * License: GPL-2.0-or-later
 */

if (!defined('ABSPATH')) {
    exit;
}

const ECHO_AI_CONNECT_OPTION = 'echo_ai_connect';
const ECHO_AI_CONNECT_USER = 'echo_ai_connect_user';
const ECHO_AI_CONNECT_MARK = 'echo_ai_connect_created'; // отметка пользователя, которого создал плагин
const ECHO_AI_CONNECT_OLD = 'edit_others_posts'; // право из отметки «Разрешить исправлять старые записи», его дает только администратор
const ECHO_AI_CONNECT_REWRITE = 'echo_ai_connect_rewrite'; // отметку поставили, когда в ней уже говорилось о новом тексте статьи
const ECHO_AI_CONNECT_NAMED = 'echo_ai_connect_named'; // прежнее имя автора «Echo AI» уже заменили
const ECHO_AI_CONNECT_WAS = '_echo_ai_connect_was'; // у записи: хеш и дата текста, который заменил плагин
// Доступ отправляется только сюда: адрес из запроса не берется
const ECHO_AI_CONNECT_RETURN = 'https://api.echo-ai.tech/api/connections/wordpress/callback';
const ECHO_AI_CONNECT_APP = '6c1f0a52-8d3e-4b7a-9e24-5a1c7d93b0f8';

require __DIR__ . '/dzen.php'; // лента статей для Дзена
require __DIR__ . '/retire.php'; // объединение старых статей и корзина

/** Значения, которые плагин хранит и выводит (метатег Дзена отдельно, в dzen.php), и их строгий вид. Пустая строка: ничего не выводить. */
function echo_ai_connect_rules() {
    return array(
        'metrika_id' => '/\A[1-9][0-9]{4,9}\z/',
        'yandex_verification' => '/\A[A-Za-z0-9_-]{6,128}\z/',
        'google_verification' => '/\A[A-Za-z0-9_-]{20,100}\z/',
    );
}

/** Значение проверяется и при записи, и при выводе: испорченная строка в базе в код страницы не попадет. */
function echo_ai_connect_values() {
    $stored = get_option(ECHO_AI_CONNECT_OPTION);
    $values = array();
    foreach (echo_ai_connect_rules() as $key => $rule) {
        $value = is_array($stored) && isset($stored[$key]) && is_string($stored[$key]) ? $stored[$key] : '';
        $values[$key] = preg_match($rule, $value) ? $value : '';
    }
    return $values;
}

/** Все три значения строками, каждое пустое или строгого вида; иначе null. */
function echo_ai_connect_clean($raw) {
    if (!is_array($raw)) {
        return null;
    }
    $values = array();
    foreach (echo_ai_connect_rules() as $key => $rule) {
        if (!isset($raw[$key]) || !is_string($raw[$key]) || ($raw[$key] !== '' && !preg_match($rule, $raw[$key]))) {
            return null;
        }
        $values[$key] = $raw[$key];
    }
    return $values;
}

function echo_ai_connect_save($values) {
    if (implode('', $values) === '') {
        delete_option(ECHO_AI_CONNECT_OPTION); // пустые значения не оставляют следа и в базе
    } else {
        update_option(ECHO_AI_CONNECT_OPTION, $values);
    }
}

/** Права, которых у нашего пользователя быть не должно. Старые записи сюда не входят: их открывает отметка администратора. */
function echo_ai_connect_wide($who) {
    foreach (array('manage_options', 'unfiltered_html', 'edit_users', 'edit_pages', 'install_plugins') as $cap) {
        if ($who->has_cap($cap)) {
            return true;
        }
    }
    return false;
}

/** Пользователь, которого создала кнопка «Разрешить». */
function echo_ai_connect_is_marked($user_id) {
    return $user_id > 0 && get_user_meta($user_id, ECHO_AI_CONNECT_MARK, true) === '1';
}

/** То же, и его права с тех пор не расширяли ни у него, ни у роли «Автор»; старые записи по отметке не в счет. */
function echo_ai_connect_made($user) {
    $role = get_role('author');
    return echo_ai_connect_is_marked($user->ID) && array_values($user->roles) === array('author')
        && !echo_ai_connect_wide($user) && $role && !$role->has_cap(ECHO_AI_CONNECT_OLD);
}

/** Пользователи, которых создавал плагин: его могли удалить и поставить снова, поэтому ищем по метке, а не по настройке. */
function echo_ai_connect_marked() {
    return get_users(array('meta_key' => ECHO_AI_CONNECT_MARK, 'meta_value' => '1'));
}

/** Кого читатель видит автором статей: компанию, которая отвечает за текст, а не сервис, который его готовит. */
function echo_ai_connect_name() {
    $name = trim(mb_substr(sanitize_text_field(wp_specialchars_decode(get_option('blogname'), ENT_QUOTES)), 0, 100));
    return $name !== '' ? $name : (string) wp_parse_url(home_url(), PHP_URL_HOST);
}

/** Прежние версии ставили автором «Echo AI». Меняем один раз: дальше имя в руках администратора сайта. */
add_action('admin_init', 'echo_ai_connect_rename');
function echo_ai_connect_rename() {
    if (get_option(ECHO_AI_CONNECT_NAMED) || !current_user_can('edit_users')) {
        return;
    }
    $done = true;
    foreach (echo_ai_connect_marked() as $user) {
        if ($user->display_name === 'Echo AI') {
            $data = array('ID' => $user->ID, 'display_name' => wp_slash(echo_ai_connect_name()));
            if (empty($user->first_name)) { // имя, вписанное администратором, не трогаем
                $data['first_name'] = 'Echo AI';
            }
            $done = !is_wp_error(wp_update_user($data)) && $done;
        }
    }
    if ($done) { // не вышло: попробуем при следующем входе администратора
        update_option(ECHO_AI_CONNECT_NAMED, '1');
    }
}

/** Пользователь «Echo AI», доступом которого пользуется Echo AI, или null. */
function echo_ai_connect_ours() {
    foreach (echo_ai_connect_marked() as $user) {
        if (echo_ai_connect_made($user)) {
            return $user;
        }
    }
    return null;
}

/** Открыл ли администратор нашему пользователю старые записи: право личное, роль «Автор» у сайта общая и не меняется. */
function echo_ai_connect_old($user) {
    return !empty($user->caps[ECHO_AI_CONNECT_OLD]);
}

/** У кого из наших пользователей право есть сейчас, даже если ему сменили роль и своим мы его уже не считаем. */
function echo_ai_connect_open() {
    foreach (echo_ai_connect_marked() as $user) {
        if (echo_ai_connect_old($user)) {
            return $user;
        }
    }
    return null;
}

/** Право остается только у $allowed (null: ни у кого). Снимаем и у прежних наших пользователей, которым сменили роль. */
function echo_ai_connect_set_old($allowed) {
    foreach (echo_ai_connect_marked() as $user) {
        if ($allowed && $user->ID === $allowed->ID) {
            $user->add_cap(ECHO_AI_CONNECT_OLD);
            $user->add_cap(ECHO_AI_CONNECT_RETIRE); // его видно и серверу: без него он не спрашивает сайт об объединении
            update_user_meta($user->ID, ECHO_AI_CONNECT_REWRITE, '1');
        } else {
            $user->remove_cap(ECHO_AI_CONNECT_OLD);
            $user->remove_cap(ECHO_AI_CONNECT_RETIRE);
            delete_user_meta($user->ID, ECHO_AI_CONNECT_REWRITE);
        }
    }
}

/**
 * Право edit_others_posts в WordPress шире, чем обещает отметка: оно открывает чужие черновики, комментарии к чужим
 * записям, общие блоки и другие материалы. Оставляем из чужого только правку опубликованных записей без пароля. Смотрим
 * на метку, а не на роль: личное право переживает смену роли, и ограничение должно пережить ее тоже.
 */
function echo_ai_connect_narrow($caps, $cap, $user_id, $args) {
    $guarded = array('edit_post', 'edit_page', 'delete_post', 'delete_page', 'edit_comment', 'add_post_meta', 'edit_post_meta', 'delete_post_meta');
    if (!in_array($cap, $guarded, true) || empty($args[0]) || !echo_ai_connect_is_marked($user_id)) {
        return $caps;
    }
    $post = $args[0];
    if ($cap === 'edit_comment') {
        $comment = get_comment($post);
        $post = $comment ? $comment->comment_post_ID : 0;
    }
    $post = $post ? get_post($post) : null;
    $revision = $post && $post->post_type === 'revision';
    if ($revision) {
        $post = get_post($post->post_parent);
    }
    if ($post && (int) $post->post_author === (int) $user_id) {
        return $caps;
    }
    // Прежние версии чужой записи закрыты все: испорченную или удаленную версию клиент уже не вернет
    if ($revision || !$post || $cap !== 'edit_post' || $post->post_type !== 'post' || $post->post_status !== 'publish'
        || $post->post_password !== '') {
        $caps[] = 'do_not_allow';
    }
    return $caps;
}
add_filter('map_meta_cap', 'echo_ai_connect_narrow', 10, 4);

/** Чужая запись вида post, которую сейчас сохраняет наш пользователь, или null. */
function echo_ai_connect_foreign($sent) {
    $post = empty($sent['ID']) || !echo_ai_connect_is_marked(get_current_user_id()) ? null : get_post((int) $sent['ID'], ARRAY_A);
    return $post && $post['post_type'] === 'post' && (int) $post['post_author'] !== get_current_user_id() ? $post : null;
}

/** В корзину правкой статуса (так умеет XML-RPC): отказ сразу, иначе WordPress успеет испортить адрес записи. */
add_filter('wp_insert_post_empty_content', 'echo_ai_connect_no_trash', PHP_INT_MAX, 2);
function echo_ai_connect_no_trash($empty, $sent) {
    return $empty || (isset($sent['post_status']) && $sent['post_status'] === 'trash' && echo_ai_connect_foreign($sent) !== null
        && echo_ai_connect_retiring() !== (int) $sent['ID']); // в корзину убирает только сам плагин (retire.php)
}

/**
 * WordPress при любом сохранении заново чистит всю запись: правка одного заголовка вырезала бы из текста iframe, script,
 * form и часть оформления. Поэтому текстовое поле, которое наш пользователь не менял, остается таким, как в базе. То же с
 * прежней версией (revision), которую WordPress сохраняет следом за правкой: по ней клиент возвращается назад.
 * Дата изменения записи тоже прежняя, если текст тот же, в нем только наша ссылка или мы вернули прежний текст: по ней
 * сайт показывает посетителю и поиску «обновлено», а статья не обновилась. Сама версия датирована временем правки.
 */
function echo_ai_connect_unchanged($data, $raw) {
    $id = empty($raw['ID']) ? 0 : (int) $raw['ID'];
    if (!$id && $data['post_type'] === 'revision' && !empty($raw['post_parent'])) {
        $id = (int) $raw['post_parent'];
    }
    $was = $id && echo_ai_connect_is_marked(get_current_user_id()) ? get_post($id, ARRAY_A) : null;
    if ($was && $was['post_type'] === 'post') {
        $date = null;
        foreach (array('post_title', 'post_excerpt', 'post_content', 'post_content_filtered') as $key) {
            if (isset($raw[$key]) && wp_unslash($raw[$key]) === $was[$key]) {
                $data[$key] = wp_slash($was[$key]);
            }
        }
        // Текст, который собрал сам плагин: ссылка (echo_ai_connect_link_save) или новый текст (echo_ai_connect_text_save)
        $ready = echo_ai_connect_ready($id);
        if ($ready && isset($raw['post_content']) && wp_unslash($raw['post_content']) === $ready['text']) {
            $data['post_content'] = $raw['post_content'];
            $date = $ready['date'];
        }
        if ($data['post_type'] === 'revision') { // иначе WordPress возьмет дату записи, а она осталась прежней
            $data['post_date'] = $data['post_modified'] = current_time('mysql');
            $data['post_date_gmt'] = $data['post_modified_gmt'] = current_time('mysql', 1);
        } elseif ($was['post_status'] === 'publish' && $data['post_status'] === 'publish'
            && $data['post_name'] === $was['post_name'] && $data['post_date'] === $was['post_date']
            && ($date || wp_unslash($data['post_content']) === $was['post_content'])) {
            $date = $date ? $date : $was;
            $data['post_modified'] = $date['post_modified'];
            $data['post_modified_gmt'] = $date['post_modified_gmt'];
        }
    }
    return $data;
}

/**
 * Удалить чужую запись можно и без права удалять: сменить автора на себя или спрятать ее другим статусом. Поэтому у чужой записи из правки берем только заголовок, описание и текст, остальное остается каким было.
 */
function echo_ai_connect_keep($data, $sent, $raw = array()) {
    $data = echo_ai_connect_unchanged($data, $raw);
    $was = echo_ai_connect_foreign($sent);
    if ($was && echo_ai_connect_retiring() === (int) $sent['ID']) { // корзина и возврат из нее (retire.php): статус и адрес меняет WordPress
        $kept = get_post_meta((int) $sent['ID'], ECHO_AI_CONNECT_TRASHED, true);
        if ($data['post_status'] === 'publish' && is_array($kept)) { // статья вернулась такой же: и дата изменения прежняя
            $data['post_modified'] = $kept['post_modified'];
            $data['post_modified_gmt'] = $kept['post_modified_gmt'];
        }
        return $data;
    }
    if (!$was) {
        if ($data['post_type'] === 'post' && echo_ai_connect_is_marked(get_current_user_id())) {
            $data['post_author'] = get_current_user_id(); // выдать свою запись за чужую право тоже не дает
        }
        return $data;
    }
    $open = array('post_title', 'post_excerpt', 'post_content', 'post_content_filtered', 'post_modified', 'post_modified_gmt');
    foreach (array_diff(array_keys($data), $open) as $key) {
        if (isset($was[$key])) {
            $data[$key] = wp_slash($was[$key]);
        }
    }
    return $data;
}
add_filter('wp_insert_post_data', 'echo_ai_connect_keep', PHP_INT_MAX, 3);

/** Текст, который собрал плагин, и дата изменения записи с ним (null: новая). Только его WordPress сохранит без чистки. */
function echo_ai_connect_ready($id, $text = null, $date = null) {
    static $ready = array();
    if ($text !== null) {
        $ready[$id] = array('text' => $text, 'date' => $date);
    }
    return isset($ready[$id]) ? $ready[$id] : null;
}

/** Записать собранный текст. Ошибка WordPress или null. */
function echo_ai_connect_write($id, $text, $date) {
    echo_ai_connect_ready($id, $text, $date);
    remove_action('publish_post', '_publish_post_hook', 5); // уведомление о ссылке (pingback) стало бы комментарием у другой записи
    $saved = wp_update_post(wp_slash(array('ID' => $id, 'post_content' => $text)), true);
    return is_wp_error($saved) ? new WP_Error('echo_ai_connect_not_saved', 'Not saved', array('status' => 500)) : null;
}

/** Хеши текста «до» и «после» из просьбы или null. */
function echo_ai_connect_hashes($ask) {
    $hashes = array();
    foreach (array('before', 'after') as $key) {
        if (!isset($ask[$key]) || !is_string($ask[$key]) || !preg_match('/\A[0-9a-f]{64}\z/', $ask[$key])) {
            return null;
        }
        $hashes[] = $ask[$key];
    }
    return $hashes;
}

/**
 * Одна внутренняя ссылка в тексте записи. Текст целиком плагин не принимает: сервер называет место, слова и адрес
 * страницы этого же сайта, а ссылку вставляет и убирает сам плагин. Остальной текст остается прежним до байта, поэтому
 * чистить его незачем. Хеши текста до и после обязательны: запись успели изменить, значит, ничего не пишем.
 */
function echo_ai_connect_same_date($post) {
    return array('post_modified' => $post->post_modified, 'post_modified_gmt' => $post->post_modified_gmt);
}

/** Вставки array(место в байтах, текст) для ссылки или null, если просьба не того вида. $text: текст записи сейчас. */
function echo_ai_connect_link_pieces($ask, $text) {
    foreach (array('style', 'words', 'url') as $key) {
        if (!isset($ask[$key]) || !is_string($ask[$key])) {
            return null;
        }
    }
    $home = home_url('/');
    if (!isset($ask['at']) || !is_int($ask['at']) || $ask['at'] < 0 || $ask['at'] > strlen($text)
        || strpos($ask['url'], $home) !== 0 || preg_match('/[\s"\'<>&?#]/', $home)
        || !preg_match('/\A[A-Za-z0-9\/_.~%-]{1,3000}\z/', substr($ask['url'], strlen($home)))
        || !preg_match('/\A[^<>\[\]{}|$`"\\\\\x00-\x1f]{1,200}\z/u', $ask['words'])) {
        return null;
    }
    $open = '<a href="' . $ask['url'] . '">';
    if ($ask['style'] === 'wrap') { // слова уже стоят в тексте
        return array(array($ask['at'], $open), array($ask['at'] + strlen($ask['words']), '</a>'));
    }
    $line = 'Читайте также: ' . $open . str_replace('&', '&amp;', $ask['words']) . '</a>'
        . (preg_match('/[?!…]\z/u', $ask['words']) ? '' : '.');
    $eol = strpos($text, "\r\n") === false ? "\n" : "\r\n";
    $lines = array(
        'text' => $eol . $eol . $line,
        'html' => $eol . '<p>' . $line . '</p>',
        'block' => $eol . $eol . '<!-- wp:paragraph -->' . $eol . '<p>' . $line . '</p>' . $eol . '<!-- /wp:paragraph -->',
    );
    return isset($lines[$ask['style']]) ? array(array($ask['at'], $lines[$ask['style']])) : null;
}

/** Место в обычном тексте: не внутри тега, комментария, шорткода, скрипта, другой ссылки и похожего. Неясно: нельзя. */
function echo_ai_connect_link_place($text, $at) {
    $before = substr($text, 0, $at);
    $raw = 'script|style|textarea|title|iframe|noscript|noembed|xmp|pre|code|svg|object|video|audio|select';
    $quoted = '"[^"]*"|\'[^\']*\'';
    $marks = '~<!--.*?-->|<(' . $raw . ')(?=[\s/>]).*?</\1\s*>|</?([a-z][\w:-]*)(?:[^<>"\']|' . $quoted . ')*+>'
        . '|\[/?[a-z][\w-]*(?:[^\[\]<>"\']|' . $quoted . ')*+\]~is';
    $rest = preg_replace($marks, '', $before); // null: разобрать не вышло
    if ($rest === null || preg_match('~<(?:[a-z/!?]|\z)|\[[^\]]*\z~i', $rest) || !is_int(preg_match_all($marks, $before, $found, PREG_SET_ORDER))) {
        return false;
    }
    $open = array('a' => 0, 'button' => 0, 'form' => 0);
    foreach ($found as $mark) {
        $name = isset($mark[2]) ? strtolower($mark[2]) : '';
        $close = substr($mark[0], 0, 2) === '</';
        if (!$close && $name !== '' && in_array($name, explode('|', $raw), true)) {
            return false; // открыт и до места не закрыт
        }
        if (isset($open[$name]) && substr($mark[0], -2) !== '/>') {
            $open[$name] = max(0, $open[$name] + ($close ? -1 : 1));
        }
    }
    return array_sum($open) === 0;
}

/** Текст со ссылкой ($undo: без нее) или null: просьба не подходит к этому тексту. */
function echo_ai_connect_link_apply($ask, $text, $undo) {
    $pieces = echo_ai_connect_link_pieces($ask, $text);
    if ($pieces === null) {
        return null;
    }
    if ($undo) {
        if ($ask['style'] === 'wrap' && substr($text, $pieces[0][0] + strlen($pieces[0][1]), strlen($ask['words'])) !== $ask['words']) {
            return null;
        }
        foreach ($pieces as $piece) { // первая уже вынута, поэтому место второй снова прежнее
            if (substr($text, $piece[0], strlen($piece[1])) !== $piece[1]) {
                return null;
            }
            $text = substr($text, 0, $piece[0]) . substr($text, $piece[0] + strlen($piece[1]));
        }
        return $text;
    }
    if (!echo_ai_connect_link_place($text, $ask['at'])
        || ($ask['style'] === 'wrap' && substr($text, $ask['at'], strlen($ask['words'])) !== $ask['words'])) {
        return null;
    }
    foreach (array_reverse($pieces) as $piece) {
        $text = substr($text, 0, $piece[0]) . $piece[1] . substr($text, $piece[0]);
    }
    return $text;
}

/** Страницу собрал конструктор: на сайте показан его текст, а не текст записи, и ссылка в записи никому не видна. */
function echo_ai_connect_builder($id) {
    $keys = array('_elementor_edit_mode', '_fl_builder_enabled', '_et_pb_use_builder', '_bricks_editor_mode', '_bricks_page_content_2',
        'ct_builder_shortcodes', 'ct_builder_json', '_ct_builder_json', '_ct_builder_shortcodes', '_breakdance_data', 'breakdance_data',
        'brizy', 'brizy_post_uid', '_themify_builder_settings_json', 'tve_updated_post', 'panels_data', 'vcv-pageContent',
        '_seedprod_page', 'mfn-page-items');
    foreach ($keys as $key) {
        $value = get_post_meta($id, $key, true);
        if (!empty($value) && !in_array($value, array('off', 'no', 'false', 'default', 'wordpress'), true)) {
            return true;
        }
    }
    $post = get_post($id);
    return $post && $post->post_content_filtered !== ''; // текст пишут в другом виде (Markdown), и он ссылку затрет
}

function echo_ai_connect_link_reply($id) {
    clean_post_cache($id);
    $post = get_post($id);
    $response = new WP_REST_Response(array(
        'plugin' => 'echo-ai-connect',
        'post' => $id,
        'content_sha256' => hash('sha256', $post ? $post->post_content : ''),
        'builder' => echo_ai_connect_builder($id),
        'rewrite' => echo_ai_connect_text_on(), // администратор разрешил и новый текст статьи
    ));
    $response->header('Cache-Control', 'no-store');
    return $response;
}

/** Ссылку ставит только пользователь, которого создал плагин, и только в опубликованной записи, открытой ему для правки. */
function echo_ai_connect_link_allowed($request) {
    $id = absint($request['post']);
    $post = $id ? get_post($id) : null;
    return $post && $post->post_type === 'post' && $post->post_status === 'publish' && $post->post_password === ''
        && echo_ai_connect_is_marked(get_current_user_id()) && current_user_can('edit_post', $id);
}

function echo_ai_connect_link_save($request) {
    $id = absint($request['post']);
    $ask = $request->get_json_params();
    $undo = isset($ask['undo']) && $ask['undo'] === true;
    $hashes = echo_ai_connect_hashes($ask);
    if ($hashes === null) {
        return new WP_Error('echo_ai_connect_bad_link', 'Bad link', array('status' => 422));
    }
    list($from, $to) = $undo ? array_reverse($hashes) : $hashes;
    clean_post_cache($id); // сверяем с базой, а не с кешем объектов
    $post = get_post($id);
    $now = $post->post_content;
    if (hash('sha256', $now) !== $from) {
        return new WP_Error('echo_ai_connect_changed', 'Changed', array('status' => 409));
    }
    $new = echo_ai_connect_link_apply($ask, $now, $undo);
    if ($new === null || hash('sha256', $new) !== $to || (!$undo && echo_ai_connect_builder($id))) {
        return new WP_Error('echo_ai_connect_bad_link', 'Bad link', array('status' => 422));
    }
    $failed = echo_ai_connect_write($id, $new, echo_ai_connect_same_date($post));
    return $failed ? $failed : echo_ai_connect_link_reply($id);
}

/**
 * Новый текст записи по тому же адресу. Сервер присылает куски по порядку: новый текст, который WordPress и так разрешил бы
 * «Автору», и места видео, форм и скриптов в прежнем тексте. Их плагин берет из записи сам, каждое один раз: в присланном
 * тексте ничего такого быть не может, поэтому добавить свой скрипт, подменить или потерять чужой нельзя. Прежний текст сервер возвращает целиком, и плагин примет только тот, который сам заменил.
 */

/** Что в тексте нельзя потерять: видео (и адрес отдельной строкой, из него WordPress делает плеер), формы, скрипты, шорткоды. Список по порядку букв или null, если разобрать не вышло. */
function echo_ai_connect_rich($text) {
    $found = preg_match_all('~<(?:script|style|iframe|object|embed|video|audio|form|input|select|textarea|button|canvas|svg|noscript|template)(?=[\s/>])'
        . '|\[/?(?!(?:caption|wp_caption|gallery)\b)(?:_|\d+-?)?[a-z][\w-]*'
        . '|(?:^[ \t]*|<p(?:\s[^<>]*)?>\s*)https?://[^\s<>"]+(?=\s*</p>|[ \t\r]*$)~im', $text, $marks);
    if (!is_int($found)) {
        return null;
    }
    $marks = array_map('strtolower', $marks[0]);
    sort($marks, SORT_STRING);
    return $marks;
}

/**
 * Ни одна граница кусков ($borders) не стоит внутри парного шорткода: иначе между его частями встал бы другой текст.
 * Одиночный перед таким же парным тоже открыт: WordPress отдаст ему все до ближайшего конца.
 */
function echo_ai_connect_text_whole($text, $borders) {
    if (!is_int(preg_match_all('~\[(/?)((?:_|\d+-?)?[a-z][\w-]*)~i', $text, $codes, PREG_SET_ORDER | PREG_OFFSET_CAPTURE))) {
        return false;
    }
    foreach ($borders as $at) {
        $open = array();
        foreach ($codes as $code) {
            $name = strtolower($code[2][0]);
            $close = $code[1][0] === '/';
            $depth = isset($open[$name]) ? $open[$name] : 0;
            if ($code[0][1] < $at) {
                $open[$name] = max(0, $depth + ($close ? -1 : 1));
            } elseif ($close && $depth > 0) {
                return false;
            }
        }
    }
    return true;
}

/** Текст из кусков или null: просьба не подходит к этому тексту. */
function echo_ai_connect_text_build($parts, $text) {
    if (!is_array($parts) || !$parts || count($parts) > 500) {
        return null;
    }
    $new = '';
    $taken = array();
    $marks = array();
    $borders = array();
    foreach ($parts as $part) {
        $borders[] = strlen($new);
        if (isset($part['text'])) {
            // <title> kses пропускает, а все, что за ним, браузер покажет буквами
            if (!is_string($part['text']) || wp_kses_post($part['text']) !== $part['text'] || echo_ai_connect_rich($part['text']) !== array()
                || stripos($part['text'], '<title') !== false) {
                return null;
            }
            $new .= $part['text'];
            continue;
        }
        if (!isset($part['at'], $part['len']) || !is_int($part['at']) || !is_int($part['len']) || $part['at'] < 0
            || $part['len'] < 1 || $part['len'] > strlen($text) - $part['at']
            || !echo_ai_connect_link_place($text, $part['at']) || !echo_ai_connect_link_place($text, $part['at'] + $part['len'])) {
            return null;
        }
        foreach ($taken as $other) { // дважды одно и то же не берем: вместо второго пропало бы другое
            if ($part['at'] < $other[1] && $other[0] < $part['at'] + $part['len']) {
                return null;
            }
        }
        $taken[] = array($part['at'], $part['at'] + $part['len']);
        $piece = substr($text, $part['at'], $part['len']);
        $marks = array_merge($marks, (array) echo_ai_connect_rich($piece));
        $new .= $piece;
    }
    sort($marks, SORT_STRING);
    // все живое пришло из записи целыми кусками: на стыке двух кусков ничего нового не сложилось
    return echo_ai_connect_rich($text) === $marks && echo_ai_connect_rich($new) === $marks
        && echo_ai_connect_text_whole($text, array_column($taken, 1)) && echo_ai_connect_text_whole($new, $borders) ? $new : null;
}

function echo_ai_connect_text_on() {
    return get_user_meta(get_current_user_id(), ECHO_AI_CONNECT_REWRITE, true) === '1';
}

function echo_ai_connect_text_save($request) {
    $id = absint($request['post']);
    $ask = $request->get_json_params();
    $hashes = echo_ai_connect_hashes($ask);
    $bad = new WP_Error('echo_ai_connect_bad_text', 'Bad text', array('status' => 422));
    if ($hashes === null) {
        return $bad;
    }
    clean_post_cache($id); // сверяем с базой, а не с кешем объектов
    $post = get_post($id);
    if (hash('sha256', $post->post_content) !== $hashes[0]) {
        return new WP_Error('echo_ai_connect_changed', 'Changed', array('status' => 409));
    }
    $was = null;
    if (isset($ask['was'])) { // вернуть прежний текст: он наш и на сайте стоит именно то, чем мы его заменили
        foreach (get_post_meta($id, ECHO_AI_CONNECT_WAS) as $item) {
            $was = is_array($item) && isset($item['sha']) && $item['sha'] === $hashes[1]
                && isset($item['after']) && $item['after'] === $hashes[0] ? $item : $was;
        }
        $new = $was && is_string($ask['was']) ? $ask['was'] : null;
    } else {
        $new = echo_ai_connect_builder($id) ? null : echo_ai_connect_text_build(isset($ask['parts']) ? $ask['parts'] : null, $post->post_content);
    }
    if ($new === null || hash('sha256', $new) !== $hashes[1]) {
        return $bad;
    }
    if (!$was) {
        wp_save_post_revision($id); // прежний текст остается и в версиях записи, если они на сайте включены
        add_post_meta($id, ECHO_AI_CONNECT_WAS, array('sha' => $hashes[0], 'after' => $hashes[1]) + echo_ai_connect_same_date($post));
    }
    $failed = echo_ai_connect_write($id, $new, $was);
    if ($failed) {
        return $failed;
    }
    if ($was) {
        delete_post_meta($id, ECHO_AI_CONNECT_WAS, $was);
    }
    return echo_ai_connect_link_reply($id);
}

// Плагин выключен: сужать право больше некому, поэтому старые записи закрываем. Обновление плагина сюда не попадает
register_deactivation_hook(__FILE__, function () {
    echo_ai_connect_set_old(null);
});

/** Записывать может администратор сайта, пользователь кнопки «Разрешить» и тот, кого администратор выбрал в настройках. */
function echo_ai_connect_can_write() {
    if (current_user_can('manage_options')) {
        return true;
    }
    if (!current_user_can('edit_posts')) {
        return false;
    }
    $user = (int) get_option(ECHO_AI_CONNECT_USER, 0);
    return ($user > 0 && $user === get_current_user_id()) || echo_ai_connect_made(wp_get_current_user());
}

add_action('wp_head', function () {
    $values = echo_ai_connect_values();
    if (is_front_page() || is_home()) { // права подтверждают по главной странице
        if ($values['yandex_verification'] !== '') {
            printf("<meta name=\"yandex-verification\" content=\"%s\" />\n", esc_attr($values['yandex_verification']));
        }
        if ($values['google_verification'] !== '') {
            printf("<meta name=\"google-site-verification\" content=\"%s\" />\n", esc_attr($values['google_verification']));
        }
    }
    if ($values['metrika_id'] === '') {
        return;
    }
    $id = $values['metrika_id']; // только цифры, проверено выше
    ?>
<!-- Yandex.Metrika counter -->
<script>
(function(m,e,t,r,i,k,a){m[i]=m[i]||function(){(m[i].a=m[i].a||[]).push(arguments)};m[i].l=1*new Date();k=e.createElement(t),a=e.getElementsByTagName(t)[0],k.async=1,k.src=r,a.parentNode.insertBefore(k,a)})(window,document,"script","https://mc.yandex.ru/metrika/tag.js","ym");
ym(<?php echo esc_js($id); ?>,"init",{clickmap:true,trackLinks:true,accurateTrackBounce:true});
</script>
<!-- /Yandex.Metrika counter -->
    <?php
}, 1);

/**
 * Описание для поиска и разметка статьи (Schema.org, JSON-LD) у записи, которую создал наш пользователь. Описание это ее
 * краткое описание (отрывок), без SEO-плагина WordPress его в код страницы не выводит. По разметке Яндекс Метрика считает
 * чтение статьи. То и другое может стоять и в шаблоне темы, поэтому список известных плагинов не поможет: оставляем на
 * странице метки, а когда она собрана целиком, смотрим, есть ли на ней другое описание и другая разметка статьи.
 * Начинаем последними и заканчиваем первыми: плагины кеша и сжатия получают страницу уже готовой.
 */
const ECHO_AI_CONNECT_PLACE = '<!-- echo-ai-connect: description -->';
// кавычка и черта не случайны: тема, которая кладет текст статьи в JSON внутри script, их закодирует, и метка там не сработает
const ECHO_AI_CONNECT_ARTICLE = '<!-- echo-ai-connect: "article/" -->';

add_action('template_redirect', 'echo_ai_connect_description', PHP_INT_MAX);
function echo_ai_connect_description() {
    $post = is_singular('post') ? get_queried_object() : null;
    if (!$post || $post->post_status !== 'publish' || $post->post_password !== '' || !echo_ai_connect_is_marked((int) $post->post_author)) {
        return;
    }
    $text = trim(wp_strip_all_tags($post->post_excerpt, true));
    $article = echo_ai_connect_article($post, $text);
    $text = esc_attr($text);
    add_action('wp_head', 'echo_ai_connect_place', 1);
    add_filter('the_content', 'echo_ai_connect_article_place', PHP_INT_MAX);
    ob_start(function ($page, $phase) use ($text, $article) {
        $whole = $phase === (PHP_OUTPUT_HANDLER_START | PHP_OUTPUT_HANDLER_FINAL);
        return echo_ai_connect_describe(echo_ai_connect_markup($page, $article, $whole), $text, $whole);
    });
    $level = ob_get_level();
    add_action('shutdown', function () use ($level) {
        if (ob_get_level() === $level) { // иначе плагин сжатия заберет страницу с меткой мимо нас
            ob_end_flush();
        }
    }, PHP_INT_MIN);
}

function echo_ai_connect_place() {
    echo ECHO_AI_CONNECT_PLACE . "\n";
}

/**
 * Место разметки: конец текста статьи. Метрика берет границы статьи по блоку, в котором стоит разметка: из начала страницы
 * она посчитала бы текстом статьи и меню, и подвал. Свой блок вокруг текста не ставим: он сломал бы отступы темы.
 */
function echo_ai_connect_article_place($content) {
    return in_the_loop() && is_main_query() && get_the_ID() === get_queried_object_id() ? $content . "\n" . ECHO_AI_CONNECT_ARTICLE : $content;
}

/**
 * Страница с описанием на месте метки. Метка просто убирается, если другое описание есть, страницу разобрать не вышло
 * или видна только ее часть ($whole, </head>): тема отдает страницу по кускам, и описание может стоять в другом куске.
 */
function echo_ai_connect_describe($page, $text, $whole) {
    $parts = explode(ECHO_AI_CONNECT_PLACE, $page, 2);
    if (count($parts) < 2) {
        return $page;
    }
    $whole = $whole && $text !== '' && stripos($parts[1], '</head') !== false;
    $other = preg_match('~<meta\s(?:[^>"\']|"[^"]*"|\'[^\']*\')*?(?<![\w-])name\s*=\s*["\']?\s*description(?![\w:.-])~i', $page);
    return $parts[0] . ($whole && $other === 0 ? '<meta name="description" content="' . $text . '" />' : '') . $parts[1];
}

/** Разметка статьи строкой JSON или '', если собрать ее не вышло. «<» и «>» в ней закодированы: закрыть script нечем. */
function echo_ai_connect_article($post, $about) {
    $site = array('@type' => 'Organization', 'name' => echo_ai_connect_name(), 'url' => home_url('/'));
    $name = (string) get_the_author_meta('display_name', $post->post_author);
    // имя, которое администратор вписал в поле «Ник», это человек; иначе автором стоит название сайта, возможно прежнее
    $person = $name !== '' && $name !== $site['name'] && $name === (string) get_the_author_meta('nickname', $post->post_author);
    $link = get_permalink($post);
    $article = array(
        '@context' => 'https://schema.org',
        '@type' => 'BlogPosting',
        '@id' => $link,
        'url' => $link,
        'mainEntityOfPage' => $link,
        'headline' => trim(html_entity_decode(wp_strip_all_tags(get_the_title($post), true), ENT_QUOTES | ENT_HTML5, 'UTF-8')),
        'author' => $person ? array('@type' => 'Person', 'name' => $name) : $site,
        'publisher' => $site,
    );
    if ($about !== '') {
        $article['description'] = html_entity_decode($about, ENT_QUOTES | ENT_HTML5, 'UTF-8');
    }
    foreach (array('datePublished' => 'date', 'dateModified' => 'modified') as $key => $field) {
        $date = get_post_datetime($post, $field);
        if ($date) {
            $article[$key] = $date->format('c');
        }
    }
    $image = get_the_post_thumbnail_url($post, 'full');
    if ($image) {
        $article['image'] = $image;
    }
    $json = $link && $article['headline'] !== '' ? wp_json_encode($article, JSON_HEX_TAG | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) : '';
    return is_string($json) ? $json : '';
}

/**
 * Есть ли на странице разметка статьи от темы или другого плагина: те же виды, что понимает Метрика и ищет сервер
 * (audit_crawl.ARTICLE_TYPES). Страницу разобрать не вышло: считаем, что есть.
 */
function echo_ai_connect_has_article($page) {
    $types = '(?:Article|BlogPosting|NewsArticle|TechArticle)';
    $tag = '~<[a-z](?:[^>"\']|"[^"]*"|\'[^\']*\')*?\sitemtype\s*=\s*(?:"[^"]*|\'[^\']*|[^\s>"\']*)\b' . $types . '\b~i';
    if (preg_match($tag, $page) !== 0 || preg_match_all('~<script\b[^>]*ld\+json[^>]*>(.*?)</script~is', $page, $found) === false) {
        return true;
    }
    foreach ($found[1] as $json) {
        if (preg_match('~"@type"\s*:\s*(?:\[[^\]]*)?"(?:schema:|https?:\\\\?/\\\\?/schema\.org\\\\?/)?' . $types . '"~i', $json) !== 0) {
            return true;
        }
    }
    return false;
}

/** Страница с разметкой статьи: в конце ее текста, а если тема вывела текст мимо the_content, то в начале страницы. */
function echo_ai_connect_markup($page, $json, $whole) {
    $script = $whole && $json !== '' && !echo_ai_connect_has_article($page) ? '<script type="application/ld+json">' . $json . '</script>' : '';
    $parts = explode(ECHO_AI_CONNECT_ARTICLE, $page);
    if (count($parts) > 1) { // текст вывели дважды: разметка одна
        return array_shift($parts) . $script . implode('', $parts);
    }
    $at = $script !== '' ? strpos($page, ECHO_AI_CONNECT_PLACE) : false;
    return $at === false ? $page : substr_replace($page, $script . "\n", $at, 0);
}

function echo_ai_connect_reply($status = 200, $extra = array()) {
    $data = array(
        'plugin' => 'echo-ai-connect',
        'version' => '1.11.0',
        'can_write' => echo_ai_connect_can_write(),
        'keeps_text' => echo_ai_connect_is_marked(get_current_user_id()), // правка заголовка не портит текст записи (echo_ai_connect_unchanged)
        'hides_call' => true, // подпись сайта в ленту Дзена не попадает (dzen.php, echo_ai_connect_dzen_html)
        'values' => echo_ai_connect_values(),
    );
    $response = new WP_REST_Response(array_merge($data, $extra), $status);
    $response->header('Cache-Control', 'no-store');
    return $response;
}

add_action('rest_api_init', function () {
    // По этому маршруту в списке маршрутов сервер узнает, что плагин умеет подключать кнопкой. Данных о сайте в ответе нет
    register_rest_route('echo-ai-connect/v1', '/connect', array(
        'methods' => 'GET',
        'permission_callback' => '__return_true',
        'callback' => function () {
            return new WP_REST_Response(array('plugin' => 'echo-ai-connect', 'version' => '1.11.0'));
        },
    ));
    register_rest_route('echo-ai-connect/v1', '/link/(?P<post>\d+)', array(
        array(
            'methods' => 'GET',
            'permission_callback' => 'echo_ai_connect_link_allowed',
            'callback' => function ($request) {
                return echo_ai_connect_link_reply(absint($request['post']));
            },
        ),
        array(
            'methods' => 'POST',
            'permission_callback' => 'echo_ai_connect_link_allowed',
            'callback' => 'echo_ai_connect_link_save',
        ),
    ));
    register_rest_route('echo-ai-connect/v1', '/text/(?P<post>\d+)', array(
        'methods' => 'POST',
        'permission_callback' => function ($request) {
            return echo_ai_connect_link_allowed($request) && echo_ai_connect_text_on();
        },
        'callback' => 'echo_ai_connect_text_save',
    ));
    register_rest_route('echo-ai-connect/v1', '/settings', array(
        array(
            'methods' => 'GET',
            'permission_callback' => function () {
                return current_user_can('edit_posts');
            },
            'callback' => function () {
                return echo_ai_connect_reply();
            },
        ),
        array(
            'methods' => 'POST',
            'permission_callback' => 'echo_ai_connect_can_write',
            'callback' => function ($request) {
                $body = $request->get_json_params();
                $expected = echo_ai_connect_clean(isset($body['expected']) ? $body['expected'] : null);
                $values = echo_ai_connect_clean(isset($body['values']) ? $body['values'] : null);
                if ($expected === null || $values === null) {
                    return new WP_Error('echo_ai_connect_bad_value', 'Bad value', array('status' => 422));
                }
                if ($expected !== echo_ai_connect_values()) {
                    return echo_ai_connect_reply(409, array('code' => 'echo_ai_connect_changed'));
                }
                echo_ai_connect_save($values);
                return echo_ai_connect_reply();
            },
        ),
    ));
});

add_action('admin_menu', function () {
    add_options_page('Echo AI Connect', 'Echo AI Connect', 'manage_options', 'echo-ai-connect', 'echo_ai_connect_page');
});

add_filter('plugin_action_links_' . plugin_basename(__FILE__), function ($links) {
    $url = esc_url(admin_url('options-general.php?page=echo-ai-connect'));
    array_unshift($links, '<a href="' . $url . '">Настройки</a>');
    return $links;
});

/** Одноразовая метка подключения из ссылки Echo AI: ее проверяет сервер, здесь только вид. */
function echo_ai_connect_state($raw) {
    return is_string($raw) && preg_match('/\A[A-Za-z0-9_.-]{40,1500}\z/', $raw) ? $raw : '';
}

/** Почему подключить кнопкой нельзя, или пустая строка. */
function echo_ai_connect_obstacle() {
    if (is_multisite()) {
        return 'Сайт входит в сеть WordPress. Для сети подключение этой кнопкой не работает: напишите тому, кто прислал ссылку.';
    }
    if (!current_user_can('create_users') || !current_user_can('promote_users')) {
        return 'Нужен администратор сайта: у вашего пользователя нет права создавать пользователей.';
    }
    if (!class_exists('WP_Application_Passwords') || !wp_is_application_passwords_available()) {
        return 'На сайте выключены пароли приложений. Их включает тот, кто ведет сайт: обычно это настройка плагина защиты. Нужен также адрес https.';
    }
    $role = get_role('author');
    if (!$role || !$role->has_cap('publish_posts') || $role->has_cap(ECHO_AI_CONNECT_OLD) || echo_ai_connect_wide($role)) {
        return 'Роль «Автор» на сайте изменена: создать пользователя с обычными правами автора нельзя.';
    }
    return '';
}

/** Отдельный пользователь с ролью «Автор»: прежний, если его создал плагин и роль не меняли, иначе новый. */
function echo_ai_connect_author() {
    $user = echo_ai_connect_ours();
    if ($user) {
        return $user;
    }
    $login = 'echo-ai';
    while (username_exists($login)) {
        $login = 'echo-ai-' . strtolower(wp_generate_password(6, false));
    }
    $id = wp_insert_user(array(
        'user_login' => $login,
        'user_pass' => wp_generate_password(40), // этим паролем никто не входит, он нигде не показывается
        'display_name' => wp_slash(echo_ai_connect_name()),
        'first_name' => 'Echo AI', // так его зовут в списке пользователей: читателям это имя не показывается
        'role' => 'author',
    ));
    if (is_wp_error($id)) {
        return null;
    }
    update_user_meta($id, ECHO_AI_CONNECT_MARK, '1');
    return get_userdata($id);
}

/** Пароли прежних нажатий, которые никуда не дошли (ссылка устарела): ими ни разу не входили. */
function echo_ai_connect_drop_unused($user) {
    foreach (WP_Application_Passwords::get_user_application_passwords($user->ID) as $item) {
        if (isset($item['app_id']) && $item['app_id'] === ECHO_AI_CONNECT_APP && empty($item['last_used'])
            && (int) $item['created'] < time() - HOUR_IN_SECONDS) {
            WP_Application_Passwords::delete_application_password($user->ID, $item['uuid']);
        }
    }
}

/** Администратор нажал «Разрешить». */
add_action('admin_post_echo_ai_connect_allow', function () {
    check_admin_referer('echo_ai_connect_allow');
    $state = echo_ai_connect_state(isset($_POST['echo_state']) ? wp_unslash($_POST['echo_state']) : '');
    if (!current_user_can('manage_options') || $state === '' || echo_ai_connect_obstacle() !== '') {
        wp_die('Подключить не удалось. Откройте ссылку Echo AI еще раз.', '', array('response' => 403, 'back_link' => true));
    }
    $user = echo_ai_connect_author();
    if ($user) {
        echo_ai_connect_drop_unused($user);
    }
    $made = $user && wp_is_application_passwords_available_for_user($user)
        ? WP_Application_Passwords::create_new_application_password($user->ID, array(
            // имя у паролей не повторяется; прежний пароль не трогаем: им, возможно, сейчас пользуется Echo AI
            'name' => 'Echo AI, ' . wp_date('d.m.Y H:i:s') . ' ' . strtolower(wp_generate_password(4, false)),
            'app_id' => ECHO_AI_CONNECT_APP,
        ))
        : null;
    if (!is_array($made)) {
        wp_die('WordPress не дал создать доступ. Возможно, мешает плагин защиты.', '', array('response' => 500, 'back_link' => true));
    }
    echo_ai_connect_set_old(echo_ai_connect_ticked() ? $user : null); // без отметки прежнее разрешение закрывается
    nocache_headers();
    header('Referrer-Policy: no-referrer');
    wp_redirect(ECHO_AI_CONNECT_RETURN . '?' . http_build_query(array(
        'state' => $state,
        'site_url' => site_url('', 'https'),
        'user_login' => $user->user_login,
        'password' => $made[0],
    ), '', '&', PHP_QUERY_RFC3986), 303);
    exit;
});

function echo_ai_connect_ticked() {
    return isset($_POST['echo_old_posts']) && $_POST['echo_old_posts'] === '1';
}

/** Отметка «старые записи»: одна и та же в окне «Разрешить» и на странице настроек. */
function echo_ai_connect_old_box($checked) {
    printf('<p><label><input type="checkbox" name="echo_old_posts" value="1" autocomplete="off"%s> <strong>Разрешить Echo AI исправлять старые записи сайта</strong></label></p>', $checked ? ' checked' : '');
    echo '<p class="description">Пользователь «Echo AI» сможет менять опубликованные записи, которые создали другие: заголовок, описание, ссылки, а слабую статью переписать по тому же адресу. Видео, формы и скрипты в ней останутся, прежний текст мы сохраняем и можем вернуть. Похожие слабые статьи он сможет объединить: адрес слабой поведет на сильную статью или страницу этого сайта. В крайнем случае уберет статью в корзину WordPress. И то и другое можно вернуть, пока отметка стоит; насовсем он не удаляет. Менять страницы, чужие черновики и комментарии он не сможет. Передумаете: снимите отметку в «Настройки», «Echo AI Connect».</p>';
}

function echo_ai_connect_allow_form($state) {
    echo '<div class="card"><h2>Подключить сайт к Echo AI</h2>';
    $obstacle = echo_ai_connect_obstacle();
    if ($obstacle !== '') {
        echo '<p>' . esc_html($obstacle) . '</p></div>';
        return;
    }
    $user = echo_ai_connect_ours(); // подключали раньше: имя мог сменить администратор
    $name = $user ? $user->display_name : echo_ai_connect_name();
    echo '<p>После нажатия «Разрешить» плагин создаст отдельного пользователя «Echo AI» с ролью «Автор» и передаст Echo AI доступ только к нему. Он сможет:</p>'
        . '<ul class="ul-disc"><li>публиковать и менять свои записи, загружать к ним картинки;</li><li>заполнять три поля ниже: номер счетчика и коды подтверждения;</li><li>ставить и убирать на главной странице метатег, которым Дзен подтверждает сайт.</li></ul>'
        . '<p>Автором статей читатели увидят: «' . esc_html($name) . '». Другое имя: впишите его в профиле этого пользователя в поле «Ник» и выберите в «Отображать как».</p>'
        . '<p>Записи, которые он опубликует, сайт отдает еще и открытой лентой для Дзена по адресу /dzen.xml. Она включается сама, в Дзен ее отправляете только вы.</p>'
        . '<p>Остальные настройки, плагины и пользователей он менять не сможет, записи других авторов тоже, если вы не поставите отметку ниже. Ваш пароль не передается. Отключить: удалите пользователя «Echo AI», а его записи передайте другому, если хотите их оставить.</p>'
        . '<p>Нажимайте, только если ждали эту ссылку от тех, кто ведет ваш сайт.</p>';
    echo '<form method="post" action="' . esc_url(admin_url('admin-post.php')) . '"><input type="hidden" name="action" value="echo_ai_connect_allow">';
    printf('<input type="hidden" name="echo_state" value="%s">', esc_attr($state));
    wp_nonce_field('echo_ai_connect_allow');
    echo_ai_connect_old_box(false); // по умолчанию выключено всегда: ставит только человек
    if (echo_ai_connect_open()) {
        echo '<p>Сейчас старые записи открыты. Нажмете «Разрешить» без отметки: закроем.</p>';
    }
    submit_button('Разрешить');
    echo '</form></div>';
}

/** Сайт уже подключен: старые записи открывают и закрывают здесь, подключать сайт заново не нужно. */
function echo_ai_connect_old_form($user, $ours) {
    echo '<div class="card"><h2>Старые записи сайта</h2><form method="post" autocomplete="off">';
    wp_nonce_field('echo_ai_connect_old', 'echo_ai_connect_old_nonce');
    if ($ours) {
        echo_ai_connect_old_box(echo_ai_connect_old($user));
        if (echo_ai_connect_old($user) && empty($user->caps[ECHO_AI_CONNECT_RETIRE])) {
            echo '<p>Отметку поставили до того, как в ней появились новые слова: переписать слабую статью, объединить похожие, убрать в корзину. Прочитайте их и, если согласны, нажмите «Сохранить отметку».</p>';
        }
    } else {
        echo '<p>Права пользователя «Echo AI» на сайте изменили. Старые записи для него все еще открыты, здесь их можно только закрыть.</p>';
    }
    echo '<p>Логин этого пользователя: ' . esc_html($user->user_login) . '</p>'; // в кабинете должен быть подключен он же
    submit_button($ours ? 'Сохранить отметку' : 'Закрыть старые записи');
    echo '</form></div>';
}

/**
 * Что записать из формы настроек: меняем только поля, которые изменил человек. $was: что форма показывала, когда ее
 * открыли. Пока она была открыта, Echo AI мог поставить коды. Одно поле изменили и он, и человек: null, не гадаем.
 */
function echo_ai_connect_merge($was, $sent, $now) {
    foreach ($sent as $key => $value) {
        if ($value === $was[$key] || $value === $now[$key]) {
            continue;
        }
        if ($now[$key] !== $was[$key]) {
            return null;
        }
        $now[$key] = $value;
    }
    return $now;
}

/** Поля формы настроек вместе с выбранным пользователем; приставка was_ у того, что форма показывала. */
function echo_ai_connect_posted($prefix) {
    $raw = array();
    foreach (array_keys(echo_ai_connect_rules()) as $key) {
        $value = isset($_POST[$prefix . $key]) ? $_POST[$prefix . $key] : null;
        $raw[$key] = is_string($value) ? trim(wp_unslash($value)) : ($prefix === '' ? '' : null);
    }
    $values = echo_ai_connect_clean($raw);
    $user = isset($_POST[$prefix . 'echo_ai_user']) ? absint($_POST[$prefix . 'echo_ai_user']) : 0;
    return $values === null ? null : $values + array('user' => $user);
}

function echo_ai_connect_page() {
    if (!current_user_can('manage_options')) {
        return;
    }
    $state = echo_ai_connect_state(isset($_GET['echo_state']) ? wp_unslash($_GET['echo_state']) : '');
    $notice = '';
    if (isset($_POST['echo_ai_connect_nonce'])) {
        check_admin_referer('echo_ai_connect_save', 'echo_ai_connect_nonce');
        $sent = echo_ai_connect_posted('');
        $was = echo_ai_connect_posted('was_'); // null: форма прежней версии плагина, что в ней было, неизвестно
        $values = $sent === null || $was === null ? null : echo_ai_connect_merge($was, $sent,
            echo_ai_connect_values() + array('user' => (int) get_option(ECHO_AI_CONNECT_USER, 0)));
        if ($sent === null) {
            $notice = '<div class="notice notice-error"><p>Не сохранено: номер счетчика состоит только из цифр, а код подтверждения вставляется без тега, только значение content.</p></div>';
        } elseif ($values === null) {
            $notice = '<div class="notice notice-error"><p>Не сохранено: пока страница была открыта, настройки изменились. Ниже то, что записано сейчас. Проверьте и, если нужно, внесите свою правку еще раз.</p></div>';
        } else {
            $user = $values['user'];
            unset($values['user']);
            echo_ai_connect_save($values);
            if ($user > 0 && user_can($user, 'edit_posts')) {
                update_option(ECHO_AI_CONNECT_USER, $user, false);
            } else {
                delete_option(ECHO_AI_CONNECT_USER);
            }
            $notice = '<div class="notice notice-success"><p>Сохранено.</p></div>';
        }
    }
    $ours = echo_ai_connect_ours();
    if (isset($_POST['echo_ai_connect_old_nonce'])) {
        check_admin_referer('echo_ai_connect_old', 'echo_ai_connect_old_nonce');
        $allow = $ours && echo_ai_connect_ticked();
        echo_ai_connect_set_old($allow ? $ours : null); // нашего пользователя нет: право снимаем со всех
        $ours = $ours ? get_userdata($ours->ID) : null; // права в объекте прежние, форма ниже показывает новые
        $role = get_role('author');
        if ($role && $role->has_cap(ECHO_AI_CONNECT_OLD)) { // право идет от роли, личное тут ни при чем
            $notice = '<div class="notice notice-error"><p>Старые записи все еще открыты: на сайте изменили роль «Автор», она сама разрешает менять чужие записи. Уберите это право у роли.</p></div>';
        } else {
            $notice = '<div class="notice notice-success"><p>' . ($allow
                ? 'Сохранено: Echo AI может исправлять старые записи.' : 'Сохранено: старые записи для Echo AI закрыты.') . '</p></div>';
        }
    }
    $values = echo_ai_connect_values();
    $labels = array(
        'metrika_id' => 'Номер счетчика Яндекс Метрики',
        'yandex_verification' => 'Код подтверждения Яндекс Вебмастера',
        'google_verification' => 'Код подтверждения Google Search Console',
    );
    echo '<div class="wrap"><h1>Echo AI Connect</h1>' . $notice; // текст уведомления постоянный, без введенных значений
    if ($state !== '') {
        echo_ai_connect_allow_form($state);
    } elseif ($user = $ours ?: echo_ai_connect_open()) {
        echo_ai_connect_old_form($user, (bool) $ours);
    }
    echo '<form method="post" autocomplete="off">'; // иначе браузер при обновлении вернет в поля прежнее
    wp_nonce_field('echo_ai_connect_save', 'echo_ai_connect_nonce');
    $chosen = (int) get_option(ECHO_AI_CONNECT_USER, 0);
    foreach ($values + array('echo_ai_user' => (string) $chosen) as $key => $value) {
        printf('<input type="hidden" name="was_%s" value="%s" autocomplete="off">', esc_attr($key), esc_attr($value));
    }
    echo '<table class="form-table" role="presentation">';
    foreach ($labels as $key => $label) {
        printf(
            '<tr><th scope="row"><label for="%1$s">%2$s</label></th><td><input class="regular-text" id="%1$s" name="%1$s" value="%3$s" autocomplete="off"></td></tr>',
            esc_attr($key), esc_html($label), esc_attr($values[$key])
        );
    }
    echo '<tr><th scope="row"><label for="echo_ai_user">Кому разрешить заполнять эти поля</label></th><td>';
    wp_dropdown_users(array(
        'name' => 'echo_ai_user',
        'id' => 'echo_ai_user',
        'selected' => $chosen,
        'show_option_none' => 'Только администратору',
        'option_none_value' => 0,
        'show' => 'display_name_with_login',
        'capability' => array('edit_posts'),
    ));
    echo '<p class="description">Выберите пользователя, доступ которого подключен в кабинете Echo AI. Он сможет менять только эти три значения и метатег Дзена, другие настройки сайта ему не открываются. Пользователю с логином echo-ai, которого создала кнопка «Разрешить», это уже можно.</p>';
    echo '</td></tr></table>';
    submit_button('Сохранить');
    echo '</form><p>Пустое поле ничего не выводит на сайт. Удаление плагина стирает и код, и настройки. Описание для поиска и разметку статьи плагин добавляет только к записям пользователя «Echo AI»: смените у записи автора, и они пропадут. Старые записи для Echo AI закрываются, когда плагин выключают. Доступ к своим записям остается: чтобы закрыть и его, удалите пользователя «Echo AI».</p>';
    echo_ai_connect_dzen_form();
    echo '</div>';
}
