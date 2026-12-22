"""Мобильная страница, на которой человек по ссылке подтверждает доступ к аналитике одного сайта (решение 1241)."""
import secrets

from fastapi.responses import HTMLResponse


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
.card { background: white; border: 1px solid #dce2ea; border-radius: 16px; padding: 20px; margin: 16px 0 }
button {
  font: inherit; font-weight: 600; min-height: 48px; border: 0; border-radius: 10px;
  padding: 10px 16px; width: 100%; cursor: pointer; background: #2358b8; color: white; margin-top: 8px
}
button.secondary { background: #edf1f7; color: #253c60 }
button:disabled { opacity: .55; cursor: wait }
button:focus-visible { outline: 3px solid #e19b22; outline-offset: 2px }
.muted { color: #46566b; font-size: 14px }
.status { font-weight: 600 }
a { color: #2358b8 }
[hidden] { display: none!important }
</style>
</head>
<body><main>
<div class="brand">Echo AI</div>
<h1>Подключение аналитики</h1>
<div id="notice" role="status" aria-live="polite" class="card" hidden></div>
<section id="content" hidden>
<p>Сайт: <strong id="domain"></strong></p>
<p id="intro">Подтвердите доступ, остальное мы настроим сами. Регистрация в Echo AI не нужна.
Мы берем данные только этого сайта. Пароли нам не передаются.</p>
<p id="inapp" class="card" hidden>Вы открыли ссылку внутри приложения. Google там не дает войти: откройте страницу в
обычном браузере или скопируйте ссылку.</p>
<div id="cards"></div>
<p id="done" class="card status" hidden>Готово. Страницу можно закрыть, дальше все сделаем мы.</p>
<button class="secondary" id="copy">Скопировать ссылку</button>
<p class="muted">Отозвать доступ можно в любой момент в настройках аккаунта Яндекса или Google.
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
 let token = fragment, busy = false, counter = false;
 // секрет остается в адресе, пока человек не ушел в сервис: иначе «Открыть в браузере» откроет пустую страницу
 if (fragment) { try { sessionStorage.removeItem(key); } catch (_) {} }
 else { try { token = sessionStorage.getItem(key) || ''; } catch (_) {} }
 const inApp = Boolean(window.TelegramWebviewProxy || window.TelegramWebview ||
   /; wv|Telegram|Instagram|FBAN|FBAV/.test(navigator.userAgent));
 const notice = message => { by('notice').textContent = message; by('notice').hidden = !message; };
 const services = {
   yandex: {name:'Яндекс', host:'oauth.yandex.ru', about:'Метрика и Вебмастер: посещения сайта и место в поиске.'},
   google: {name:'Google', host:'accounts.google.com', about:'Search Console и Analytics, только чтение. ' +
     'Если сайта в Google нет, пропустите этот шаг.'}
 };
 const labels = {connected:'Подключено', skipped:'Пропущено', failed:'Не подключилось',
   missing:'В этом аккаунте сайта нет'};
 const reasons = {
   denied:'Доступ не подтвержден. Если это случайность, попробуйте еще раз.',
   scopes:'Доступ дан не полностью. Попробуйте еще раз и оставьте все отметки.',
   other_account:'Сервис уже подключен. Если аккаунт нужно сменить, напишите тому, кто прислал ссылку.',
   unavailable:'Сервис не ответил. Попробуйте еще раз через минуту.',
   too_many:'В этом аккаунте очень много сайтов, нужный среди них не нашелся. Войдите в другой аккаунт или напишите ' +
     'тому, кто прислал ссылку.',
   saved:'Раньше сайт был подключен через другой аккаунт. Войдите в него. Если его больше нет, напишите тому, кто ' +
     'прислал ссылку.',
   unproven:''
 };
 async function request(path, data) {
   const response = await fetch('/access-link/' + path, {
     method:'POST', headers:{'Content-Type':'application/json'},
     body:JSON.stringify(data), credentials:'same-origin', cache:'no-store',
     referrerPolicy:'no-referrer'
   });
   if (!response.ok) throw new Error(response.status === 410 ? 'gone' : 'request');
   return response.json();
 }
 function add(parent, tag, text, cls) {
   const item = document.createElement(tag);
   item.textContent = text;
   if (cls) item.className = cls;
   parent.append(item);
   return item;
 }
 const connect = (id, create) => run(async () => {
   try { sessionStorage.setItem(key, token); } catch (_) { throw new Error('storage'); }
   const result = await request('start', {token, provider:id, create, counter: create && counter});
   const url = new URL(result.url);
   if (url.protocol !== 'https:' || url.username || url.password ||
     url.hostname !== services[id].host || url.port) throw new Error('url');
   history.replaceState(null, '', location.pathname);
   location.assign(url.href);
 });
 function show(data) {
   by('domain').textContent = data.domain;
   counter = data.counter_offered === true;
   const cards = by('cards'); cards.replaceChildren();
   let open = 0, connected = 0;
   for (const [id, service] of Object.entries(services)) {
     if (id === 'google' && !data.google_available) continue;
     const {status, reason} = data[id];
     const card = document.createElement('section'); card.className = 'card';
     add(card, 'h2', service.name);
     if (labels[status]) add(card, 'p', labels[status], 'status');
     if (status === 'connected') connected += 1;
     else {
       if (status !== 'skipped') open += 1;
       if (status === 'failed' && reasons[reason]) add(card, 'p', reasons[reason]);
       if (status === 'missing' && reasons[reason]) add(card, 'p', reasons[reason]);
       else if (status === 'missing') add(card, 'p', id === 'yandex'
         ? 'Войдите в другой аккаунт или разрешите нам добавить ' + (counter ? 'недостающее.' : 'сайт в Вебмастер.')
         : 'Войдите в другой аккаунт или пропустите шаг.');
       add(card, 'p', service.about);
       if (id === 'yandex') {
         add(card, 'p', counter
           ? 'Если у этого сайта в вашем аккаунте еще нет своего счетчика Метрики или его нет в Вебмастере, вы ' +
             'можете разрешить нам создать счетчик и добавить сайт. На странице Яндекса оставьте отметку об ' +
             'изменении Метрики. Другие сайты и счетчики мы не меняем.'
           : 'Если сайта еще нет в Вебмастере, вы можете разрешить нам добавить его в вашем ' +
             'аккаунте. Другие сайты и настройки мы не меняем.');
         add(card, 'button', counter ? 'Подключить и добавить недостающее' : 'Подключить и добавить сайт в Вебмастер')
           .onclick = () => connect(id, true);
         add(card, 'button', 'Только чтение, ничего не добавлять', 'secondary').onclick = () => connect(id, false);
       } else {
         add(card, 'button', 'Подключить ' + service.name).onclick = () => connect(id, false);
       }
       if (status !== 'skipped') {
         add(card, 'button', 'Пропустить', 'secondary').onclick =
           () => run(async () => show(await request('skip', {token, provider:id})));
       }
     }
     cards.append(card);
   }
   by('inapp').hidden = !inApp || !open;
   by('done').hidden = open > 0 || !connected;
   by('content').hidden = false; notice('');
 }
 const texts = {
   gone:'Ссылка больше не действует. Попросите новую у того, кто ее прислал.',
   storage:'Браузер не дает сохранить данные страницы. Отключите режим инкогнито или откройте другой браузер.'
 };
 async function run(action) {
   if (busy) return;
   busy = true;
   document.querySelectorAll('button').forEach(b => b.disabled = true);
   try { await action(); }
   catch (error) {
     if (error.message === 'gone') by('content').hidden = true;
     notice(texts[error.message] || 'Не удалось продолжить. Проверьте интернет и попробуйте снова.');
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
 window.addEventListener('pageshow', event => { if (event.persisted && token) refresh(); });
 window.addEventListener('hashchange', () => location.reload());
 if (token) refresh();
 else notice('Откройте ссылку из сообщения еще раз. Если она не открывается, попросите новую.');
})();
</script></body></html>""".replace("NONCE", nonce)
    return HTMLResponse(html, headers={
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        ),
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    })
