// Единственное место настроек сайта. Секретов здесь нет.
const env = process.env;

function normTelegram(v) {
  if (!v) return '';
  if (/^@[A-Za-z0-9_]{4,32}$/.test(v)) return `https://t.me/${v.slice(1)}`;
  if (/^https:\/\/t\.me\/[A-Za-z0-9_+]{4,64}$/.test(v)) return v;
  throw new Error('CONTACT_TELEGRAM: нужен https://t.me/имя или @имя');
}

function normApi(v) {
  if (!v) return '';
  // Только адрес сервера (https://api.echo-ai.tech), без пути и параметров: пути задает site.js.
  if (!/^https:\/\/[a-z0-9.-]+\.[a-z]{2,}$/.test(v)) throw new Error('AUDIT_API: нужен https-адрес сервера без пути, например https://api.echo-ai.tech');
  return v;
}

const ECHO_METRIKA_ID = '114964106';
function normMetrika(v) {
  const t = (v || '').trim();
  if (!t) return ECHO_METRIKA_ID;
  if (t.toLowerCase() === 'off') return '';
  return t; // формат проверяет layout.mjs (метрика падает на мусоре при сборке)
}

export const SITE = {
  name: 'Echo AI',
  url: 'https://echo-ai.tech',
  appUrl: 'https://app.echo-ai.tech',
  lang: 'ru',
  // Пока false: страницы закрыты noindex, пока владелец не утвердит тексты.
  // Открыть: переменная SITE_INDEX=1 при сборке (workflow) или поменять здесь.
  indexable: env.SITE_INDEX === '1',
  // Яндекс.Метрика: счетчик Echo AI 114964106 (docs/SEO-INTEGRATIONS.md, раздел 5). Номер счетчика публичен
  // (виден в коде любой страницы), секрета в нем нет. Переменная METRIKA_ID при сборке заменяет номер;
  // METRIKA_ID=off отключает счетчик. Пустая переменная репозитория (она приходит в сборку пустой строкой) номер не меняет.
  metrikaId: normMetrika(env.METRIKA_ID),
  // Контакты и оператор персональных данных. Пусто = на страницах «уточняется».
  // При SITE_INDEX=1 сборка падает, пока поля не заполнены.
  contact: {
    email: env.CONTACT_EMAIL || '',
    telegram: normTelegram(env.CONTACT_TELEGRAM || ''), // https://t.me/имя или @имя
  },
  // Бесплатный аудит по адресу сайта (форма на главной). AUDIT_API = адрес сервера проверки.
  // Пусто = форма ничего не отправляет и честно говорит, что проверка скоро откроется.
  auditApi: normApi(env.AUDIT_API || ''),
  // Согласие на обработку номера телефона для полного отчета: отдельный документ /soglasie/
  // (152-ФЗ с 01.09.2025). auditConsent = HTML текста согласия, auditConsentVersion = его версия (дата),
  // та же, что lead.consent_version на сервере. Пока пусто: окно контакта не показывается, контакты не собираем.
  // auditPrivacy = абзац политики о форме (HTML).
  auditConsent: '',
  auditConsentVersion: '',
  auditPrivacy: '',
  operator: env.OPERATOR_NAME || '', // ФИО самозанятого/ИП или название организации
  operatorInn: env.OPERATOR_INN || '',
  // Те же сведения, что в опубликованной оферте (site/pages/oferta.md): политика называет оператора всегда (152-ФЗ, ст. 18.1),
  // тест сверяет их с офертой.
  legal: {
    operator: 'индивидуальный предприниматель Дзюба Богдан Александрович, ИНН 780457701365, ОГРНИП 325784700177463',
    email: 'mail@micelit.ru',
  },
  updated: '2026-12-08',
  caseDate: '04.12.2026',
};

export function requireForAudit() {
  const parts = [SITE.auditConsent, SITE.auditConsentVersion, SITE.auditPrivacy].filter(Boolean).length;
  if (parts && parts < 3) {
    throw new Error('Согласие для формы аудита заполнено не полностью: нужны SITE.auditConsent, auditConsentVersion и auditPrivacy');
  }
  if (SITE.auditConsentVersion && !/^\d{4}-\d{2}-\d{2}$/.test(SITE.auditConsentVersion)) {
    throw new Error('SITE.auditConsentVersion: нужна дата ГГГГ-ММ-ДД');
  }
}

export function requireForIndexing() {
  if (!SITE.indexable) return;
  const missing = [];
  if (!SITE.contact.email && !SITE.contact.telegram) missing.push('CONTACT_EMAIL или CONTACT_TELEGRAM');
  if (!SITE.operator) missing.push('OPERATOR_NAME');
  if (!SITE.operatorInn) missing.push('OPERATOR_INN');
  if (missing.length) {
    throw new Error('SITE_INDEX=1, но не заданы: ' + missing.join(', '));
  }
}
