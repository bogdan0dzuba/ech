import { SITE_URL } from "./brand";

// Ссылки на юридические тексты. Тексты пишет владелец с юристом (docs/CABINET.md, раздел 2).
// Меняете слова отметки об оферте в окне входа: меняйте и OFFER_CONSENT_VERSION (app/echo_api/config.py).
export const LEGAL = {
  policyUrl: `${SITE_URL}/politika-konfidencialnosti/`,
  offerUrl: `${SITE_URL}/oferta/`,
};
export const CONTACT_URL = `${SITE_URL}/kontakty/`;
/** Ящик команды, туда же приходят обращения «Написать нам»: app/echo_api/mail.py, SUPPORT. */
export const SUPPORT_EMAIL = "info@echo-ai.tech";
