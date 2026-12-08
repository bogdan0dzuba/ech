import { SITE_URL } from "./brand";

// Ссылки на юридические тексты. Тексты пишет владелец с юристом (docs/CABINET.md, раздел 2).
// offerUrl пока null: страницы оферты нет, и ссылку выдумывать нельзя. Появится страница, сюда ставится адрес.
export const LEGAL = {
  policyUrl: `${SITE_URL}/politika-konfidencialnosti/`,
  offerUrl: null as string | null,
};
export const CONTACT_URL = `${SITE_URL}/kontakty/`;
