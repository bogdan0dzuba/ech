<?php
/**
 * Лента полных статей для канала сайта в Дзене: /dzen.xml, а где сервер сайта такой адрес сам не отдает в WordPress,
 * /?echo_dzen=1. В ней только опубликованные записи пользователей, которых создала кнопка «Разрешить»: чужие записи,
 * черновики и записи с паролем не идут. Правила те же, что у ленты Echo AI (docs/research/dzen-rss.md): Дзен показывает
 * только p, a, b, i, u, s, h1-h4, blockquote, списки и картинки, поэтому таблица становится списком; копия закрыта от
 * поиска (noindex); призыв обратиться к самой компании в ленту не идет, на сайте он остается.
 */
if (!defined('ABSPATH')) {
    exit;
}

const ECHO_AI_CONNECT_DZEN_ITEMS = 50;
const ECHO_AI_CONNECT_DZEN_UTM = 'utm_source=dzen&utm_medium=social&utm_campaign=echo';
const ECHO_AI_CONNECT_CALL = '~(?<![а-я])(?:закажите|заказывайте|запросите|запрашивайте|доверьте|поручите|запишитесь|записывайтесь|зарегистрируйтесь|оставьте|отправьте|получите|обратитесь|обращайтесь|напишите|пишите|позвоните|звоните|свяжитесь|попробуйте|подключите|подключитесь|начните|воспользуйтесь|приходите|сообщите|уточните)(?![а-я])|скидк|промокод|распродаж~iu';
const ECHO_AI_CONNECT_TO_US = '~(?<![а-я«])(?:напишите|пишите|позвоните|звоните|обратитесь|обращайтесь|приходите)\s+(?:к\s+)?нам(?![а-я])|(?<![а-я«])свяжитесь\s+с\s+нами|(?<![а-я«])(?:по)?звоните(?:\s+по\s+(?:номеру|телефону))?[\s:,]*\+?[78][\s(-]*\d{3}~iu';
// Продающие слова рядом с «у нас», «к нам» или телефоном и своя скидка: приглашение и без имени компании
const ECHO_AI_CONNECT_SELL = '~(?<![а-я])(?:купите|покупайте|приезжайте|заходите|выбирайте|забронируйте|оформите)(?![а-я])~iu';
const ECHO_AI_CONNECT_NEAR = '~(?<![а-яё])(?:у\s+нас|к\s+нам)(?![а-яё])|(?<!\d)\+?[78][\s().‑–—-]*\d{3}[\s().‑–—-]*\d{3}[\s().‑–—-]*\d{2}[\s().‑–—-]*\d{2}(?!\d)~iu';
const ECHO_AI_CONNECT_SALE = '~(?<![а-яё])(?:мы|у\s+нас|наш(?:[аеиу]|ей|его|ему|ем|ими?|их)?)(?![а-яё]).*(?:скидк|промокод|распродаж)|(?:скидк|промокод|распродаж).*(?<![а-яё])(?:у\s+нас|наш(?:[аеиу]|ей|его|ему|ем|ими?|их)?)(?![а-яё])~isu';

const ECHO_AI_CONNECT_DZEN_TAG = 'echo_ai_connect_dzen_tag'; // метатег из Студии Дзена

/** Код из строки метатега zen-verification или null. Остальные метатеги меняют сайт, поэтому сюда не годятся. */
function echo_ai_connect_dzen_code($raw) {
    $name = 'name=["\']zen-verification["\']';
    $code = 'content=(?|"([a-z0-9_=+/.:-]{6,200})"|\'([a-z0-9_=+/.:-]{6,200})\')';
    return is_string($raw) && preg_match("~\\A<meta\\s+(?|$name\\s+$code|$code\\s+$name)\\s*/?>\\z~i", trim($raw), $found) ? $found[1] : null;
}

