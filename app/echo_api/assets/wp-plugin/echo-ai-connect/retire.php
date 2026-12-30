<?php
/**
 * Старая статья уходит с сайта (решение по Issue #1590): прежний адрес ведет на другую статью или запись лежит в корзине.
 * Оба действия плагин делает только для пользователя «Echo AI» и только по отметке администратора, а чужие записи
 * насовсем не удаляет никогда. Возврат есть у обоих.
 */

if (!defined('ABSPATH')) {
    exit;
}

const ECHO_AI_CONNECT_RETIRE = 'echo_ai_connect_retire'; // право из отметки: ее поставили, когда в ней говорилось и об этом
const ECHO_AI_CONNECT_MOVED = 'echo_ai_connect_moved'; // номер статьи => номер записи, куда ведет ее адрес
const ECHO_AI_CONNECT_TRASHED = '_echo_ai_connect_trashed'; // у записи: в корзину ее убрал плагин, тут ее прежняя дата

/** Куда ведут адреса объединенных статей: номер статьи => номер записи. */
function echo_ai_connect_moved() {
    $moved = get_option(ECHO_AI_CONNECT_MOVED);
    return is_array($moved) ? $moved : array();
}

function echo_ai_connect_moved_save($moved) {
    if ($moved) {
        update_option(ECHO_AI_CONNECT_MOVED, $moved);
    } else {
        delete_option(ECHO_AI_CONNECT_MOVED);
    }
}

/** Адрес записи, на которую можно вести читателя, или пустая строка: открыта всем, на этом же сайте и сама никуда не ведет. */
function echo_ai_connect_goal($to) {
    $post = $to > 0 ? get_post($to) : null;
    $moved = echo_ai_connect_moved();
    if (!$post || !in_array($post->post_type, array('post', 'page'), true) || $post->post_status !== 'publish'
        || $post->post_password !== '' || isset($moved[$post->ID])) {
        return '';
    }
    $url = get_permalink($post);
    // узел, а не начало адреса: плагины перевода дописывают язык к адресу главной
    return is_string($url) && wp_parse_url($url, PHP_URL_HOST) === wp_parse_url(home_url('/'), PHP_URL_HOST) ? $url : '';
}

/**
 * Прежний адрес отвечает 301. Сама статья остается на сайте нетронутой: цель сняли с публикации, закрыли паролем или
 * плагин выключили, и по адресу снова открывается она, а не ошибка.
 */
add_action('template_redirect', 'echo_ai_connect_move', 0);
function echo_ai_connect_move() {
    if (!is_singular('post') || is_preview() || is_feed()) {
        return;
    }
    $moved = echo_ai_connect_moved();
    $id = get_queried_object_id();
    $url = isset($moved[$id]) ? echo_ai_connect_goal((int) $moved[$id]) : '';
    if ($url === '') {
        return;
    }
    $marks = array(); // из параметров переносим только метки рекламы: ?p= или ?page= на новой странице значат другое
    foreach ($_GET as $key => $value) {
        if (is_string($value) && preg_match('/\A(?:utm_\w+|yclid|ysclid|gclid|gbraid|wbraid|fbclid|srsltid|_openstat)\z/', (string) $key)) {
            $marks[$key] = wp_unslash($value);
        }
    }
    if ($marks) {
        $url .= (strpos($url, '?') === false ? '?' : '&') . http_build_query($marks, '', '&', PHP_QUERY_RFC3986);
    }
    // Иначе браузер помнит 301 бессрочно, и возврат статьи посетитель не увидит. Ставим, когда WordPress уже точно
    // переводит: отменил переход другой плагин, и откроется сама статья со своим сроком хранения.
    add_filter('x_redirect_by', function ($by) {
        header('Cache-Control: max-age=3600');
        return $by;
    });
    if (wp_redirect($url, 301, 'Echo AI Connect')) {
        exit;
    }
}

/** В списках блога, поиске и ленте сайта объединенной статьи нет: карточка вела бы не туда, что на ней написано. */
add_action('pre_get_posts', function ($query) {
    if (is_admin() || !$query->is_main_query() || $query->is_singular()) {
        return;
    }
    $away = echo_ai_connect_away();
    if ($away) {
        $query->set('post__not_in', array_merge((array) $query->get('post__not_in'), $away));
    }
});

add_filter('wp_sitemaps_posts_query_args', function ($args) {
    $not = isset($args['post__not_in']) ? (array) $args['post__not_in'] : array();
    $args['post__not_in'] = array_merge($not, echo_ai_connect_away());
    return $args;
});

