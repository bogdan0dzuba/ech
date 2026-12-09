// Единственное место настроек сайта. Секретов здесь нет.
const env = process.env;

function normTelegram(v) {
  if (!v) return '';
  if (/^@[A-Za-z0-9_]{4,32}$/.test(v)) return `https://t.me/${v.slice(1)}`;
  if (/^https:\/\/t\.me\/[A-Za-z0-9_+]{4,64}$/.test(v)) return v;
  throw new Error('CONTACT_TELEGRAM: нужен https://t.me/имя или @имя');
}

function normEndpoint(v) {
  if (!v) return '';
  if (!/^https:\/\/[a-z0-9.-]+\.[a-z]{2,}(\/[A-Za-z0-9/_-]*)?$/.test(v)) throw new Error('AUDIT_ENDPOINT: нужен https-адрес без параметров');
  return v;
}

export const SITE = {
  name: 'Echo AI',
  url: 'https://echo-ai.tech',
  appUrl: 'https://app.echo-ai.tech',
  lang: 'ru',
  // Пока false: страницы закрыты noindex, пока владелец не утвердит тексты.
  // Открыть: переменная SITE_INDEX=1 при сборке (workflow) или поменять здесь.
  indexable: env.SITE_INDEX === '1',
  // Яндекс.Метрика: номер счетчика вставляется здесь (или METRIKA_ID при сборке). Пусто = счетчика нет.
  metrikaId: env.METRIKA_ID || '',
  // Контакты и оператор персональных данных. Пусто = на страницах «уточняется».
  // При SITE_INDEX=1 сборка падает, пока поля не заполнены.
  contact: {
    email: env.CONTACT_EMAIL || '',
    telegram: normTelegram(env.CONTACT_TELEGRAM || ''), // https://t.me/имя или @имя
  },
  // Прием заявок на бесплатный аудит (форма на главной). Пусто = форма ничего не отправляет и честно
  // предлагает написать на почту. Адрес задается при сборке, когда на сервере есть прием заявок.
  auditEndpoint: normEndpoint(env.AUDIT_ENDPOINT || ''),
  // Тексты юриста для формы аудита: подпись согласия (обычный текст) и абзац политики (HTML).
  // Пока пусто: на странице заметная заглушка, а включить прием заявок (AUDIT_ENDPOINT) сборка не даст.
  auditConsent: '',
  auditPrivacy: '',
  operator: env.OPERATOR_NAME || '', // ФИО самозанятого/ИП или название организации
  operatorInn: env.OPERATOR_INN || '',
  updated: '2026-12-08',
  caseDate: '04.12.2026',
};

export function requireForAudit() {
  if (SITE.auditEndpoint && (!SITE.auditConsent || !SITE.auditPrivacy)) {
    throw new Error('AUDIT_ENDPOINT задан, но нет текстов юриста: SITE.auditConsent и SITE.auditPrivacy в config.mjs');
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