/** Строка метатега для сайта и формы. Проверяется и при выводе: испорченное значение в базе на страницу не попадет. */
function echo_ai_connect_dzen_line() {
    $code = echo_ai_connect_dzen_code(get_option(ECHO_AI_CONNECT_DZEN_TAG));
    return $code === null ? '' : '<meta name="zen-verification" content="' . $code . '">';
}

add_action('wp_head', function () {
    // только главная: отдельная страница записей это is_home() со своей страницей, /page/2/ это тоже is_front_page()
    $home = !is_paged() && (is_front_page() || (is_home() && !get_queried_object_id()));
    $line = $home ? echo_ai_connect_dzen_line() : '';
    echo $line === '' ? '' : $line . "\n";
});

/** Записать строку метатега, пустая убирает. false: это не метатег подтверждения, на сайте ничего не меняется. */
function echo_ai_connect_dzen_set($raw) {
    $raw = is_string($raw) ? trim($raw) : '-';
    if ($raw === '') {
        delete_option(ECHO_AI_CONNECT_DZEN_TAG);
        return true;
    }
    if (echo_ai_connect_dzen_code($raw) === null) {
        return false;
    }
    update_option(ECHO_AI_CONNECT_DZEN_TAG, $raw);
    return true;
}

// Тот же метатег ставит кабинет Echo AI: права те же, что у кодов подтверждения, другого маршрут не меняет
add_action('rest_api_init', function () {
    register_rest_route('echo-ai-connect/v1', '/dzen', array(
        'methods' => 'POST',
        'permission_callback' => 'echo_ai_connect_can_write',
        'callback' => function ($request) {
            $body = $request->get_json_params();
            if (!is_array($body) || !isset($body['tag']) || !echo_ai_connect_dzen_set($body['tag'])) {
                return new WP_Error('echo_ai_connect_bad_value', 'Bad value', array('status' => 422));
            }
            return new WP_REST_Response(array('tag' => echo_ai_connect_dzen_line()));
        },
    ));
});

/** Поле метатега на странице настроек плагина. Права администратора страница уже проверила. */
function echo_ai_connect_dzen_form() {
    $note = '';
    if (isset($_POST['echo_ai_connect_dzen_nonce'])) {
        check_admin_referer('echo_ai_connect_dzen', 'echo_ai_connect_dzen_nonce');
        $raw = isset($_POST['echo_dzen_tag']) ? wp_unslash($_POST['echo_dzen_tag']) : '';
        if (!echo_ai_connect_dzen_set($raw)) {
            $note = '<div class="notice notice-error"><p>Не сохранено: нужна строка из Студии Дзена целиком, от &lt;meta до знака &gt;. Скопируйте ее там еще раз.</p></div>';
        } elseif (echo_ai_connect_dzen_line() === '') {
            $note = '<div class="notice notice-success"><p>Метатег Дзена убран с сайта.</p></div>';
        } else {
            $note = '<div class="notice notice-success"><p>Сохранено: метатег стоит на главной странице. Если на сайте есть кеш, очистите его.</p></div>';
        }
    }
    echo $note . '<h2>Канал в Дзене</h2><form method="post" autocomplete="off">';
    wp_nonce_field('echo_ai_connect_dzen', 'echo_ai_connect_dzen_nonce');
    printf('<p><label for="echo_dzen_tag">Метатег из Студии Дзена, раздел «Свой сайт»</label></p><p><input class="large-text" id="echo_dzen_tag" name="echo_dzen_tag" value="%s" autocomplete="off"></p>',
        esc_attr(echo_ai_connect_dzen_line()));
    submit_button('Сохранить метатег', 'secondary');
    echo '</form>';
}