/** Номера статей, адрес которых сейчас ведет на другую запись. */
function echo_ai_connect_away() {
    $away = array();
    $moved = echo_ai_connect_moved();
    _prime_post_caches(array_values($moved), true, false); // одним запросом, а не по одному на статью
    foreach ($moved as $id => $to) {
        if (echo_ai_connect_goal((int) $to) !== '') {
            $away[] = (int) $id;
        }
    }
    return $away;
}

/** Администратор видит в списке записей, почему статья не открывается. */
add_filter('display_post_states', function ($states, $post) {
    $moved = echo_ai_connect_moved();
    if ($post && isset($moved[$post->ID]) && echo_ai_connect_goal((int) $moved[$post->ID]) !== '') {
        $states['echo_ai_connect_moved'] = 'Echo AI: адрес ведет на «' . esc_html(get_the_title((int) $moved[$post->ID])) . '»';
    }
    return $states;
}, 10, 2);

/** Из корзины статью достал человек: распоряжаться ею дальше нам нельзя. */
add_action('untrashed_post', function ($id) {
    delete_post_meta($id, ECHO_AI_CONNECT_TRASHED);
});

/** Статьи больше нет: пара не должна держать сильную статью занятой. */
add_action('deleted_post', function ($id) {
    $moved = echo_ai_connect_moved();
    if (isset($moved[$id])) {
        unset($moved[$id]);
        echo_ai_connect_moved_save($moved);
    }
});

/**
 * По этой дате WordPress через месяц удалил бы запись из корзины насовсем. Не даем ей появиться, а не стираем потом: чужой
 * плагин может оборвать запрос сразу после корзины.
 */
add_filter('add_post_metadata', function ($done, $id, $key) {
    return $key === '_wp_trash_meta_time' && echo_ai_connect_retiring() === (int) $id ? true : $done;
}, PHP_INT_MAX, 3);

/** Запись, которую плагин прямо сейчас убирает в корзину или достает: остальные запреты для «Echo AI» действуют. */
function echo_ai_connect_retiring($id = null) {
    static $now = 0;
    if ($id !== null) {
        $now = (int) $id;
    }
    return $now;
}

/** Свои статьи Echo AI этим путем не убирает: только чужие опубликованные записи и то, что сам положил в корзину. */
function echo_ai_connect_retire_allowed($request) {
    $id = absint($request['post']);
    $post = $id ? get_post($id) : null;
    if (!$post || $post->post_type !== 'post' || $post->post_password !== '' || (int) $post->post_author === get_current_user_id()
        || echo_ai_connect_is_marked((int) $post->post_author) || !echo_ai_connect_is_marked(get_current_user_id())
        || !current_user_can(ECHO_AI_CONNECT_OLD) || !current_user_can(ECHO_AI_CONNECT_RETIRE)) {
        return false;
    }
    return $post->post_status === 'publish' ? current_user_can('edit_post', $id)
        : $post->post_status === 'trash' && is_array(get_post_meta($id, ECHO_AI_CONNECT_TRASHED, true));
}

/** Прежний адрес записи из корзины свободен: иначе WordPress вернул бы ее с другим. */
function echo_ai_connect_free($post) {
    $slug = get_post_meta($post->ID, '_wp_desired_post_slug', true);
    $slug = is_string($slug) && $slug !== '' ? $slug : $post->post_name; // адрес и раньше кончался на __trashed: WordPress его не менял
    return wp_unique_post_slug($slug, $post->ID, 'publish', $post->post_type, $post->post_parent) === $slug;
}

function echo_ai_connect_retire_reply($id, $to = 0) {
    clean_post_cache($id);
    $post = get_post($id);
    $moved = echo_ai_connect_moved();
    $response = new WP_REST_Response(array(
        'plugin' => 'echo-ai-connect',
        'post' => $id,
        'status' => $post->post_status,
        'content_sha256' => hash('sha256', $post->post_content),
        'to' => isset($moved[$id]) ? (int) $moved[$id] : 0,
        'goal' => $to > 0 && $to !== $id ? echo_ai_connect_goal($to) : '', // адрес записи $to, если вести на нее можно
        'incoming' => count(array_keys($moved, $id)), // сколько адресов ведет на эту статью
        'trash' => (bool) EMPTY_TRASH_DAYS, // корзины на сайте нет: WordPress удалил бы запись насовсем
        'free' => $post->post_status !== 'trash' || echo_ai_connect_free($post),
    ));
    $response->header('Cache-Control', 'no-store');
    return $response;
}

