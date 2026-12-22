<?php
/**
 * Plugin Name: Echo AI Connect
 * Plugin URI: https://echo-ai.tech/
 * Description: Ставит на сайт код Яндекс Метрики и метатеги подтверждения прав Яндекса и Google. Принимает только номер счетчика и коды подтверждения, произвольный код не принимает.
 * Version: 1.0.0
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

/** Единственные значения, которые плагин хранит и выводит, и их строгий вид. Пустая строка: ничего не выводить. */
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

/** Записывать может администратор сайта или один пользователь, которого администратор выбрал на странице настроек. */
function echo_ai_connect_can_write() {
    if (current_user_can('manage_options')) {
        return true;
    }
    $user = (int) get_option(ECHO_AI_CONNECT_USER, 0);
    return $user > 0 && $user === get_current_user_id() && current_user_can('edit_posts');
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

function echo_ai_connect_reply($status = 200, $extra = array()) {
    $data = array(
        'plugin' => 'echo-ai-connect',
        'version' => '1.0.0',
        'can_write' => echo_ai_connect_can_write(),
        'values' => echo_ai_connect_values(),
    );
    $response = new WP_REST_Response(array_merge($data, $extra), $status);
    $response->header('Cache-Control', 'no-store');
    return $response;
}

add_action('rest_api_init', function () {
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

function echo_ai_connect_page() {
    if (!current_user_can('manage_options')) {
        return;
    }
    $notice = '';
    if (isset($_POST['echo_ai_connect_nonce'])) {
        check_admin_referer('echo_ai_connect_save', 'echo_ai_connect_nonce');
        $raw = array();
        foreach (array_keys(echo_ai_connect_rules()) as $key) {
            $raw[$key] = isset($_POST[$key]) && is_string($_POST[$key]) ? trim(wp_unslash($_POST[$key])) : '';
        }
        $values = echo_ai_connect_clean($raw);
        if ($values === null) {
            $notice = '<div class="notice notice-error"><p>Не сохранено: номер счетчика состоит только из цифр, а код подтверждения вставляется без тега, только значение content.</p></div>';
        } else {
            echo_ai_connect_save($values);
            $user = isset($_POST['echo_ai_user']) ? absint($_POST['echo_ai_user']) : 0;
            if ($user > 0 && user_can($user, 'edit_posts')) {
                update_option(ECHO_AI_CONNECT_USER, $user, false);
            } else {
                delete_option(ECHO_AI_CONNECT_USER);
            }
            $notice = '<div class="notice notice-success"><p>Сохранено.</p></div>';
        }
    }
    $values = echo_ai_connect_values();
    $labels = array(
        'metrika_id' => 'Номер счетчика Яндекс Метрики',
        'yandex_verification' => 'Код подтверждения Яндекс Вебмастера',
        'google_verification' => 'Код подтверждения Google Search Console',
    );
    echo '<div class="wrap"><h1>Echo AI Connect</h1>' . $notice; // текст уведомления постоянный, без введенных значений
    echo '<form method="post">';
    wp_nonce_field('echo_ai_connect_save', 'echo_ai_connect_nonce');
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
        'selected' => (int) get_option(ECHO_AI_CONNECT_USER, 0),
        'show_option_none' => 'Только администратору',
        'option_none_value' => 0,
        'show' => 'display_name_with_login',
        'capability' => array('edit_posts'),
    ));
    echo '<p class="description">Выберите пользователя, доступ которого подключен в кабинете Echo AI. Он сможет менять только эти три значения, другие настройки сайта ему не открываются.</p>';
    echo '</td></tr></table>';
    submit_button('Сохранить');
    echo '</form><p>Пустое поле ничего не выводит на сайт. Удаление плагина стирает и код, и настройки.</p></div>';
}