add_action('parse_request', 'echo_ai_connect_dzen', 0);
function echo_ai_connect_dzen($wp) {
    if ($wp->request !== 'dzen.xml' && !(isset($_GET['echo_dzen']) && $_GET['echo_dzen'] === '1')) {
        return;
    }
    $feed = echo_ai_connect_dzen_feed();
    if ($feed === '') {
        return; // записей Echo AI нет или сайт закрыт от поиска: обычный ответ сайта «страницы нет»
    }
    // Дальше сайт отвечает как на запрос главной, а ленту отдаем последними: плагин «сайт на ремонте» или «только для своих»
    // на template_redirect закрывает и ее (заглушка на template_include не закрывает, как и обычный /feed/). Страницей «не найдено» она не считается: такие другой плагин мог бы увести на главную.
    $wp->query_vars = array();
    add_filter('redirect_canonical', '__return_false');
    add_action('template_redirect', function () use ($feed) {
        status_header(200);
        header_remove('Link');
        header('Content-Type: application/rss+xml; charset=utf-8');
        header('Cache-Control: public, max-age=300');
        header('X-Content-Type-Options: nosniff');
        echo $feed; // каждое значение экранировано в echo_ai_connect_dzen_item
        exit;
    }, PHP_INT_MAX);
}

/** Вся лента или пустая строка. */
function echo_ai_connect_dzen_feed() {
    $authors = wp_list_pluck(echo_ai_connect_marked(), 'ID');
    if (!$authors || !get_option('blog_public')) { // без авторов WordPress отдал бы записи всех
        return '';
    }
    $posts = get_posts(array(
        'post_type' => 'post', 'post_status' => 'publish', 'has_password' => false, 'author__in' => $authors,
        'numberposts' => ECHO_AI_CONNECT_DZEN_ITEMS, 'orderby' => 'date', 'order' => 'DESC', 'suppress_filters' => true,
    ));
    $items = '';
    foreach ($posts as $post) {
        $items .= echo_ai_connect_dzen_item($post);
    }
    if ($items === '') {
        return '';
    }
    $name = echo_ai_connect_dzen_name();
    return "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        . "<rss version=\"2.0\" xmlns:content=\"http://purl.org/rss/1.0/modules/content/\">\n<channel>\n"
        . '<title>' . echo_ai_connect_xml('Блог ' . $name) . "</title>\n<link>" . echo_ai_connect_xml(home_url('/')) . "</link>\n"
        . '<description>' . echo_ai_connect_xml('Статьи компании ' . $name) . "</description>\n<language>ru</language>\n"
        . $items . "</channel>\n</rss>\n";
}

function echo_ai_connect_dzen_name() {
    $name = trim(wp_specialchars_decode(get_option('blogname'), ENT_QUOTES));
    return $name === '' ? (string) wp_parse_url(home_url(), PHP_URL_HOST) : $name;
}

/** Без знаков, которых в XML быть не может, и без испорченной кодировки: одна такая запись закрыла бы всю ленту. */
function echo_ai_connect_dzen_clean($text) {
    return (string) preg_replace('/[\x00-\x08\x0B\x0C\x0E-\x1F]|\xEF\xBF[\xBE\xBF]/', '', wp_check_invalid_utf8((string) $text, true));
}

function echo_ai_connect_xml($text) {
    return htmlspecialchars(echo_ai_connect_dzen_clean($text), ENT_QUOTES | ENT_XML1, 'UTF-8', true);
}

