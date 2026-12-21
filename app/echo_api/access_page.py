"""Мобильная страница подключения доступов."""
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
[hidden] { display: none!important }
</style>
</head>
<body><main>
<div class="brand">Echo AI</div>
<h1>Подключение доступов</h1>
<p id="intro">Подключите сервисы для вашего сайта.
Вы сами выбираете, какие доступы предоставить.</p>
<div id="notice" role="status" aria-live="polite" class="card" hidden></div>
<section id="content" hidden>
<p class="muted">Сайт: <strong id="domain"></strong></p>
<div id="cards"></div>
<button class="secondary" id="refresh">Проверить снова</button>
<p class="muted">После подключения можно закрыть эту страницу
и вернуться в Telegram.</p>
</section>
<noscript><p>Для подключения включите JavaScript в браузере.</p></noscript>
</main>
<script nonce="NONCE">
(() => {
 const by = id => document.getElementById(id);
 const key = 'echo_access_token';
 const fragment = location.hash.slice(1);
 let token = '';
 try { token = sessionStorage.getItem(key) || ''; } catch (_) {}
 if (fragment) {
   token = '';
   try { sessionStorage.removeItem(key); } catch (_) {}
   history.replaceState(null, '', location.pathname);
 }
 const notice = message => { by('notice').textContent = message; by('notice').hidden = !message; };
 const providers = {yandex:'Яндекс',google:'Google'};
 let busy = false;
 async function request(path, data) {
   const response = await fetch('/access-link/' + path, {
     method:'POST', headers:{'Content-Type':'application/json'},
     body:JSON.stringify(data), credentials:'same-origin', cache:'no-store',
     referrerPolicy:'no-referrer'
   });
   if (!response.ok) throw new Error('request');
   return response.json();
 }
 function show(data) {
   by('domain').textContent = data.domain || 'Сайт';
   const cards = by('cards'); cards.replaceChildren();
   for (const [id, name] of Object.entries(providers)) {
     const raw = data[id];
     const status = typeof raw === 'string' ? raw : raw && raw.status;
     const card = document.createElement('section'); card.className = 'card';
     const title = document.createElement('h2'); title.textContent = name; card.append(title);
     const state = document.createElement('p'); state.className = 'status';
     const labels = {
       connected:'Подключено',
       skipped:'Пропущено',
       failed:'Не удалось подключить',
       waiting:'Ожидает подтверждения',
       pending:'Еще не подключено',
       missing:'Нет подключения'
     };
     state.textContent = labels[status] || 'Еще не подключено';
     card.append(state);
     if (status !== 'connected') {
       const connect = document.createElement('button');
       const retry = ['failed', 'waiting', 'skipped'].includes(status);
       connect.textContent = retry ? 'Подключить снова' : 'Подключить ' + name;
       connect.onclick = () => run(async () => {
         try { sessionStorage.setItem(key, token); } catch (_) {
           throw new Error('storage');
         }
         const result = await request('start', {token, provider:id});
         const url = new URL(result.url);
         const host = id === 'google' ? 'accounts.google.com' : 'oauth.yandex.ru';
         if (url.protocol !== 'https:' || url.username || url.password ||
           url.hostname !== host || url.port) throw new Error('url');
         location.assign(url.href);
       });
       card.append(connect);
       if (status !== 'skipped') {
         const skip = document.createElement('button');
         skip.className = 'secondary'; skip.textContent = 'Пропустить';
         skip.onclick = () => run(async () => show(await request('skip', {token, provider:id})));
         card.append(skip);
       }
     }
     cards.append(card);
   }
   by('content').hidden = false; notice('');
 }
 async function run(action) {
   if (busy) return;
   busy = true;
   document.querySelectorAll('button').forEach(b => b.disabled = true);
   try { await action(); }
   catch (_) {
     notice('Не удалось продолжить. Попробуйте снова. ' +
       'Если ссылка устарела, попросите новую.');
   }
   finally { busy = false; document.querySelectorAll('button').forEach(b => b.disabled = false); }
 }
 const refresh = () => run(async () => show(await request('status', {token})));
 if (fragment) { token = fragment; refresh(); }
 else if (token) { refresh(); }
 else {
   notice('Откройте персональную ссылку из Telegram. ' +
     'Если она устарела, попросите новую.');
 }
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
