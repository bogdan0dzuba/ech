// Форма бесплатной проверки сайта и окно «Полный отчет»: одни на все страницы (главная, отрасли). Обе ведет /site.js.
import { SITE } from '../config.mjs';
import { html } from './html.mjs';

// Форма бесплатного аудита по адресу сайта. Поле без name: без скрипта браузер ничего не отправит, кнопка ведет в «Контакты».
// Проверка выключена (AUDIT_API=off): скрипт открывает письмо с адресом сайта, подписи говорят об этом.
// Скрипт /site.js запускает проверку на SITE.auditApi, показывает треть отчета и PDF; остальное после контакта
// (окно #lead), и только если на сайте есть согласие (SITE.auditConsentVersion) и сервер принимает заявки.
export function auditForm(id, { button = SITE.auditApi ? 'Проверить сайт бесплатно' : 'Заказать бесплатный аудит', hint = 'Адрес вашего сайта, например vash-sait.ru' } = {}) {
  return html`<form class="audit" id="${id}" action="/kontakty/" method="get" data-api="${SITE.auditApi}" data-app="${SITE.auditApi ? SITE.appUrl : ''}" data-consent="${SITE.auditConsentVersion}" data-mail="${SITE.contact.email}">
<div class="audit-row">
<label class="sr" for="${id}-url">Адрес вашего сайта</label>
<input id="${id}-url" data-f="url" type="text" inputmode="url" autocomplete="url" autocapitalize="off" spellcheck="false" required placeholder="${hint}">
<button class="btn btn-accent btn-lg" type="submit">${button}</button>
</div>
<p class="audit-note small">${SITE.auditApi ? 'Диагностика SEO и GEO: сводка за 5-10 секунд, страницы сайта до полутора минут. Регистрация не нужна.' : 'Откроется письмо с адресом сайта. Отправьте его: проверим сайт и ответим письмом. Регистрация не нужна.'}</p>
<p class="audit-msg" role="status" aria-live="polite"></p>
<div class="audit-out" hidden></div>
</form>`;
}

// Окно «Полный отчет»: одно на страницу, открывает site.js. Без согласия на сайте не выводится вовсе.
export function leadDialog() {
  if (!SITE.auditConsentVersion) return '';
  return html`<dialog class="lead-dlg" id="lead" aria-labelledby="lead-h">
<form class="lead-form" method="dialog">
<button class="lead-x" type="button" data-act="close" aria-label="Закрыть">×</button>
<h3 id="lead-h">Полный отчет</h3>
<p class="muted">После заявки скачаете полный отчет в PDF. Менеджер позвонит или напишет в Telegram, чтобы ответить на вопросы.</p>
<label for="lead-contact">Телефон или имя в Telegram</label>
<input class="fld ym-hide-content ym-disable-keys" id="lead-contact" data-f="contact" type="text" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="64" required placeholder="+7 999 123-45-67 или @imya">
<label for="lead-mail">Почта, если хотите получить отчет письмом</label>
<input class="fld ym-hide-content ym-disable-keys" id="lead-mail" data-f="mail" type="text" inputmode="email" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="254" placeholder="imya@sait.ru">
<label class="audit-consent lead-news"><input type="checkbox" data-f="news" data-version="${SITE.newsConsentVersion}"> <span>Согласен получать на почту <a href="/soglasie-na-pisma/" target="_blank" rel="noopener">советы и предложения Echo AI</a>. Необязательно, отписаться можно в любом письме</span></label>
<label class="audit-consent"><input type="checkbox" data-f="consent"> <span>Даю <a href="/soglasie/" target="_blank" rel="noopener">согласие на обработку персональных данных</a> · <a href="/politika-konfidencialnosti/" target="_blank" rel="noopener">Политика</a></span></label>
<p class="audit-msg" role="status" aria-live="polite"></p>
<button class="btn btn-accent btn-lg" type="submit" data-act="send">Отправить заявку</button>
</form>
</dialog>`;
}