function echo_ai_connect_dzen_item($post) {
    $url = get_permalink($post);
    $body = echo_ai_connect_dzen_html($post->post_content);
    if (!$url || $body === '') {
        return '';
    }
    list($image, $type) = echo_ai_connect_dzen_image($post);
    $title = html_entity_decode(wp_strip_all_tags($post->post_title), ENT_QUOTES | ENT_HTML5, 'UTF-8');
    $about = html_entity_decode(wp_strip_all_tags($post->post_excerpt, true), ENT_QUOTES | ENT_HTML5, 'UTF-8');
    $body .= echo_ai_connect_dzen_call($post->post_content);
    $source = $url . (strpos($url, '?') === false ? '?' : '&') . ECHO_AI_CONNECT_DZEN_UTM;
    $body = '<figure><img src="' . esc_url($image) . '"></figure>' . "\n" . $body
        . '<p>Источник: <a href="' . esc_url($source) . '">' . esc_html('блог ' . echo_ai_connect_dzen_name()) . '</a></p>';
    return "<item>\n<title>" . echo_ai_connect_xml($title) . "</title>\n<link>" . echo_ai_connect_xml($url) . "</link>\n"
        . '<guid isPermaLink="true">' . echo_ai_connect_xml($url) . "</guid>\n"
        . '<pubDate>' . gmdate('D, d M Y H:i:s', (int) get_post_time('U', true, $post)) . " +0000</pubDate>\n"
        . '<description>' . echo_ai_connect_xml($about) . "</description>\n"
        . "<category>format-article</category>\n<category>noindex</category>\n"
        . '<enclosure url="' . echo_ai_connect_xml($image) . '" type="' . $type . "\"/>\n"
        . '<content:encoded><![CDATA[' . str_replace(']]>', ']]]]><![CDATA[>', echo_ai_connect_dzen_clean($body)) . "]]></content:encoded>\n</item>\n";
}

/** Подпись клиента для Дзена: сервер кладет ее комментарием в запись, на странице ее не видно. Отбор призывов ее не касается:
 * текст проверил сервер (post_calls.py, clean). */
function echo_ai_connect_dzen_call($content) {
    if (!preg_match('~<!-- echo-dzen: (.{1,1500}?) -->~su', $content, $found)) {
        return '';
    }
    $text = html_entity_decode($found[1], ENT_QUOTES | ENT_HTML5, 'UTF-8');
    $html = '';
    $at = 0;
    preg_match_all('~(?<![\w@.-])(https?://)?(?:[\w-]+\.)+[^\W\d_][\w-]+(?::\d+)?(?:[/?#]\S*)?~iu', $text, $links, PREG_SET_ORDER | PREG_OFFSET_CAPTURE);
    foreach ($links as $link) { // те же адреса, что находит сервер (page_call.py, _parts); смещения в байтах
        $shown = preg_replace('~[.,;:!?»)"\']+$~u', '', $link[0][0]);
        $scheme = isset($link[1]) ? $link[1][0] : '';
        $url = $scheme === '' ? 'https://' . $shown : strtolower($scheme) . substr($shown, strlen($scheme));
        $html .= esc_html(substr($text, $at, $link[0][1] - $at)) . '<a href="' . esc_url($url) . '">' . esc_html($shown) . '</a>';
        $at = $link[0][1] + strlen($shown);
    }
    $text = $html . esc_html(substr($text, $at));
    return $text ? "<p>$text</p>\n" : '';
}

/** Обложка записи, если она не уже 700 пикселей и в понятном Дзену виде, иначе одна из картинок плагина. */
function echo_ai_connect_dzen_image($post) {
    $id = (int) get_post_thumbnail_id($post);
    $type = $id ? (string) get_post_mime_type($id) : '';
    $image = $id ? wp_get_attachment_image_src($id, 'full') : false;
    if ($image && $image[1] >= 700 && in_array($type, array('image/png', 'image/jpeg', 'image/gif'), true)) {
        return array($image[0], $type);
    }
    return array(plugins_url('dzen-' . ($post->ID % 12 + 1) . '.png', __FILE__), 'image/png');
}