function echo_ai_connect_retire_save($request) {
    $id = absint($request['post']);
    $ask = $request->get_json_params();
    $undo = isset($ask['undo']) && $ask['undo'] === true;
    $do = isset($ask['do']) ? $ask['do'] : '';
    $to = isset($ask['to']) && is_int($ask['to']) ? $ask['to'] : 0;
    $bad = new WP_Error('echo_ai_connect_bad_retire', 'Bad request', array('status' => 422));
    $changed = new WP_Error('echo_ai_connect_changed', 'Changed', array('status' => 409));
    if (!in_array($do, array('move', 'trash'), true) || ($do === 'move') !== ($to > 0)) {
        return $bad;
    }
    clean_post_cache($id); // сверяем с базой, а не с кешем объектов
    $post = get_post($id);
    $moved = echo_ai_connect_moved();
    $was = isset($moved[$id]) ? (int) $moved[$id] : 0;
    if (!$undo) {
        if (!isset($ask['content']) || $ask['content'] !== hash('sha256', $post->post_content) || $post->post_status !== 'publish' || $was) {
            return $changed; // статью успели изменить, убрать или объединить
        }
        if (in_array($id, $moved, true)) {
            return $bad; // сюда уже ведут другие адреса: цепочек не строим
        }
    }
    if ($do === 'move') {
        if ($undo ? $was !== $to : ($to === $id || echo_ai_connect_goal($to) === '')) {
            return $undo ? $changed : $bad;
        }
        $next = $moved;
        unset($next[$id]);
        echo_ai_connect_moved_save($undo ? $next : $next + array($id => $to));
        // Запись сохраняем как есть: по этому событию плагины кеша забывают прежнюю страницу
        $failed = echo_ai_connect_write($id, $post->post_content, echo_ai_connect_same_date($post));
        if ($failed) {
            echo_ai_connect_moved_save($moved);
            return $failed;
        }
        return echo_ai_connect_retire_reply($id, $to);
    }
    $kept = get_post_meta($id, ECHO_AI_CONNECT_TRASHED, true);
    if ($undo ? $post->post_status !== 'trash' || !is_array($kept) || !echo_ai_connect_free($post) : !EMPTY_TRASH_DAYS) {
        return $bad;
    }
    echo_ai_connect_retiring($id);
    if ($undo) {
        remove_action('publish_post', '_publish_post_hook', 5); // уведомления о ссылках уже уходили, когда статья вышла
        add_filter('wp_untrash_post_status', 'echo_ai_connect_publish', PHP_INT_MAX);
        $done = wp_untrash_post($id);
        if ($done && !empty($kept['sticky'])) {
            stick_post($id);
        }
        remove_filter('wp_untrash_post_status', 'echo_ai_connect_publish', PHP_INT_MAX);
    } else {
        delete_post_meta($id, '_wp_trash_meta_time'); // могла остаться от прежней корзины
        // закрепление на главной WordPress в корзине снимает и сам не возвращает
        update_post_meta($id, ECHO_AI_CONNECT_TRASHED, echo_ai_connect_same_date($post) + array('sticky' => is_sticky($id)));
        $done = wp_trash_post($id);
    }
    echo_ai_connect_retiring(0);
    clean_post_cache($id);
    if (!$done || get_post($id)->post_status !== ($undo ? 'publish' : 'trash')) {
        if (!$undo && get_post($id)->post_status !== 'trash') {
            delete_post_meta($id, ECHO_AI_CONNECT_TRASHED);
            delete_post_meta($id, '_wp_trash_meta_status');
        }
        return new WP_Error('echo_ai_connect_not_saved', 'Not saved', array('status' => 500));
    }
    return echo_ai_connect_retire_reply($id);
}

function echo_ai_connect_publish() {
    return 'publish';
}

add_action('rest_api_init', function () {
    register_rest_route('echo-ai-connect/v1', '/retire/(?P<post>\d+)', array(
        array(
            'methods' => 'GET',
            'permission_callback' => 'echo_ai_connect_retire_allowed',
            'callback' => function ($request) {
                return echo_ai_connect_retire_reply(absint($request['post']), absint($request['to']));
            },
        ),
        array(
            'methods' => 'POST',
            'permission_callback' => 'echo_ai_connect_retire_allowed',
            'callback' => 'echo_ai_connect_retire_save',
        ),
    ));
});
