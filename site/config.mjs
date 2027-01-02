// Единственное место настроек сайта. Секретов здесь нет.
import { CONSENT, NEWS } from './consent.mjs';

const env = process.env;

function normTelegram(v) {
  if (!v) return '';
  if (/^@[A-Za-z0-9_]{4,32}$/.test(v)) return `https://t.me/${v.slice(1)}`;
  if (/^https:\/\/t\.me\/[A-Za-z0-9_+]{4,64}$/.test(v)) return v;
  throw new Error('CONTACT_TELEGRAM: нужен https://t.me/имя или @имя');
}

const ECHO_AUDIT_API = 'https://api.echo-ai.tech';
function normApi(env) {
  const v = (env || '').trim();
  if (!v) return ECHO_AUDIT_API;
  if (v.toLowerCase() === 'off') return '';
  // Только адрес сервера (https://api.echo-ai.tech), без пути и параметров: пути задает site.js.
  if (!/^https:\/\/[a-z0-9.-]+\.[a-z]{2,}$/.test(v)) throw new Error('AUDIT_API: нужен https-адрес сервера без пути, например https://api.echo-ai.tech');
  return v;
}

// Опечатка в переменной не должна молча оставить сайт открытым: понимаем только пусто, 1 и 0.
function normIndex(v) {
  const t = (v || '').trim();
  if (t === '' || t === '1') return true;
  if (t === '0') return false;
  throw new Error('SITE_INDEX: нужно 0 (закрыть сайт от поиска), 1 или пусто');
}

const ECHO_MAIL = 'info@echo-ai.tech';
const ECHO_METRIKA_ID = '114964106';
function normMetrika(v) {
  const t = (v || '').trim();
  if (!t) return ECHO_METRIKA_ID;
  if (t.toLowerCase() === 'off') return '';
  return t; // формат проверяет layout.mjs (метрика падает на мусоре при сборке)
}

export const SITE = {
  // подтверждение сайта в Студии Дзена, значение публичное (docs/research/dzen-rss.md); только на главной
  dzenTag: 'LACeVKJXj8HBRM0dzf5uiIjVMQMj3ftH4Fvcl6DOh651b6LyNdNODReggwLLIA7k',
  name: 'Echo AI',
  url: 'https://echo-ai.tech',
  appUrl: 'https://app.echo-ai.tech',
  lang: 'ru',
  // Сайт открыт для поиска (решение 1567). Закрыть все страницы разом: переменная репозитория SITE_INDEX=0 и новый выкат.
  indexable: normIndex(env.SITE_INDEX),
  // Яндекс.Метрика: счетчик Echo AI 114964106 (docs/SEO-INTEGRATIONS.md, раздел 5). Номер счетчика публичен
  // (виден в коде любой страницы), секрета в нем нет. Переменная METRIKA_ID при сборке заменяет номер;
  // METRIKA_ID=off отключает счетчик. Пустая переменная репозитория (она приходит в сборку пустой строкой) номер не меняет.
  metrikaId: normMetrika(env.METRIKA_ID),
  // Контакты. Почта по умолчанию та же, что в опубликованной оферте и политике: ящик на своем домене, личную не ставить.
  contact: {
    email: env.CONTACT_EMAIL || ECHO_MAIL,
    telegram: normTelegram(env.CONTACT_TELEGRAM || ''), // https://t.me/имя или @имя
  },
  // Бесплатный аудит по адресу сайта (форма на главной). AUDIT_API заменяет адрес сервера проверки, пустая ничего не меняет.
  // AUDIT_API=off: форма открывает письмо с адресом сайта, и аудит делаем мы; тексты вокруг формы это и говорят.
  auditApi: normApi(env.AUDIT_API),
  // Согласие на обработку контакта для полного отчета: отдельный документ /soglasie/
  // (152-ФЗ с 01.09.2025). auditConsent = HTML текста согласия, auditConsentVersion = его версия (дата),
  // та же, что lead.consent_version на сервере. Пусто: окна контакта нет, контакты не собираем. Текст: consent.mjs.
  // auditPrivacy = абзац политики о форме (HTML).
  auditConsent: CONSENT.text,
  auditConsentVersion: CONSENT.version,
  auditPrivacy: CONSENT.privacy,
  // Согласие на письма с советами и предложениями: своя страница /soglasie-na-pisma/ и своя необязательная отметка.
  newsConsent: NEWS.text,
  newsConsentVersion: NEWS.version,
  // Те же сведения, что в опубликованной оферте (site/pages/oferta.md): политика и контакты называют оператора всегда (152-ФЗ, ст. 18.1),
  // тест сверяет их с офертой.
  legal: {
    name: 'ИП Дзюба Богдан Александрович',
    operator: 'индивидуальный предприниматель Дзюба Богдан Александрович, ИНН 780457701365, ОГРНИП 325784700177463',
    email: ECHO_MAIL,
  },
  updated: '2026-12-24',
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
  // Форма спрашивает телефон, имя в Telegram и почту, а сервер берет почту только с этой версии (lead_mail.MAIL_SINCE).
  if (SITE.auditConsentVersion && SITE.auditConsentVersion < '2026-12-30') {
    throw new Error('SITE.auditConsentVersion: текст согласия должен называть имя в Telegram и почту, версия от 2026-12-30 или новее');
  }
  // с этой версии сервер хранит в заявке страницу, с которой пришли к форме (audit_source.PAGE_SINCE)
  if (SITE.auditConsentVersion >= '2026-12-31' && !/[Сс]траниц[ау][^<]*запустил/.test(SITE.auditConsent)) {
    throw new Error('SITE.auditConsent: с версии 2026-12-31 текст согласия должен называть страницу, с которой запустили проверку');
  }
}
