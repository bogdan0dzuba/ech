"""Мобильная страница, на которой человек по ссылке подтверждает доступ к аналитике одного сайта (решение 1241)."""
import secrets

from fastapi.responses import HTMLResponse

from echo_api import access_github_page, access_social_page, access_telegram, tg_channel


def page() -> HTMLResponse:
    nonce = secrets.token_urlsafe(24)
    html = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Подключение · Echo AI</title>
<style nonce="NONCE">
* { box-sizing: border-box }
body { margin: 0; background: #f3f5f8; color: #182333; font: 16px/1.5 system-ui,sans-serif }
main { max-width: 480px; margin: 0 auto; padding: 24px 16px 40px }
h1 { font-size: 26px; line-height: 1.2; margin: 12px 0 }
h2 { font-size: 20px; margin: 0 }
p { margin: 8px 0 16px }
.brand { font-weight: 700; color: #3159a5 }
#notice { position: sticky; top: 8px; z-index: 1; box-shadow: 0 4px 16px rgba(20, 40, 80, .18) }
.card { background: white; border: 1px solid #dce2ea; border-radius: 16px; padding: 20px; margin: 16px 0;
  overflow-wrap: anywhere }
button {
  font: inherit; font-weight: 600; min-height: 48px; border: 0; border-radius: 10px;
  padding: 10px 16px; width: 100%; cursor: pointer; background: #2358b8; color: white; margin-top: 8px
}
button.secondary { background: #edf1f7; color: #253c60 }
li > .button, li > button { margin-top:8px; }
a.button {
  display: block; text-align: center; text-decoration: none; font-weight: 600; min-height: 48px; border-radius: 10px;
  padding: 12px 16px; background: #edf1f7; color: #253c60
}
ol, ul { margin: 8px 0; padding-left: 22px }
summary { cursor: pointer; padding: 12px 0; min-height: 48px; color: #2358b8; font-weight: 600 }
summary:focus-visible { outline: 3px solid #e19b22; outline-offset: 2px }
li { margin-bottom: 14px }
code {
  display: block; padding: 10px; border-radius: 8px; background: #f3f5f8; overflow-wrap: anywhere; user-select: all
}
textarea, input {
  font: inherit; width: 100%; margin-top: 8px; padding: 10px; border: 1px solid #dce2ea; border-radius: 8px
}
input[type=checkbox], input[type=radio] { width: 24px; height: 24px; margin: 0; padding: 0; flex: none }
label { display: flex; gap: 10px; align-items: flex-start; padding: 10px 0; font-size: 14px }
button:disabled { opacity: .55; cursor: wait }
button:focus-visible, input:focus-visible { outline: 3px solid #e19b22; outline-offset: 2px }
.muted { color: #46566b; font-size: 14px }
.important { background: #fff1cc; border: 1px solid #e0b34a; border-radius: 10px; padding: 12px 14px }
.path span { display: inline-block; border: 1px solid #c5cfdc; border-radius: 6px; padding: 0 8px; font-weight: 600 }
.status { font-weight: 600 }
a { color: #2358b8 }
[hidden] { display: none!important }
</style>
</head>
<body><main>
<div class="brand">Echo AI</div>
<h1>Подключение сайта</h1>
<div id="notice" role="status" aria-live="polite" class="card" hidden></div>
<button id="retry" hidden>Повторить</button>
<section id="content" hidden>
<p>Сайт: <strong id="domain"></strong></p>
<div id="asker" class="card" hidden></div>
<p id="intro">Подтвердите доступ, остальное мы настроим сами. Регистрация в Echo AI не нужна.
Мы берем данные только этого сайта. Ваши пароли нам не передаются.</p>
<p id="inapp" class="card" hidden>Вы открыли ссылку внутри приложения. Google там не дает войти: откройте страницу в
обычном браузере или скопируйте ссылку.</p>
<div id="cards"></div>
<p id="done" class="card status" hidden></p>
<button class="secondary" id="copy">Скопировать ссылку</button>
<p class="muted">Отозвать доступ можно в любой момент в настройках аккаунта Яндекса или Google,
а бота убрать из администраторов канала, ключ ВКонтакте удалить в настройках сообщества.
<span id="wpoff" hidden>Доступ к сайту закроется, когда вы удалите на нем
пользователя «Echo AI», его записи передайте другому.</span>
<a href="https://echo-ai.tech/politika-konfidencialnosti/" target="_blank" rel="noopener noreferrer">Как мы
обращаемся с данными</a></p>
</section>
<noscript><p>Для подключения включите JavaScript в браузере.</p></noscript>
</main>
<script nonce="NONCE">
(() => {
 const by = id => document.getElementById(id);
 const key = 'echo_access_token';
 const fragment = location.hash.slice(1);
 let token = fragment, busy = false, counter = false, addSite = false, ga4 = false, last = null;
 let dead = false; // ссылка больше не действует
 // секрет остается в адресе, пока человек не ушел в сервис: иначе «Открыть в браузере» откроет пустую страницу
 const tgSkip = 'echo_access_tg_skip', netSkip = 'echo_access_net_skip', folderKey = 'echo_wp_folder';
 if (fragment) { try { [key, tgSkip, netSkip].forEach(k => sessionStorage.removeItem(k)); } catch (_) {} }
 else { try { token = sessionStorage.getItem(key) || ''; } catch (_) {} }
 const inApp = Boolean(window.TelegramWebviewProxy || window.TelegramWebview ||
   /; wv|Telegram|Instagram|FBAN|FBAV/.test(navigator.userAgent));
 const notice = message => { by('notice').textContent = message; by('notice').hidden = !message; };
 // кто просит доступ (`_asker` в access_routes). О сотруднике говорим, только если это подтвердил сервер
 let staff = false;
 // согласие на просмотр: его требует Google, политика (site/lib/google-policy.mjs) ссылается на эти слова
 const googleSeen = () => (staff ? 'Числа Google увидит сотрудник Echo AI, который ведет ваш сайт'
   : 'Числа Google будут видны тому, кто просит доступ, и участникам его проекта в Echo AI') +
   ': подключая, вы соглашаетесь.';
 // Analytics называем, только если Google о нем спросит (ECHO_GOOGLE_SCOPES)
 const googleWhat = () => 'Search Console показывает, как сайт виден в поиске Google и каких страниц там нет' +
   (ga4 ? ', Analytics считает посещения. ' : '. ');
 const services = {
   yandex: {name:'Яндекс', host:'oauth.yandex.ru', about:'Метрика считает, сколько людей зашло на ' +
     'сайт. Вебмастер показывает, как сайт виден в поиске Яндекса.'},
   google: {name:'Google', host:'accounts.google.com', get about() { return googleWhat() + 'Мы только читаем. ' +
     'Если сайта там нет или вы об этом не слышали, пропустите этот шаг. ' + googleSeen(); }}
 };
 const addText = 'Если этого сайта в вашем Search Console нет, мы сами добавим его и подтвердим, что он ваш: на ' +
   'WordPress можем поставить код подтверждения через плагин. Другие сайты и настройки мы не меняем. На странице ' +
   'Google поставьте все галочки, сами они не стоят. Не хотите: выберите «Только чтение, ничего не добавлять».';
 // отказ от добавления сайта: Google просит только чтение, как у второй кнопки Яндекса
 const googleReadOnly = card => { if (addSite) add(card, 'button', 'Только чтение, ничего не добавлять', 'secondary')
   .onclick = () => connect('google', false); };
 const googleAbout = () => googleWhat() + addText + ' Нет аккаунта Google: пропустите этот шаг. ' + googleSeen();
 const unverified = 'Яндекс может предупредить, что сервис еще не верифицирован: эту проверку мы пока не прошли. ' +
   'Продолжайте, только если знаете того, кто прислал ссылку.';
 const labels = {connected:'Подключено', skipped:'Пропущено', failed:'Не подключилось',
   missing:'В этом аккаунте сайта нет', lost:'Доступ перестал работать', off:'Отключено'};
 const rightNames = {gsc:'Search Console', ga4:'Google Analytics'};
 const reasons = {
   denied:'Доступ не подтвержден. Если это случайность, попробуйте еще раз.',
   scopes:'Доступ дан не полностью. Попробуйте еще раз. Если на странице входа у прав есть галочки, ' +
     'поставьте все: сами они могут не стоять.',
   other_account:'Сервис уже подключен. Если аккаунт нужно сменить, напишите тому, кто прислал ссылку.',
   unavailable:'Сервис не ответил. Попробуйте еще раз через минуту.',
   too_many:'В этом аккаунте очень много сайтов, нужный среди них не нашелся. Войдите в другой аккаунт или напишите ' +
     'тому, кто прислал ссылку.',
   saved:'Раньше сайт был подключен через другой аккаунт. Войдите в него. Если его больше нет, напишите тому, кто ' +
     'прислал ссылку.',
   unproven:'',
   expired:'Вход не завершился. Нажмите кнопку еще раз и не меняйте браузер: на вход есть 10 минут. Ссылка действует.',
   disconnected:'Сервис отключили, пока вы входили. Если он нужен, попросите новую ссылку у того, кто ее прислал.',
   unproven_kept:'Добавить этот доступ не получилось: в аккаунте не видно прав на сайт или доступ дан не полностью.'
 };
 async function request(path, data, known = texts) {
   // ответа нет: прерываем, иначе кнопки остались бы выключены. Дольше ждем только то, где сервер сам ходит наружу
   const limit = new AbortController();
   let refusal = null; // сервер ответил отказом. Все остальное у записи (обрыв, шлюз) это «неизвестно»: могла пройти
   const timer = setTimeout(() => limit.abort(), ['status', 'start', 'skip'].includes(path) ? 20000 : 45000);
   try {
     const response = await fetch('/access-link/' + path, {
       method:'POST', headers:{'Content-Type':'application/json'},
       body:JSON.stringify(data), credentials:'same-origin', cache:'no-store',
       referrerPolicy:'no-referrer', signal:limit.signal
     });
     if (response.status === 410) throw refusal = new Error('gone');
     if (!response.ok) {
       const failure = await response.json().catch(() => ({}));
       if (typeof known[failure.error] === 'string') throw refusal = new Error(failure.error);
       if (response.status < 500) throw refusal = new Error('request');
       throw new Error('gateway');
     }
     return await response.json();
   } catch (_) {
     // сорвалось чтение: ничего не менялось, прежний экран остается
     throw refusal || new Error(path === 'status' ? 'request' : limit.signal.aborted ? 'timeout' : 'unknown');
   } finally { clearTimeout(timer); }
 }
 function add(parent, tag, text, cls) {
   const item = document.createElement(tag);
   item.textContent = text;
   if (cls) item.className = cls;
   parent.append(item);
   return item;
 }
 const unfolded = new Set(); // после проверки карточки рисуются заново: раскрытое остается раскрытым
 const fold = (parent, title) => {
   const item = add(parent, 'details', '');
   item.open = unfolded.has(title);
   item.ontoggle = () => unfolded[item.open ? 'add' : 'delete'](title);
   add(item, 'summary', title);
   return item;
 };
 // шаг тем временем завершили в другом браузере или отключили в кабинете: ссылка действует, показываем, как стало
 const stepRun = action => run(async () => {
   try { await action(); }
   catch (error) {
     if (['step_done', 'disconnected'].includes(error.message)) show(await request('status', {token}));
     throw error;
   }
 });
 let warned = false;
 const connect = (id, create) => stepRun(async () => {
   // шаг Google пропущен, и совета сменить браузер на экране нет: предупреждаем до ухода, второе нажатие ведет дальше
   if (id === 'google' && inApp && by('inapp').hidden && !warned) {
     warned = true;
     return notice('Вы открыли ссылку внутри приложения, Google там обычно не дает войти. Откройте страницу в ' +
       'обычном браузере или скопируйте ссылку кнопкой внизу.');
   }
   try { sessionStorage.setItem(key, token); } catch (_) { throw new Error('storage'); }
   const result = await request('start', {token, provider:id, create, counter: create && counter,
     ...(create && id === 'google' && addSite ? {add: true} : {})});
   const url = new URL(result.url);
   if (url.protocol !== 'https:' || url.username || url.password ||
     url.hostname !== services[id].host || url.port) throw new Error('url');
   history.replaceState(null, '', location.pathname);
   location.assign(url.href);
 });
 // Telegram-канал: бот в администраторы, код в канал, подтверждение. Правила канала на сервере (access_telegram)
 let tgCode = '', tgUntil, tgTimer = 0, tgStatus = '', tgSkipped = false;
 try { tgSkipped = sessionStorage.getItem(tgSkip) === '1'; } catch (_) {} // переживает уход в Яндекс и обратно
 const tgSetSkip = value => {
   tgSkipped = value;
   try { if (value) sessionStorage.setItem(tgSkip, '1'); else sessionStorage.removeItem(tgSkip); } catch (_) {}
 };
 const tgName = tg => tg.channel_title ? '«' + tg.channel_title + '»' + (tg.channel ? ' (@' + tg.channel + ')' : '')
   : tg.channel ? '@' + tg.channel : 'без названия';
 const tgRun = action => run(async () => {
   try { await action(); }
   catch (error) {
     // код устарел или канал подключили в кабинете: показываем, как стало
     if (['code_expired', 'already_connected'].includes(error.message)) show(await request('status', {token}));
     throw error;
   }
 });
 const tgAsk = () => tgRun(async () => {
   const {code, ...tg} = await request('telegram/code', {token});
   tgSetSkip(false); tgBot = false; tgCode = code; tgUntil = tg.expires_at; show({...last, telegram: tg});
 });
 const botTrouble = ['bot_not_admin', 'bot_removed', 'no_post_right', 'channel_not_found'];
 let tgBot = false; // последнее подтверждение не прошло из-за прав бота
 const tgAccept = found_at => tgRun(async () => {
   try {
     const telegram = await request('telegram/confirm', {token, found_at, consent:true, consent_version:'TGVERSION'});
     tgBot = false; show({...last, telegram});
   } catch (error) {
     if (botTrouble.includes(error.message)) { tgBot = true; show(last); }
     throw error;
   }
 });
 const botLink = (parent, tg) => {
   const link = add(parent, 'a', 'Добавить в Telegram', 'button');
   link.href = tg.add_url; link.target = '_blank'; link.rel = 'noopener noreferrer';
 };
 const tgPoll = () => {
   clearTimeout(tgTimer);
   if (tgStatus !== 'waiting') return;
   tgTimer = setTimeout(async () => {
     if (!busy && !document.hidden) await reread();
     tgPoll();
   }, 4000);
 };
 const tgSkipButton = card => {
   add(card, 'button', 'Пропустить', 'secondary').onclick = () => { tgSetSkip(true); show(last); };
 };
 function telegramCard(cards, tg) {
   tgStatus = tg.status === 'waiting' && tgSkipped ? 'none' : tg.status; tgUntil = tg.expires_at;
   if (tgStatus !== 'waiting') tgCode = '';
   if (tgStatus === 'off') return {open:false, connected:false};
   const card = document.createElement('section'); card.className = 'card';
   cards.append(card);
   add(card, 'h2', 'Telegram-канал');
   if (tgStatus === 'connected') {
     add(card, 'p', 'Подключено', 'status');
     add(card, 'p', 'Канал ' + tgName(tg) + ' подключен. ' + (tg.autopost === false
       ? 'Автоматические анонсы сейчас выключены, сами они выходить не будут.'
       : 'Анонсы новых статей будут выходить сами.'));
     add(card, 'p', 'Пост с кодом можно удалить. Для Telegram больше ничего нажимать не нужно.', 'important');
     return {open:false, connected:true};
   }
   if (tgStatus === 'found') {
     if (tgSkipped) add(card, 'p', labels.skipped, 'status');
     add(card, 'p', 'Нашли канал ' + tgName(tg) + '. Это ваш?' + (tgSkipped
       ? ' Подключить его можно и сейчас. Без вашего разрешения анонсов не будет.' : ''), 'status');
     add(card, 'p', 'TGCONSENT', 'muted');
     add(card, 'button', 'Да, разрешить и подключить').onclick = () => tgAccept(tg.found_at);
     if (tgBot) botLink(card, tg); // боту не хватает прав: исправить можно, не ища ссылку
     add(card, 'button', 'Нет, другой канал', 'secondary').onclick = tgAsk;
     if (tgSkipped) return {open:false, connected:false}; // найденный канал еще не согласие: пропуск остается в силе
     tgSkipButton(card);
     return {open:true, connected:false};
   }
   if (tgStatus === 'waiting') {
     const steps = add(card, 'ol', '');
     const first = add(steps, 'li',
       'Добавьте бота @' + tg.bot + ' в администраторы канала с правом «Публикация сообщений».');
     botLink(first, tg);
     const second = add(steps, 'li', 'Опубликуйте код отдельным сообщением в своем канале. Подписчики увидят ' +
       'этот одноразовый код.');
     if (tgCode) {
       add(second, 'code', tgCode);
       add(second, 'button', 'Скопировать код', 'secondary').onclick = () => run(async () => {
         try { await navigator.clipboard.writeText(tgCode); notice('Код скопирован. Опубликуйте его в канале.'); }
         catch (_) { notice('Выделите код и скопируйте вручную.'); }
       });
     } else add(second, 'button', 'Показать новый код', 'secondary').onclick = tgAsk;
     add(card, 'p', 'Порядок: опубликуйте отдельным постом → вернитесь на эту страницу → подтвердите найденный ' +
       'канал → дождитесь статуса «Подключено» → удалите пост.', 'important');
     add(card, 'p', 'Канал появится сам. Код действует 30 минут.', 'muted');
   } else {
     if (tgSkipped) add(card, 'p', labels.skipped, 'status');
     add(card, 'p', 'Если у вас есть канал, наш бот будет публиковать в нем анонсы новых статей сайта. ' +
       'Подключает администратор канала.');
     add(card, 'button', 'Подключить Telegram').onclick = tgAsk;
     if (tgSkipped) return {open:false, connected:false};
   }
   tgSkipButton(card);
   return {open:true, connected:false};
 }
GITHUBSCRIPTSOCIALSCRIPT // состояние без действия человека: опрос, возврат на вкладку
 let turn = 0, answered = 0; // чтения идут разом: начатое раньше уже полученного устарело, даже если экран тот же
 async function reread() {
   if (!last) return load(); // на экране ничего нет: обычная загрузка со своими сообщениями
   const before = last, mine = ++turn;
   let gone = false; // остальные сбои не показываем: на экране прежнее состояние, повторим
   const data = await request('status', {token}).catch(error => { gone = error.message === 'gone'; });
   if (busy || last !== before || mine < answered) return; // пока шел ответ, человек нажал кнопку
   if (data) answered = mine;
   if (gone) return refuse('gone');
   if (!data || JSON.stringify(data) === JSON.stringify(before)) return;
   const said = by('notice').textContent, own = said && said === siteNote;
   // остальные слова на экране относятся к тому, что было: переживают только перемены в коде и записи домена
   const parts = d => JSON.stringify([d.held, d.yandex, d.google, d.telegram, d.github, d.social,
     d.site && d.site.wordpress]);
   const same = parts(data) === parts(before);
   const field = document.activeElement || {}, label = field.tagName === 'INPUT' && field.ariaLabel;
   const caret = label && field.selectionStart, ready = finished;
   show(data);
   if (label) { // человек печатал, а карточки нарисованы заново: возвращаем его в то же поле
     const same = [...document.querySelectorAll('input')].find(item => item.ariaLabel === label);
     if (same) { same.focus(); same.setSelectionRange(caret, caret); }
   }
   // шаг добавили уже после «Готово»: говорим об этом, иначе изменение на странице не заметят
   if (ready && siteSteps) return notice(texts.more);
   const text = said === texts.more && !siteSteps ? '' : said; // новый шаг уже сделан: о нем больше не говорим
   if (own) siteNote = siteWait();
   if (by('notice').hidden || !by('notice').textContent) notice(own ? siteNote : same ? text : '');
 }
 // Сайт: WordPress подключает плагин с кнопкой «Разрешить», остальным готовый код и запись домена (access_site)
 let siteTimer = 0;
 const copyButton = (parent, label, text) => {
   const button = add(parent, 'button', label, 'secondary');
   const whole = add(parent, 'div', ''); // браузер не дал скопировать: тот же текст целиком одним полем
   button.onclick = () => run(async () => {
     try { await navigator.clipboard.writeText(text); notice('Скопировано.'); }
     catch (_) {
       if (!whole.children.length) {
         const field = add(whole, 'textarea', '');
         field.value = text; field.readOnly = true; field.rows = Math.min(12, text.split('\\n').length + 2);
         field.ariaLabel = label;
       }
       whole.children[0].focus(); whole.children[0].select();
       notice('Браузер не дал скопировать. Весь текст выделен под кнопкой, скопируйте его вручную.');
     }
   });
 };
 const pluginNeeds = ['install_plugin', 'allow_plugin'];
 const pluginTrouble = { // доступ есть, а кода на сайте нет: что мешает и за кем следующий шаг; what: какой это код
   plugin_blocked: what => what + ' пока не поставлен: сайт не принимает его от нас, обычно мешает защита сайта ' +
     'или хостинга. Дальше этим займется тот, кто прислал ссылку, причину он видит у себя.',
   plugin_other_values: what => what + ' мы не поставили: в плагине уже вписаны другие значения, а чужое мы не ' +
     'меняем. Что оставить, решит тот, кто прислал ссылку. Если знаете, кто их вписал, напишите ему.',
   code_not_visible: what => what + ' поставлен, но на сайте его не видно: чаще всего мешает кэш. Тому, кто входит ' +
     'в админку сайта, нужно очистить кэш. Если это не вы, перешлите ему ссылку кнопкой внизу.',
   reconnect_wordpress: () => 'Доступ к сайту нужно проверить еще раз. Этим займется тот, кто прислал ссылку.'
 };
 // счетчик уже работает, не хватает только кода подтверждения Яндекса: про счетчик плохого не говорим
 const lacks = tag => tag ? 'сайт в Яндексе пока не подтвержден' : 'счетчик на сайте пока не работает';
 // шаг за сотрудником: что случилось и что клиенту не делать; второе это короткая причина для итога внизу
 const askHttps = 'Попросите того, кто ведет сайт, включить на хостинге бесплатный сертификат. ' +
   'Потом мы продолжим сами.';
 const staffTag = {
   no_https: 'на сайте не работает защищенное соединение (https). ' + askHttps,
   limit: 'в аккаунте Яндекса достигнут предел числа сайтов. Сами ничего не удаляйте.',
   other_code: 'там стоит другой код подтверждения. Не меняйте и не удаляйте его.',
   grant: 'не хватает разрешения.'
 };
 const staffCode = {
   choose: ['Счетчик для сайта нашелся, осталось выбрать подходящий или проверить его. Ставить сейчас ничего не нужно.',
     'счетчик для сайта еще не выбран'],
   taken: ['Похоже, счетчик для сайта уже есть, но сразу взять его нельзя. Ставить сейчас ничего не нужно.',
     'счетчик для сайта еще не выбран'],
   no_access: ['У нас пока нет доступа к счетчику сайта. Ставить сейчас ничего не нужно.',
     'доступа к счетчику пока нет'],
   grant: ['Счетчик пока не создан: не хватает разрешения в Яндексе.', 'счетчик пока не создан'],
   no_https: ['На сайте не работает защищенное соединение (https), без него мы не можем продолжить. ' + askHttps,
     'на сайте не работает защищенное соединение (https)']
 };
 const staffText = code => {
   // вход предложен в карточке Яндекса: говорим о нем; не предложен: он не поможет
   const login = code.why !== 'grant' ? '' : last.yandex_extend === true
     ? ' Дать его можно выше, в карточке Яндекса.' : code.tag ? ' Входить в Яндекс заново сейчас не нужно.' : '';
   if (code.tag) return [staffTag[code.why] ? 'Счетчик работает, но сайт в Яндексе пока не подтвержден: ' +
     staffTag[code.why] + login : 'Счетчик работает, осталось подтвердить сайт в Яндексе.', lacks(true)];
   const [text, short] = staffCode[code.why] || ['Счетчик пока не поставлен или его не видно на сайте.', lacks(false)];
   return [text + login, short];
 };
 // отказ по сайту словами о сайте: у канала те же коды значат другое
 const siteAsk = async (path, body = {token}) => {
   try { return await request(path, body, siteTexts); }
   catch (error) {
     if (!siteTexts[error.message] || error.message === 'service_hold') throw error;
     if (error.message === 'no_plugin') unfolded.add(noPlugin);
     if (inFolder.includes(error.message)) { unfolded.add(folderTitle); show(last); }
     if (error.message === 'already_connected') show(await request('status', {token}));
     notice(siteTexts[error.message]);
     return null;
   }
 };
 // чего ждем после проверки: называем только то, что еще не подтвердилось
 let siteNote = '';
 const siteWait = () => {
   const s = last.site || {};
   if (s.wordpress && pluginNeeds.includes(s.wordpress.status))
     return 'Проверяем плагин, обычно это минута. Страница обновится сама.';
   const cached = s.wordpress && s.wordpress.status === 'code_not_visible';
   const coded = cached || s.google || s.code && ['ready', 'check'].includes(s.code.status);
   const waits = [...(coded ? ['Код виден обычно через минуту.'] : []),
     ...(s.dns && s.dns.status === 'pending' ? ['Запись домена видна через несколько минут, иногда до суток.'] : [])];
   if (waits.length) return 'Проверяем. ' + waits.join(' ') + ' Страницу можно закрыть: мы проверим сами.';
  return s.dns && s.dns.status === 'wait' ? 'Адрес пока не открылся. Страницу можно закрыть: мы проверим сами.' : '';
 };
 const siteCheck = () => run(async () => {
   const dns = site => site && site.dns && site.dns.status, before = dns(last.site);
   const result = await siteAsk('site/check');
   if (!result) return;
   show({...last, site:result.site});
   const found = dns(result.site) === 'done' && before !== 'done'; // запись на месте: «только что проверяли» не о ней
   notice(siteNote = found ? ('Адрес для статей подключен. ' + siteWait()).trim() : result.soon
     ? 'Мы только что проверяли. Нажмите еще раз через полминуты.' : siteWait());
 });
 const noPlugin = 'Плагина на сайте нет';
 // WordPress стоит в папке сайта (/blog): снаружи это не видно, папку называет человек. Помним, что он ввел, пока
 // открыта вкладка: за это время он уходит на свой сайт или в Яндекс и возвращается
 const folderTitle = 'WordPress открывается не на главной, а в папке сайта';
 const inFolder = ['no_plugin', 'no_authorize', 'redirect', 'bad_path'];
 let typed = null; // null: поля не касались, папку знает сервер
 try { // записано вместе с секретом: папка другой ссылки сюда не попадет, а перезагрузка страницы ее не теряет
   const kept = sessionStorage.getItem(folderKey) || '';
   if (token && kept.startsWith(token + ' ')) typed = kept.slice(token.length + 1);
 } catch (_) { /* без хранилища введут еще раз */ }
 // годится папка, адрес целиком и адрес админки; чужой домен уходит как есть, его отклонит сервер (bad_path)
 const folderOf = text => {
   const value = text.trim().replace(/^https?:\\/\\//i, '').replace(/[?#].*$/, '');
   const host = value.split('/')[0].toLowerCase().replace(/^www\\./, '');
   const ours = [last.name, last.domain].some(name => name && name.replace(/^www\\./, '') === host);
   if (host.includes('.') && !ours) return value;
   return ('/' + (ours ? value.slice(value.split('/')[0].length) : value)).replace(/\\/+/g, '/')
     .replace(/\\/wp-(admin|login\\.php)(\\/.*)?$/i, '').replace(/\\/$/, '') || '/';
 };
 const known = wp => new URL(wp.upload_url).pathname.replace(/\\/wp-admin\\/.*$/, '');
 const uploadUrl = wp => {
   const path = typed === null ? '' : folderOf(typed);
   return /^\\/[\\w.~/-]*$/.test(path) ? new URL(path.replace(/\\/$/, '') + '/wp-admin/plugin-install.php?tab=upload',
     wp.upload_url).href : wp.upload_url;
 };
 const folderField = (item, wp) => {
   const box = fold(item, folderTitle);
   add(box, 'p', 'Напишите адрес, по которому открывается WordPress, например ' + siteName() + '/blog. ' +
     'Кнопки на этой странице поведут туда.');
   const field = add(box, 'input', '');
   field.type = 'text'; field.maxLength = 200; field.ariaLabel = 'Адрес WordPress';
   field.value = typed ?? known(wp);
   field.oninput = () => {
     typed = field.value;
     try { sessionStorage.setItem(folderKey, token + ' ' + typed); } catch (_) { /* помнит только эта страница */ }
     if (admin) admin.href = uploadUrl(wp);
   };
 };
 let admin = null; // ссылка на загрузку плагинов: папку вписали, она меняется на месте
 const siteOpen = () => run(async () => {
   const result = await siteAsk('site/wordpress', typed === null ? {token} : {token, path: folderOf(typed)});
   if (!result) return;
   const url = new URL(result.url);
   if (url.protocol !== 'https:' || url.username || url.password || url.port ||
     url.hostname !== result.host) throw new Error('url');
   try { sessionStorage.setItem(key, token); } catch (_) { throw new Error('storage'); }
   history.replaceState(null, '', location.pathname);
   location.assign(url.href);
 });
 const techWork = 'Это делает тот, кто ведет сайт. Если это не вы, перешлите ему задание или напишите тому, ' +
   'кто прислал ссылку: он видит то же у себя и поможет.';
 // счетчик на сайте уже есть или может быть: второй код не даем, просим проверить тот, что стоит
 // специалисту оба написания: в панели домена и в коде сайта бывает любое
 const bothNames = (name, host) => name && name !== host ? name + ' (' + host + ')' : host;
 const siteName = () => bothNames(last.name, last.domain);
 // задания для того, кто ведет сайт; нужны и код, и запись домена: человек пересылает одно, а не два
 const codeTask = code => 'Поставить код на сайт ' + siteName() + '.\\n\\n' +
   code.text + '\\n\\n' + code.steps.map((text, i) => (i + 1) + '. ' + text).join('\\n') +
   (code.replace ? '\\n\\n' + (code.empty ? 'Пустую строку' : 'Прежний код') + ' yandex-verification заменить.' : '') +
   '\\n\\nДругие счетчики и настройки сайта не менять.';
 const dnsTask = dns => {
   const fix = (dns.fix || []).join(' ');
   return (fix ? 'Исправить адрес ' + bothNames(dns.name, dns.host) + '. ' + fix + ' Другие записи домена не менять.'
     : 'Добавить ' + (dns.records.length > 1 ? 'записи' : 'запись') + ' домена для ' + bothNames(dns.name, dns.host) +
     ', другие записи не менять.') + '\\n\\n' + dns.records.map(r => 'Тип: ' + r.type + '\\nИмя: ' + r.short +
     ' (полное ' + r.name + ')\\nЗначение: ' + r.value).join('\\n\\n');
 };
 const checkText = code => (code.check === 'off'
   ? 'На сайте есть код счетчика № ' + code.counter_id + ', но сам он не включается: так бывает, когда счетчик ждет ' +
     'согласия посетителя или отключен. Проверьте, что он включается.'
   : 'На сайте уже может стоять счетчик, но снаружи его не видно. Проверьте, стоит ли на сайте счетчик № ' +
     code.counter_id + '.') + ' Второй раз код не вставляйте, если он уже есть.';
 const counterCheck = (item, code) => {
   add(item, 'p', checkText(code));
   add(item, 'p', techWork);
   copyButton(item, 'Скопировать задание', 'Проверить счетчик Яндекс Метрики на сайте ' + siteName() + '.\\n\\n' +
     checkText(code) + ' Другие счетчики и настройки сайта не менять.');
   add(item, 'button', 'Проверено, посмотреть еще раз').onclick = siteCheck;
 };
 function siteCards(cards, site) {
   const card = title => {
     const item = document.createElement('section'); item.className = 'card';
     cards.append(item); add(item, 'h2', title); return item;
   };
   let open = 0, connected = 0, stuck = ''; // stuck: что не вышло, дальше сотрудник
   let checking = Boolean(site.checking); // сайт еще смотрим: нужен ли код, пока неизвестно
   const later = []; // работа того, кто ведет сайт: доступов от человека она не требует
   const {wordpress: wp, code, dns, google} = site;
   const whole = Boolean(code && code.status === 'ready' && dns && dns.status === 'pending' && dns.records.length);
   by('wpoff').hidden = !wp;
   if (wp) {
     const item = card('Сайт на WordPress');
     const upload = steps => {
       const first = add(steps, 'li', 'Скачайте плагин, распаковывать не нужно.');
       const file = add(first, 'a', 'Скачать плагин', 'button'); file.href = '/api/public/echo-ai-connect.zip';
       const second = add(steps, 'li',
         'Откройте загрузку плагинов, выберите файл, нажмите «Установить» и «Активировать».');
       admin = add(second, 'a', 'Открыть загрузку плагинов', 'button');
       admin.href = wp.status === 'pending' ? uploadUrl(wp) : wp.upload_url;
       admin.target = '_blank'; admin.rel = 'noopener noreferrer';
     };
     if (wp.status === 'connected') { add(item, 'p', labels.connected, 'status'); connected += 1; }
     else if (Object.hasOwn(pluginTrouble, wp.status)) {
       connected += 1;
       const recheck = wp.status === 'reconnect_wordpress';
       add(item, 'p', recheck ? 'Доступ проверяем' : 'Доступ для статей есть, ' + lacks(wp.tag), 'status');
       add(item, 'p', pluginTrouble[wp.status](wp.tag ? 'Код подтверждения Яндекса' : 'Счетчик посещений'));
       if (wp.status === 'code_not_visible') {
         later.push('очистить кэш сайта');
         add(item, 'button', 'Кэш очищен, проверить').onclick = siteCheck;
       } else stuck = recheck ? 'доступ к сайту нужно проверить еще раз' : lacks(wp.tag);
     }
     else if (pluginNeeds.includes(wp.status)) {
       open += 1; connected += 1;
       add(item, 'p', wp.status === 'install_plugin' ? 'Доступ для статей есть, не хватает плагина'
         : 'Плагин стоит, осталось разрешить ему счетчик', 'status');
       add(item, 'p', 'Плагин ставит на сайт счетчик посещений. Нужен тот, кто входит в админку ' +
         'сайта. Если это не вы, перешлите ему ссылку кнопкой внизу. Подключать сайт заново не нужно.');
       const steps = add(item, 'ol', '');
       if (wp.status === 'install_plugin') upload(steps);
       const allow = add(steps, 'li', 'Откройте настройки плагина, в поле «Кому разрешить заполнять эти поля» ' +
         'выберите пользователя, которого завели для Echo AI, и сохраните.');
       const page = add(allow, 'a', 'Открыть настройки плагина', 'button');
       page.href = wp.settings_url; page.target = '_blank'; page.rel = 'noopener noreferrer';
       add(add(steps, 'li', 'Вернитесь сюда: дальше мы проверим сами.'), 'button', 'Сделано, проверить')
         .onclick = siteCheck;
     } else if (wp.again) { // доступ был и пропал: плагин обычно на месте, начинаем с кнопки
       open += 1;
       add(item, 'p', labels.lost, 'status');
       add(item, 'p', 'Нужен тот, кто входит в админку сайта. Если это не вы, перешлите ему ссылку кнопкой внизу. ' +
         'Нажмите кнопку и на своем сайте выберите «Разрешить». Плагин заново ставить не нужно, если вы его ' +
         'не удаляли.');
       add(item, 'button', 'Подключить сайт повторно').onclick = siteOpen;
       const steps = add(fold(item, noPlugin), 'ol', '');
       upload(steps);
       add(steps, 'li', 'Вернитесь сюда и нажмите «Подключить сайт повторно».');
       folderField(item, wp);
     } else {
       open += 1;
       add(item, 'p', 'Нужен тот, кто входит в админку сайта. Если это не вы, перешлите ему ссылку кнопкой ' +
        'внизу. Плагин создаст для нас отдельного пользователя с ролью ' +
         '«Автор»: он публикует свои статьи и ставит счетчик. Старые записи сайта он сможет исправлять, только если ' +
         'вы поставите для этого отметку в окне «Разрешить». С отметкой слабые заголовки записей улучшаем сами: ' +
         'выбираем и сравниваем их по данным вашего Google. Если числа доказали, что стало хуже, и запись после нас ' +
         'не меняли, возвращаем прежний. Не хотите: ' +
         'не ставьте отметку или скажите нам, выключим.');
       const steps = add(item, 'ol', '');
       upload(steps);
       const third = add(steps, 'li', 'Вернитесь сюда, нажмите кнопку и на своем сайте выберите «Разрешить».');
       add(third, 'button', 'Подключить сайт').onclick = siteOpen;
       folderField(item, wp);
     }
   }
   if (code) {
     const item = card(code.status === 'ready' && !code.counter ? 'Подтверждение сайта в Яндексе' +
       (code.google ? ' и Google' : '') : 'Счетчик на сайте');
     if (code.status === 'done') { add(item, 'p', 'Работает', 'status'); connected += 1; }
     else if (code.status === 'wait') { checking = true;
       add(item, 'p', 'Счетчик посещений проверяем сами: от вас сейчас ничего не нужно.'); }
     else if (code.status === 'staff') {
       const [text, short] = staffText(code); stuck = short;
       add(item, 'p', text + (code.why === 'no_https' ? ''
         : ' Дальше этим займется тот, кто прислал ссылку, причину он видит у себя.'));
     }
     else if (code.status === 'check') { later.push('проверить счетчик на сайте'); counterCheck(item, code); }
     else {
       if (code.status === 'preparing') checking = true; else later.push('поставить код на сайт');
       add(item, 'p', code.status === 'ready' && !code.counter
         ? code.google ? 'Яндекс и Google просят подтвердить, что сайт ваш: для этого на сайт ставят две невидимые ' +
           'строки.' : 'Яндекс просит подтвердить, что сайт ваш: для этого на сайт ставят одну невидимую строку.'
         : 'Чтобы посещения считались, на сайт ставят небольшой код. Посетители его не видят.');
       if (code.status === 'preparing')
         add(item, 'p', 'Смотрим, стоит ли он уже. Если нет, код появится здесь через минуту или две.');
       else {
         add(item, 'p', techWork);
         if (whole) copyButton(item, 'Скопировать все задание: код и ' +
           (dns.records.length > 1 ? 'записи' : 'запись') + ' домена',
           'Два дела для сайта.\\n\\nПервое. ' + codeTask(code) + '\\n\\nВторое. ' + dnsTask(dns));
         else copyButton(item, 'Скопировать задание с кодом', codeTask(code));
         const own = fold(item, 'Поставить код самому');
         if (code.replace) add(own, 'p', code.empty ? 'На сайте есть пустая строка yandex-verification. Замените ее.' :
           'На сайте стоит прежний код (yandex-verification). Замените его.');
         add(own, 'code', code.text);
         copyButton(own, 'Скопировать код', code.text);
         const steps = add(own, 'ol', '');
         code.steps.forEach(text => add(steps, 'li', text));
         add(own, 'button', 'Код вставлен, проверить').onclick = siteCheck;
         if (code.check) add(item, 'p', checkText(code));
       }
     }
   }
   if (google) {
     later.push('поставить код Google на сайт');
     const item = card('Подтверждение сайта в Google');
     add(item, 'p', 'Google просит подтвердить, что сайт ваш: для этого на сайт ставят одну невидимую строку. ' +
       'Дальше мы сами добавим сайт в Search Console.');
     add(item, 'p', techWork);
     copyButton(item, 'Скопировать задание с кодом', 'Поставить код на сайт ' + siteName() + '.\\n\\n' +
       google.text + '\\n\\n' + google.steps.map((text, i) => (i + 1) + '. ' + text).join('\\n') +
       '\\n\\nДругие коды и настройки сайта не менять.');
     const own = fold(item, 'Поставить код Google самому');
     add(own, 'code', google.text);
     copyButton(own, 'Скопировать код', google.text);
     const steps = add(own, 'ol', '');
     google.steps.forEach(text => add(steps, 'li', text));
     add(own, 'button', 'Код вставлен, проверить').onclick = siteCheck;
   }
   if (dns) {
     const item = card(dns.past ? 'Прежний блог' : 'Адрес для статей');
     const dnsName = dns.name || dns.host, readable = last.name || last.domain;
     if (dns.status === 'done') { add(item, 'p', 'Подключено: ' + dnsName, 'status'); connected += 1; }
     else if (dns.status === 'wait') {
       add(item, 'p', 'Домен ' + dnsName + ' подтвержден, проверяем, открывается ли он. Делать ничего не нужно.');
       add(item, 'button', 'Проверить еще раз').onclick = siteCheck;
     }
     else {
       const fix = (dns.fix || []).join(' ');
       const many = dns.records.length > 1;
       later.push((fix ? 'исправить ' : 'добавить ') + (many ? 'записи домена' : 'запись домена'));
       add(item, 'p', fix ? (dns.past
        ? 'Место для новых статей теперь сам сайт, но прежний блог ' + dnsName + ' не открывается. '
        : 'Домен ' + dnsName + ' подтвержден, но статьи на нем не откроются. ') + fix +
         ' Это делают там, где управляют доменом ' + readable + '.'
         : 'Статьи будут выходить по адресу ' + dnsName + ', это отдельный адрес внутри вашего домена. ' +
         'Чтобы он открылся, там, где управляют доменом ' + readable + ', ' +
         (many ? 'нужны новые записи. Сайт и почту они не меняют.'
           : 'нужна новая запись. Сайт и почту она не меняет.'));
       add(item, 'p', techWork);
       if (dns.overdue) add(item, 'p', 'Прошло больше двух дней, а домен все еще не подтвержден. Проверьте: ' +
         (many ? 'записи добавлены' : 'запись добавлена') + ' там, где настроены записи домена ' + readable +
         ' (это не всегда компания, где домен куплен), имя и значение без опечаток.');
       const task = many ? 'Скопировать задание с записями' : 'Скопировать задание с записью';
       if (whole) add(item, 'p', (many ? 'Эти записи уже есть' : 'Эта запись уже есть') + ' в общем задании выше. ' +
         'Копируйте отдельно, только если доменом занимается другой человек.');
       copyButton(item, task, dnsTask(dns));
       const own = fold(item, fix ? 'Исправить самому' : 'Добавить ' + (many ? 'записи' : 'запись') + ' самому');
       dns.records.forEach(record => {
         const list = add(own, 'ol', '');
         add(list, 'li', 'Тип записи: ' + record.type);
         const name = add(list, 'li', 'Имя (если панель просит полное, ' + record.name + '):');
         add(name, 'code', record.short);
         const value = add(list, 'li', 'Значение:'); add(value, 'code', record.value);
         copyButton(value, 'Скопировать значение', record.value);
       });
       add(own, 'button', fix ? 'Исправлено, проверить'
         : many ? 'Записи добавлены, проверить' : 'Запись добавлена, проверить').onclick = siteCheck;
     }
   }
   return {open, connected, later, checking, stuck};
 }
 // код появляется после первого прохода настройки, его установку и запись домена сервер замечает сам: перечитываем,
 // пока ждем.
 // То же с подтверждением аккаунта сотрудником и с плагином WordPress.
 // После «Готово» шаг может добавить сотрудник (адрес для статей): страницу, которую не закрыли, перечитываем реже
 // и не дольше 10 минут
 let finished = false, siteSteps = 0, idle = 0;
 const sitePoll = () => {
   clearTimeout(siteTimer);
   const wait = site => Boolean(site && (site.review || site.checking || site.google ||
     (site.code && ['preparing', 'ready', 'check', 'wait', 'staff'].includes(site.code.status)) ||
     (site.dns && ['pending', 'wait'].includes(site.dns.status)) ||
     (site.wordpress && (pluginNeeds.includes(site.wordpress.status) ||
       Object.hasOwn(pluginTrouble, site.wordpress.status)))));
   if (dead) return; // ссылку погасили: ответ известен, а сбой сети затер бы сообщение о ней
   const waits = wait(last && last.site);
   if (waits) idle = 0;
   else if (!finished || idle >= 20) return;
   siteTimer = setTimeout(async () => {
     if (!waits) idle += 1;
     if (!busy && !document.hidden) await reread();
     sitePoll();
   }, waits ? 8000 : 30000);
 };
 // работа по проекту остановлена: доступ не сохранился бы, а анонсы не выходят. Показываем, что уже подключено, и ждем
 function showHeld(cards, data) {
   tgStatus = ''; tgCode = ''; clearTimeout(tgTimer); clearTimeout(siteTimer); finished = false;
   const names = [...Object.entries(services).map(([id, service]) => [service.name, data[id]]),
     ['Telegram-канал', data.telegram], ['Сообщество ВКонтакте', data.social && data.social.vk]];
   for (const [name, item] of names) {
     if (!item || item.status !== 'connected') continue;
     const card = document.createElement('section'); card.className = 'card';
     cards.append(card); add(card, 'h2', name); add(card, 'p', labels.connected, 'status');
   }
   by('done').textContent = 'Работа с этим сайтом сейчас приостановлена. Подключать ничего не нужно: новый доступ не ' +
     'сохранится, анонсы не выходят. Когда работу продолжат, откройте эту ссылку еще раз. Если она уже не ' +
     'действует или есть вопросы, напишите тому, кто ее прислал.';
   by('done').hidden = false; by('content').hidden = false; notice('');
 }
 // Название проекта человек пишет сам, поэтому наши слова идут первыми и отдельными строками
 function showAsker(asker) {
   const box = by('asker'); box.replaceChildren(); box.hidden = staff || !asker;
   if (box.hidden) return;
   add(box, 'p', asker.hint ? 'Доступ просит клиент Echo AI, а не наша команда.'
     : 'Мы не можем подтвердить, кто просит доступ.', 'status');
   if (asker.hint) add(box, 'p', 'Его аккаунт: ' + asker.hint);
   if (asker.project) add(box, 'p', 'Название проекта, его пишет сам клиент: ' + asker.project);
   add(box, 'p', 'Продолжайте, только если знаете этого человека и он отвечает за этот сайт: доступ получит ' +
     'его проект. Сомневаетесь: ничего не подключайте и закройте страницу.');
 }
 function show(data) {
   const tg = data.telegram || {};
   // код погашен или перевыпущен в другом месте: откуда бы ни пришло состояние, прежний код с экрана убираем
   const codeGone = tgStatus === 'waiting' && (tg.status === 'none' ||
     (tg.status === 'waiting' && tg.expires_at !== tgUntil));
   const codeNote = codeGone && (tgCode || tg.status === 'none');
   if (codeGone) tgCode = '';
   last = data; by('retry').hidden = true;
   by('domain').textContent = data.name || data.domain;
   staff = Boolean(data.asker && data.asker.staff === true); showAsker(data.asker);
   counter = data.counter_offered === true; addSite = data.google_add === true;
   ga4 = data.google_ga4 === true;
   const cards = by('cards'); cards.replaceChildren(); by('inapp').hidden = true;
   by('intro').hidden = data.held === true;
   if (data.held === true) return showHeld(cards, data);
   let open = 0, connected = 0, later = [], checking = false, off = false, stuck = '';
   siteSteps = 0;
   for (const [id, service] of Object.entries(services)) {
     if (id === 'google' && !data.google_available) continue;
     const before = open;
     const {status, reason, tried, gap, gap_skipped: gapSkipped, ask} = data[id];
     const card = document.createElement('section'); card.className = 'card';
     add(card, 'h2', service.name);
     if (labels[status]) add(card, 'p', labels[status], 'status');
     const other = id === 'google' && status === 'missing' && !reason; // Google необязателен: клиента не держим
     if (status === 'connected') {
       connected += 1;
       if (tried) add(card, 'p', 'Прежний доступ работает, последняя попытка его не изменила. ' +
         (reasons[tried] || ''));
       if (id === 'yandex' && data.yandex_extend === true) {
         if (ask) open += 1;
         const more = ask ? card : fold(card, 'Разрешить добавить недостающее');
         add(more, 'p', 'Данные мы уже читаем. По вашему желанию можем добавить ' + (counter
           ? 'недостающее для этого сайта: счетчик Метрики или сайт в Вебмастер. '
           : 'этот сайт в ваш Вебмастер. ') + 'Карту сайта (список его страниц) отправим туда же, ' +
           'и оттуда попросим Яндекс зайти на новые и исправленные страницы. ' +
           (counter ? 'В счетчике этого сайта включим учет чтения статей, а если целей для заявок нет, ' +
            'создадим их. ' : '') +
           'Войдите в тот же аккаунт Яндекса. Если там у прав ' +
           'есть отметки, оставьте все. Другие сайты и счетчики мы не меняем.');
         add(more, 'p', unverified, 'muted');
         add(more, 'button', 'Разрешить и войти', ask ? '' : 'secondary').onclick = () => connect(id, true);
         if (ask) add(more, 'button', 'Оставить только чтение', 'secondary').onclick =
           () => stepRun(async () => show(await request('skip', {token, provider:id})));
       }
       if (gap) {
         const names = gap.map(name => rightNames[name]).join(' и ');
         if (gapSkipped) {
           add(card, 'p', 'Без ' + names + ': этот доступ вы пропустили.');
           add(card, 'p', googleSeen());
           if (addSite) add(card, 'p', addText);
           add(card, 'button', 'Дать доступ', 'secondary').onclick = () => connect(id, addSite);
           googleReadOnly(card);
         } else {
           open += 1;
           if (reasons[reason]) add(card, 'p', reason === 'other_account'
             ? 'В этом аккаунте не видно прав на сайт. Войдите в тот же аккаунт ' +
              'Google, что и в первый раз.' : reasons[reason]);
           add(card, 'p', 'Не дан доступ: ' + names + '. На странице Google поставьте все галочки. То, что уже ' +
             'подключено, продолжит работать. Если вы этим не пользуетесь, пропустите.');
           add(card, 'p', googleSeen());
           if (addSite) add(card, 'p', addText);
           add(card, 'button', 'Дать недостающий доступ').onclick = () => connect(id, addSite);
           googleReadOnly(card);
           add(card, 'button', 'Пропустить', 'secondary').onclick =
             () => stepRun(async () => show(await request('skip', {token, provider:id})));
         }
       }
     } else if (status === 'off') {
       off = true;
       add(card, 'p', 'Этот сервис отключили в нашем кабинете. Если он снова нужен, попросите новую ссылку у того, ' +
         'кто прислал эту.');
     } else {
       if (status !== 'skipped' && !other) open += 1;
       if (status === 'lost') add(card, 'p', 'Раньше доступ был, но ' + service.name + ' его больше не принимает. ' +
         'Подключите сервис еще раз, лучше тем же аккаунтом.');
       if (status === 'waiting') add(card, 'p', reason === 'expired' ? reasons.expired
         : 'Вход начат, но не завершен. Если окно входа закрылось, нажмите кнопку еще раз.');
       if (status === 'failed' && reasons[reason]) add(card, 'p', reasons[reason]);
       if (status === 'missing' && reasons[reason]) add(card, 'p', reasons[reason]);
       else if (status === 'missing' && id === 'google' && addSite) add(card, 'p',
         'Если сайт есть в другом вашем аккаунте Google, войдите в него. Если нет, войдите в этот же.');
       else if (status === 'missing') add(card, 'p', id === 'yandex'
         ? 'Войдите в другой аккаунт или разрешите нам добавить ' + (counter ? 'недостающее.' : 'сайт в Вебмастер.')
         : 'Так часто бывает: сайт просто не добавляли в Google. Создавать ничего не нужно, дальше этим займется ' +
           'тот, кто прислал ссылку. Если сайт есть в другом вашем аккаунте Google, войдите в него.');
       add(card, 'p', id === 'google' && addSite ? googleAbout() : service.about);
       if (id === 'yandex') {
         add(card, 'p', counter
           ? 'Счетчик это небольшой код на сайте, он считает посещения. ' +
             'Если у этого сайта в вашем аккаунте еще нет своего счетчика Метрики или его нет в Вебмастере, вы ' +
             'можете разрешить нам создать счетчик и добавить сайт. В счетчике этого сайта мы включим учет чтения ' +
             'статей, а если целей для заявок нет, создадим их: отправка формы и переход в мессенджер. ' +
             'Другие сайты и счетчики мы не меняем.'
           : 'Если сайта еще нет в Вебмастере, вы можете разрешить нам добавить его в вашем ' +
             'аккаунте. Другие сайты и настройки мы не меняем.');
         const rights = fold(card, 'Какие права попросит Яндекс');
         const list = add(rights, 'ul', '');
         ['Логин, имя, фамилия и пол: у Яндекса это одно право. Так мы увидим, какой аккаунт подключен.',
           'Чтение чисел Метрики.',
           'Вебмастер: список сайтов, их показатели и внешние ссылки, добавление и подтверждение ' +
             'сайта, отправка его карты (списка страниц), просьбы Яндексу зайти на новые и исправленные страницы. ' +
             'Со второй кнопкой мы ничего не добавляем и не отправляем.',
           ...(counter ? ['Изменение Метрики, только с первой кнопкой: чтобы создать счетчик, включить в нем ' +
             'учет чтения статей и создать цели для заявок. Не хотите ' +
             'давать это право, нажмите вторую.'] : [])
         ].forEach(text => add(list, 'li', text));
         add(rights, 'p', 'Прав на почту, файлы и платежи мы не просим.');
         add(card, 'p', unverified, 'muted');
         add(card, 'button', counter ? 'Подключить и добавить недостающее' : 'Подключить и добавить сайт в Вебмастер')
           .onclick = () => connect(id, true);
         add(card, 'button', 'Только чтение, ничего не добавлять', 'secondary').onclick = () => connect(id, false);
       } else {
         if (ga4) add(card, 'p', 'Google может предупредить, что приложение не прошло его проверку: мы ее ' +
           'еще не прошли. Чтобы продолжить, нажмите «Дополнительные настройки» и ссылку перехода к Echo AI. ' +
           'Сомневаетесь: пропустите шаг.', 'muted');
         add(card, 'button', other && !addSite ? 'Войти в другой аккаунт' : 'Подключить ' + service.name,
           other ? 'secondary' : '')
           .onclick = () => connect(id, addSite);
         googleReadOnly(card);
       }
       if (!['skipped', 'lost'].includes(status) && !other) {
         add(card, 'button', 'Пропустить', 'secondary').onclick =
           () => stepRun(async () => show(await request('skip', {token, provider:id})));
       }
     }
     cards.append(card);
     if (id === 'google') by('inapp').hidden = !inApp || open === before; // Google еще ждет входа
   }
   if (data.telegram || data.social) {
     const social = socialCards(cards, data);
     open += social.open; connected += social.connected;
     tgPoll();
   }
   if (data.github) {
     const github = githubCard(cards, data.github);
     open += github.open; connected += github.connected; off = off || github.off;
   }
   if (data.site) {
     const site = siteCards(cards, data.site);
     open += site.open; connected += site.connected; ({later, checking, stuck} = site);
     siteSteps = site.open + later.length;
   }
   const approval = data.github && data.github.status === 'requested';
   const rest = (later.length ? 'Осталось ' + later.join(' и ') + ': это делает тот, кто ведет сайт. ' : '')
     + (approval ? 'Когда владелец организации одобрит приложение на GitHub, откройте эту ссылку и нажмите ' +
       '«Владелец одобрил, продолжить». ' : '');
   by('done').textContent = data.site && data.site.stopped ? 'Доступ получен, но настройка сайта ' +
     'остановилась. Напишите тому, кто прислал ссылку: он ее продолжит.' : data.site && data.site.review ?
     'Доступ получен. Теперь тот, кто прислал ссылку, ' +
     'подтвердит, что его дали вы: напишите ему. ' + rest + 'Страница обновится сама. Если понадобится код для ' +
     'сайта, он появится здесь и у него.' : checking ? 'Доступ получен, проверяем сайт. ' + rest +
     'Если понадобится код, он появится здесь и у того, кто прислал ссылку.' : stuck ?
     'Доступ получен, но ' + stuck + (data.site.code && data.site.code.why === 'no_https' ?
       (data.site.code.tag ? ': ' + staffTag.no_https : '. ' + askHttps)
       : '. Дальше этим займется тот, кто прислал ссылку.') + ' ' + rest +
     'Страницу можно закрыть.' : rest ? (approval ?
     'Пока от вас ничего не нужно. ' : 'От вас здесь больше ничего не нужно. ') + rest +
     'Страницу можно закрыть.' : data.site && data.site.dns &&
     data.site.dns.status === 'wait' ? 'Доступ получен, проверяем адрес для статей. Страницу можно закрыть.' :
     'Готово. Страницу можно закрыть, дальше все сделаем мы. Если понадобится еще шаг, вам напишет тот, кто ' +
     'прислал ссылку.';
   // без Яндекса ни счетчика, ни сайта в Вебмастере не будет: «все сделаем мы» неправда
   const noYandex = data.yandex.status === 'skipped';
   const calm = !(data.site && (data.site.stopped || data.site.review)) && !checking && !stuck;
   if (noYandex) by('done').textContent = (!connected ? '' : calm ? 'То, что вы подключили, получено. ' :
     by('done').textContent + ' ') + 'Без Яндекса мы не сможем ' +
     'поставить счетчик посещений и добавить сайт в Вебмастер. Аккаунта нет? Он бесплатный: нажмите кнопку ' +
     'подключения в карточке Яндекса и на странице входа создайте его. Можно и позже, по этой же ссылке. ' +
     'Не получается: напишите тому, кто прислал ссылку. ' + (calm || !connected ? rest : '');
   // сайт собирают из репозитория, а доступ к нему пропустили: статьям некуда выходить (№1206, замечание 28)
   const noGithub = Boolean(data.github && data.github.main && data.github.status === 'skipped');
   if (noGithub) by('done').textContent = (noYandex || !calm ? by('done').textContent.trim() + ' '
     : 'То, что вы подключили, получено. ' + rest) + 'Без доступа к GitHub новые статьи на сайте выходить не будут. ' +
     'Подключить его можно и позже: откройте эту же ссылку, карточка «Сайт на GitHub».';
   by('done').hidden = open > 0 || off || !(connected || noYandex); // отключенный сервис это не «готово»
   finished = !by('done').hidden && !siteSteps;
   sitePoll();
   by('content').hidden = false; notice(codeNote ? texts.code_expired : '');
 }
 const texts = {
   gone:'Ссылка больше не действует. Попросите новую у того, кто ее прислал.',
   rate_limited:'Слишком часто. Повторите через 10 секунд.',
   too_many_requests:'Слишком много запросов. Повторите через минуту.',
   busy:'Сейчас много проверок. Повторите через 10 секунд.',
   network:'Telegram не отвечает. Повторите позже.',
   bot_unavailable:'Бот Echo AI сейчас недоступен. Повторите позже.',
   step_done:'Этот шаг уже завершен. Ссылка действует, ниже то, что осталось.',
   disconnected:'Этот сервис отключили. Если он снова нужен, попросите новую ссылку.',
   service_hold:'Работа с сайтом сейчас приостановлена. Напишите тому, кто прислал ссылку.',
   already_connected:'Канал уже подключен. Чтобы сменить его, напишите тому, кто прислал ссылку.',
   code_expired:'Код устарел. Получите новый.',
   more:'Появился еще один шаг: он ниже, в карточке с кнопками.',
   channel_not_found:'Бот не видит канал. Добавьте его в администраторы.',
   not_channel:'Это группа, а нужен канал.',
   bot_not_admin:'Бот не администратор канала. Добавьте его.',
   unexpected:'Telegram ответил не так, как ожидалось. Повторите позже.',
   bot_removed:'Бота убрали из канала. Добавьте его в администраторы и повторите.',
   no_post_right:'Дайте боту право «Публикация сообщений» и повторите.',
   channel_taken:'Канал уже подключен к другому проекту. Напишите тому, кто прислал ссылку.',
   consent_outdated:'Страница обновилась. Откройте ссылку еще раз.',
   storage:'Браузер не дает сохранить данные страницы. Отключите режим инкогнито или откройте другой браузер.'
 };
 const siteStop = 'Сайт не дает подключиться этой кнопкой. Напишите тому, кто прислал ссылку.';
 const siteTexts = {
   ...Object.fromEntries(['url', 'resolve', 'tls', 'not_configured', 'oauth_failed', 'site_changed',
     'no_site', 'credentials', 'not_logged_in', 'forbidden', 'excessive_rights',
     'insufficient_rights'].map(c => [c, siteStop])),
   rejected: 'Вы не дали доступ к сайту. Если это случайность, нажмите «Подключить сайт» еще раз.',
   state_invalid: 'Время вышло или страница открыта в другом браузере. Нажмите «Подключить сайт» еще раз.',
   invalid_link: 'Ссылка больше не действует. Попросите новую.',
   already_connected: 'Сайт уже подключен.',
   superseded: 'Пока вы были на сайте, подключение изменили. Нажмите «Подключить сайт» еще раз.',
   no_plugin: 'Плагин на сайте не найден или стоит его старая версия. Установите и активируйте новый, затем нажмите ' +
     'кнопку еще раз. Если он уже стоит, очистите кэш сайта. Если WordPress ' +
     'открывается в папке сайта, впишите ее ниже.',
   bad_path: 'Проверьте адрес WordPress: нужна папка этого же сайта, например /blog. Годятся латинские буквы и ' +
     'цифры, не больше трех папок подряд.',
   redirect: 'Главная страница сайта ведет на другой адрес. Если WordPress открывается в папке сайта, впишите ее ' +
     'ниже. Не помогло: напишите тому, кто прислал ссылку.',
   no_authorize: 'На сайте закрыт доступ для приложений. Обычно его выключает плагин защиты: включите «пароли ' +
     'приложений». Если WordPress открывается в папке сайта, впишите ее ниже. Не помогло: напишите тому, кто ' +
     'прислал ссылку.',
   rate_limited: 'Слишком часто. Повторите через 10 секунд.',
   busy: 'Проверка этого сайта уже идет или их сейчас много. Повторите через полминуты.',
   network: 'Сайт не ответил. Повторите через минуту.',
   service_hold: 'Работа с сайтом сейчас приостановлена. Напишите тому, кто прислал ссылку.',
   host_mismatch: 'Ответил другой адрес сайта. Напишите тому, кто прислал ссылку.',
   failed: 'Сайт не подключился. Нажмите «Подключить сайт» еще раз, а если не помогло, напишите тому, кто ' +
     'прислал ссылку.'
 };
 let unsure = ''; // исход последнего шага неизвестен: слова об этом держатся, пока состояние не прочитано
 function refuse(code) {
   if (code === 'gone') {  // больше не опрашиваем
     by('content').hidden = true; tgStatus = ''; last = null; dead = true;
     clearTimeout(tgTimer); clearTimeout(siteTimer);
   }
   by('retry').hidden = dead || Boolean(last); // первая загрузка сорвалась: на экране ничего нет, даем повторить
   notice(texts[code] || (last ? 'Не удалось продолжить. Проверьте интернет и попробуйте снова.'
     : unsure || 'Страница не загрузилась. Проверьте интернет и нажмите «Повторить».'));
 }
 // итог действия неизвестен или работу остановили: само действие не повторяем, показываем, что есть на сервере
 async function settled(code) {
   try { show(await request('status', {token})); }
   catch (error) {
     if (error.message === 'gone') return refuse('gone');
     if (code === 'service_hold') return refuse(code);
     // прошел ли шаг, неизвестно: прежние кнопки звали бы повторить его. «Повторить» здесь только перечитывает
     last = null; by('content').hidden = true;
     unsure = 'Ответ не пришел, и обновить страницу не вышло. Прошел ли последний шаг, пока неизвестно. ' +
       'Проверьте интернет и нажмите «Повторить»: страница покажет, что получилось.';
     return refuse(code);
   }
   if (code !== 'service_hold' && last.held !== true) notice((code === 'timeout'
     ? 'Ответ не пришел, мы перестали ждать.' : 'Ответ не дошел.') + ' Ниже то, что известно сейчас. Если шаг не ' +
     'завершен, нажмите кнопку еще раз.');
   else if (last.held !== true) refuse(code); // остановку успели снять
 }
 async function run(action) {
   if (busy) return;
   busy = true;
   document.querySelectorAll('button').forEach(b => b.disabled = true);
   try { await action(); }
   catch (error) {
     if (last && ['timeout', 'unknown', 'service_hold'].includes(error.message)) await settled(error.message);
     else refuse(error.message);
   }
   finally { busy = false; document.querySelectorAll('button').forEach(b => b.disabled = false); }
 }
 by('copy').onclick = () => run(async () => {
   const link = location.origin + location.pathname + '#' + token;
   try { await navigator.clipboard.writeText(link); notice('Ссылка скопирована. Вставьте ее в обычном браузере.'); }
   catch (_) { notice('Скопируйте ссылку вручную: ' + link); }
 });
 const refresh = () => run(async () => show(await request('status', {token})));
 // «Назад» из Яндекса или Google показывает сохраненную страницу: обновляем состояние
 // погашенную ссылку не перечитываем: ответ известен, а сбой сети затер бы сообщение о ней
 window.addEventListener('pageshow', event => { if (event.persisted && token && !dead) load(); });
 // вернулись на вкладку или появилась сеть: за это время шаг могли завершить в другом браузере, а ссылку отозвать
 const wake = () => { if (!document.hidden && token && !dead && !busy) return reread(); };
 document.addEventListener('visibilitychange', wake);
 window.addEventListener('online', wake);
 window.addEventListener('hashchange', () => location.reload());
 const query = new URLSearchParams(location.search);
 const back = query.get('site'); // возврат из WordPress: только код результата
 // вход, который сервер не принял: устарел, начат в другом браузере или в другой вкладке. Ссылка при этом действует
 const login = Object.hasOwn(services, query.get('login') || '') ? query.get('login') : '';
 // возврат с GitHub: только код результата, его слова в ghTexts
 const hub = query.get('github');
 if (back || login || hub) history.replaceState(null, '', location.pathname + location.hash);
 let told = false; // чем кончился возврат, говорим один раз: загрузка бывает и повторной
 const load = () => refresh().then(() => {
   if (told || !last) return;
   told = true;
   if (back && back !== 'ok') notice(Object.hasOwn(siteTexts, back) ? siteTexts[back] : siteTexts.failed);
   if (hub && hub !== 'ok') {
     // карточка уже говорит то же самое: показываем ее, а не сообщение поверх ее заголовка
     const git = last.github || {};
     const said = git.reason === hub || (hub === 'requested' && git.status === hub) ||
       (hub === 'choose' && git.status === 'choosing');
     if (last.held !== true && said) {
       if (ghCard && ghCard.scrollIntoView) ghCard.scrollIntoView({block: 'center'});
     } else notice(ghText(hub));
   }
   const step = login && last.held !== true && last[login];
   if (step && (['pending', 'waiting', 'failed', 'lost'].includes(step.status) || step.ask || step.tried ||
     (step.gap && !step.gap_skipped))) notice('Вход в ' +
     services[login].name + ' не завершился: прошло больше 10 минут или его начали в другом окне или браузере. ' +
     'Нажмите кнопку на этой странице еще раз, ссылка действует.');
 });
 by('retry').onclick = load;
 if (token) load();
 else if (hub) notice((hub === 'ok' ? 'GitHub подключен. ' : ghText(hub) + ' ') +
   'Чтобы продолжить, откройте ссылку из сообщения еще раз.');
 else notice(login ? 'Вход не завершился: его начали в другом браузере или окне. Откройте ссылку из сообщения ' +
   'еще раз и пройдите вход в том же браузере, ссылка действует.'
   : 'Откройте ссылку из сообщения еще раз. Если она не открывается, попросите новую.');
})();
</script></body></html>""".replace("GITHUBSCRIPT", access_github_page.script()).replace(
        "SOCIALSCRIPT", access_social_page.script()).replace("NONCE", nonce).replace(
        "TGVERSION", tg_channel.CONSENT_VERSION).replace("TGCONSENT", access_telegram.CONSENT_TEXT)
    return HTMLResponse(html, headers={
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        ),
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    })
