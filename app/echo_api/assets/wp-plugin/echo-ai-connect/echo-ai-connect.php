<?php
/**
 * Plugin Name: Echo AI Connect
 * Plugin URI: https://echo-ai.tech/
 * Description: Подключает сайт к Echo AI: по кнопке администратора создает отдельного пользователя с ролью «Автор», ставит код Яндекс Метрики и метатеги подтверждения прав Яндекса и Google. Произвольный код не принимает.
 * Version: 1.1.1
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
// Доступ отправляется только сюда: адрес из запроса не берется
const ECHO_AI_CONNECT_RETURN = 'https://api.echo-ai.tech/api/connections/wordpress/callback';
const ECHO_AI_CONNECT_APP = '6c1f0a52-8d3e-4b7a-9e24-5a1c7d93b0f8';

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

/** Права, которых у нашего пользователя быть не должно: с ними он менял бы чужое. */
function echo_ai_connect_wide($who) {
    foreach (array('manage_options', 'unfiltered_html', 'edit_users', 'edit_others_posts', 'edit_pages', 'install_plugins') as $cap) {
        if ($who->has_cap($cap)) {
            return true;
        }
    }
    return false;
}

/** Пользователь, которого создала кнопка «Разрешить», и его права с тех пор не расширяли. */
function echo_ai_connect_made($user) {
    return get_user_meta($user->ID, ECHO_AI_CONNECT_MARK, true) === '1' && $user->roles === array('author')
        && !echo_ai_connect_wide($user);
}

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

function echo_ai_connect_reply($status = 200, $extra = array()) {
    $data = array(
        'plugin' => 'echo-ai-connect',
        'version' => '1.1.1',
        'can_write' => echo_ai_connect_can_write(),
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
            return new WP_REST_Response(array('plugin' => 'echo-ai-connect', 'version' => '1.1.1'));
        },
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
    if (!$role || !$role->has_cap('publish_posts') || echo_ai_connect_wide($role)) {
        return 'Роль «Автор» на сайте изменена: создать пользователя с обычными правами автора нельзя.';
    }
    return '';
}

/** Отдельный пользователь с ролью «Автор»: прежний, если его создал плагин и роль не меняли, иначе новый. */
function echo_ai_connect_author() {
    // плагин могли удалить и поставить снова: ищем по метке на пользователе, а не по настройке плагина
    foreach (get_users(array('meta_key' => ECHO_AI_CONNECT_MARK, 'meta_value' => '1')) as $user) {
        if (echo_ai_connect_made($user)) {
            return $user;
        }
    }
    $login = 'echo-ai';
    while (username_exists($login)) {
        $login = 'echo-ai-' . strtolower(wp_generate_password(6, false));
    }
    $id = wp_insert_user(array(
        'user_login' => $login,
        'user_pass' => wp_generate_password(40), // этим паролем никто не входит, он нигде не показывается
        'display_name' => 'Echo AI',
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

function echo_ai_connect_allow_form($state) {
    echo '<div class="card"><h2>Подключить сайт к Echo AI</h2>';
    $obstacle = echo_ai_connect_obstacle();
    if ($obstacle !== '') {
        echo '<p>' . esc_html($obstacle) . '</p></div>';
        return;
    }
    echo '<p>После нажатия «Разрешить» плагин создаст отдельного пользователя «Echo AI» с ролью «Автор» и передаст Echo AI доступ только к нему. Он сможет:</p>'
        . '<ul class="ul-disc"><li>публиковать и менять свои записи, загружать к ним картинки;</li><li>заполнять три поля ниже: номер счетчика и коды подтверждения.</li></ul>'
        . '<p>Чужие записи, настройки, плагины и пользователей он менять не сможет. Ваш пароль не передается. Отключить: удалите пользователя «Echo AI», а его записи передайте другому, если хотите их оставить.</p>'
        . '<p>Нажимайте, только если ждали эту ссылку от тех, кто ведет ваш сайт.</p>';
    echo '<form method="post" action="' . esc_url(admin_url('admin-post.php')) . '"><input type="hidden" name="action" value="echo_ai_connect_allow">';
    printf('<input type="hidden" name="echo_state" value="%s">', esc_attr($state));
    wp_nonce_field('echo_ai_connect_allow');
    submit_button('Разрешить');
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
    $values = echo_ai_connect_values();
    $labels = array(
        'metrika_id' => 'Номер счетчика Яндекс Метрики',
        'yandex_verification' => 'Код подтверждения Яндекс Вебмастера',
        'google_verification' => 'Код подтверждения Google Search Console',
    );
    echo '<div class="wrap"><h1>Echo AI Connect</h1>' . $notice; // текст уведомления постоянный, без введенных значений
    if ($state !== '') {
        echo_ai_connect_allow_form($state);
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
    echo '<p class="description">Выберите пользователя, доступ которого подключен в кабинете Echo AI. Он сможет менять только эти три значения, другие настройки сайта ему не открываются. Пользователю «Echo AI», которого создала кнопка «Разрешить», это уже можно.</p>';
    echo '</td></tr></table>';
    submit_button('Сохранить');
    echo '</form><p>Пустое поле ничего не выводит на сайт. Удаление плагина стирает и код, и настройки. Доступ Echo AI к записям при этом остается: чтобы закрыть его, удалите пользователя «Echo AI».</p></div>';
}