/** Имя сайта в тексте: без формы собственности и кавычек, у русских слов любое окончание. null: имя слишком короткое. */
function echo_ai_connect_dzen_ours() {
    static $rule = false;
    if ($rule !== false) {
        return $rule;
    }
    $name = explode(',', str_replace(array('ё', 'Ё'), array('е', 'Е'), echo_ai_connect_dzen_name()))[0];
    $words = preg_split('~[\s«»"\'“”„-]+~u', $name, -1, PREG_SPLIT_NO_EMPTY);
    $words = preg_grep('~^(?:ооо|оао|зао|пао|ао|ип|нко|ано|компания)$~iu', $words ? $words : array(), PREG_GREP_INVERT);
    if (preg_match('~^.{0,2}$~u', implode('', $words))) {
        return $rule = null;
    }
    $some = count($words) > 1 ? '~^[а-я]{3,}$~iu' : '~^[а-я]{5,}$~iu';
    $stems = array();
    foreach ($words as $word) {
        $stems[] = preg_match($some, $word)
            ? preg_replace('~(?:[ая]я|[иыо]й|[иыое]е|[аеиоуыьэюяй])$~iu', '', $word) . '[а-я]{0,3}' : preg_quote(esc_html($word), '~');
    }
    return $rule = '~(?<![а-яa-z0-9])' . implode('[\s«»"\x{A0}-]+', $stems) . '(?![а-яa-z0-9])~iu';
}

/** Призыв обратиться к самой компании: «позвоните нам», призыв рядом с ее именем или со ссылкой на страницу сайта, кроме статей. */
function echo_ai_connect_dzen_pitch($html) {
    $text = wp_strip_all_tags($html);
    $call = preg_match(ECHO_AI_CONNECT_CALL, $html);
    if (preg_match(ECHO_AI_CONNECT_TO_US, $html) || preg_match(ECHO_AI_CONNECT_SALE, $text)
        || (($call || preg_match(ECHO_AI_CONNECT_SELL, $text)) && preg_match(ECHO_AI_CONNECT_NEAR, $text))) {
        return true;
    }
    if (!$call) {
        return false;
    }
    $ours = echo_ai_connect_dzen_ours();
    if ($ours !== null && preg_match($ours, str_replace(array('ё', 'Ё'), array('е', 'Е'), $text))) {
        return true;
    }
    preg_match_all('~href="([^"]+)"~', $html, $links);
    $own = preg_replace('~^www\.~', '', strtolower((string) wp_parse_url(home_url(), PHP_URL_HOST)));
    foreach ($links[1] as $link) {
        $link = wp_specialchars_decode($link);
        $host = strtolower((string) wp_parse_url($link, PHP_URL_HOST));
        if ($host !== $own && substr($host, -strlen($own) - 1) !== '.' . $own) {
            continue;
        }
        if (preg_match('~^/(?:blog|stati|articles|news)(?:/|$)~', (string) wp_parse_url($link, PHP_URL_PATH))) {
            continue;
        }
        $id = url_to_postid($link); // ссылка на запись это польза, на главную, услугу или контакты это приглашение
        if (!$id || get_post_type($id) !== 'post') {
            return true;
        }
    }
    return false;
}

/** Текст абзаца, пункта или заголовка без предложений с призывом. Остаток без начала непонятен: тогда убираем целиком. */
function echo_ai_connect_dzen_said($html) {
    $said = preg_split('~(?<=[.!?])\s+(?=(?:<[^>]+>)?[«А-ЯA-Z])~u', $html);
    if (!$said) {
        return echo_ai_connect_dzen_pitch($html) ? '' : $html;
    }
    $kept = array_values(array_filter($said, function ($one) {
        return !echo_ai_connect_dzen_pitch($one);
    }));
    if (count($kept) === count($said)) {
        return $html;
    }
    foreach ($kept as $one) { // выделение или ссылка тянется на несколько предложений
        foreach (array('a', 'b', 'i', 'u', 's') as $tag) {
            if (preg_match_all('~<' . $tag . '[\s>]~', $one) !== substr_count($one, "</$tag>")) {
                return '';
            }
        }
    }
    return $kept && $kept[0] === $said[0] ? implode(' ', $kept) : '';
}

/**
 * Строка таблицы становится пунктом: первый столбец жирным, дальше «подпись столбца: значение». Столбцы, пустые во всех
 * строках, называем под списком: на них ссылается текст статьи.
 */
