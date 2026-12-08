// Единственное место настроек сайта. Секретов здесь нет.
const env = process.env;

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
    telegram: env.CONTACT_TELEGRAM || '', // например https://t.me/имя
  },
  operator: env.OPERATOR_NAME || '', // ФИО самозанятого/ИП или название организации
  operatorInn: env.OPERATOR_INN || '',
  updated: '2026-12-08',
  caseDate: '04.12.2026',
};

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