function echo_ai_connect_dzen_table($match) {
    preg_match_all('~<tr\b[^>]*>(.*?)</tr>~is', $match[0], $found);
    $head = array();
    $rows = array();
    foreach ($found[1] as $row) {
        preg_match_all('~<t([hd])\b[^>]*>(.*?)</t\1>~is', $row, $cells);
        $texts = array_map(function ($cell) {
            return trim(wp_kses(preg_replace('~</?(?:strong|b)\b[^>]*>|</?p\b[^>]*>|<br\b[^>]*>~i', ' ', $cell), array('a' => array('href' => true))));
        }, $cells[2]);
        if (!$head && !$rows && $texts && !in_array('d', array_map('strtolower', $cells[1]), true)) {
            $head = $texts;
        } elseif ($texts) {
            $rows[] = $texts;
        }
    }
    $blank = array();
    foreach (array_slice($head, 1, null, true) as $i => $label) {
        if ($label !== '' && $rows && implode('', array_column($rows, $i)) === '') {
            $blank[] = $label;
        }
    }
    $many = count($head) - count($blank) > 2 || !$head;
    $items = '';
    foreach ($rows as $texts) {
        $first = (string) array_shift($texts);
        $rest = array();
        foreach ($texts as $i => $text) {
            if ($text !== '') {
                $label = $many && isset($head[$i + 1]) ? $head[$i + 1] : ''; // подпись единственного столбца у каждой строки только мешает
                $rest[] = $label === '' ? $text : $label . ': ' . $text;
            }
        }
        $end = !$rest || preg_match('~[.?!:…]$~u', wp_strip_all_tags($first)) ? '' : (count($texts) > 1 && $many ? '.' : ':');
        $line = trim(($first === '' ? '' : "<b>$first</b>$end ") . implode('; ', $rest));
        $items .= $line === '' || echo_ai_connect_dzen_pitch($line) ? '' : "<li>$line</li>";
    }
    return $items === '' ? '' : "<ul>$items</ul>\n" . ($blank ? '<p>Заполните сами: ' . implode(', ', $blank) . ".</p>\n" : '');
}

/** Полный адрес для ссылки или картинки, или пустая строка: якорь этой же страницы, почта и телефон в Дзене никуда не ведут. */
function echo_ai_connect_dzen_url($attributes, $name) {
    $url = preg_match('~\b' . $name . '\s*=\s*(["\'])(.*?)\1~is', $attributes, $found) ? trim(wp_specialchars_decode($found[2])) : '';
    if (preg_match('~^/(?!/)~', $url)) {
        $url = preg_replace('~^(https?://[^/]+).*~i', '$1', home_url()) . $url;
    }
    return preg_match('~^https?://~i', $url) ? esc_url($url) : '';
}

/** Текст записи в разметке, которую показывает Дзен. Не разобрали: пустая строка, и записи в ленте нет. */
function echo_ai_connect_dzen_html($content) {
    $content = (string) preg_replace('~<!-- echo-podpis -->.*?<!-- /echo-podpis -->~s', '', $content); // у Дзена своя подпись
    $html = preg_replace('~<!--.*?-->|<(script|style|form|iframe|noscript|svg|video|audio|object|button)\b.*?</\1\s*>~is', '', strip_shortcodes($content));
    if (!has_blocks($content)) {
        $html = wpautop((string) $html); // как сам WordPress: редактор хранит абзацы без разметки
    }
    $html = str_replace(array('&nbsp;', '&#160;', "\xC2\xA0"), ' ', (string) $html);
    $table = '~(?:<figure\b[^>]*>\s*)?<table\b.*?</table>(?:\s*<figcaption\b.*?</figcaption>)?(?:\s*</figure>)?~is';
    $html = preg_replace_callback($table, 'echo_ai_connect_dzen_table', $html);
    $html = preg_replace_callback('~<pre\b[^>]*>(.*?)</pre>~is', function ($code) { // каждая строка кода своим абзацем
        $lines = preg_grep('~\S~', preg_split('~\n|<br\b[^>]*>~i', $code[1]));
        return '<blockquote><p>' . implode('</p><p>', $lines) . '</p></blockquote>';
    }, (string) $html);
    $swap = array(
        '~<(/?)strong\b[^>]*>~i' => '<$1b>', '~<(/?)em\b[^>]*>~i' => '<$1i>', '~<(/?)(?:del|strike)\b[^>]*>~i' => '<$1s>',
        '~<(/?)h[56]\b[^>]*>~i' => '<$1h4>', '~<br\b[^>]*>~i' => ' ',
    );
    $html = preg_replace(array_keys($swap), array_values($swap), (string) $html);
    $html = preg_replace_callback('~<a\b([^>]*)>(.*?)</a>~is', function ($link) {
        $url = echo_ai_connect_dzen_url($link[1], 'href');
        return $url === '' ? $link[2] : '<a href="' . $url . '">' . $link[2] . '</a>';
    }, (string) $html);
    $html = preg_replace_callback('~<img\b([^>]*)>~i', function ($image) {
        $url = echo_ai_connect_dzen_url($image[1], 'src');
        return $url === '' ? '' : '<img src="' . $url . '">';
    }, (string) $html);
    $none = array();
    $html = wp_kses((string) $html, array(
        'p' => $none, 'a' => array('href' => true), 'b' => $none, 'i' => $none, 'u' => $none, 's' => $none, 'h1' => $none, 'h2' => $none,
        'h3' => $none, 'h4' => $none, 'blockquote' => $none, 'ul' => $none, 'ol' => $none, 'li' => $none,
        'img' => array('src' => true), 'figure' => $none, 'figcaption' => $none,
    ), array('http', 'https'));
    $html = preg_replace('~<p>\s*(?:<a [^>]*>)?\s*(<img [^>]*>)\s*(?:</a>)?\s*</p>~', '<figure>$1</figure>', (string) $html);
    $html = preg_replace('~<figure>(?:(?!</figure>|<img ).)*+</figure>~s', '', (string) $html); // ролик и вставка без картинки
    // Призывы ищем в каждом куске текста между блоками: и в цитате, и в пункте с вложенным списком. Текст вне блоков это абзац
    $parts = preg_split('~(</?(?:p|li|ul|ol|blockquote|figure|figcaption|h[1-4])>)~', (string) $html, -1, PREG_SPLIT_DELIM_CAPTURE);
    $html = '';
    $open = array();
    foreach ($parts ? $parts : array() as $i => $part) {
        if ($i % 2) {
            if ($part[1] === '/') {
                array_pop($open);
            } else {
                $open[] = trim($part, '<>');
            }
            $html .= $part;
            continue;
        }
        $block = end($open);
        $text = trim($part) === '' ? '' : echo_ai_connect_dzen_said(trim($part));
        if ($block && $block[0] === 'h') {
            $text = preg_replace('~</?b>~', '', $text);
        }
        $html .= $text === '' ? '' : ($block ? $text : "<p>$text</p>");
    }
    // что осталось пустым без призывов: пункт, список, цитата, раздел
    do {
        $was = $html;
        $html = preg_replace('~<(p|li|ul|ol|blockquote|figure|figcaption|b|i|u|s)>\s*</\1>\s*~', '', (string) $html);
        $html = preg_replace_callback('~<h([1-4])>(?:(?!</h\1>).)*+</h\1>\s*(?=<h([1-4])>|$)~s', function ($head) {
            return isset($head[2]) && $head[2] > $head[1] ? $head[0] : '';
        }, (string) $html);
    } while ($html !== $was);
    $html = trim((string) $html);
    return $html === '' ? '' : $html . "\n";
}
