import { SITE_URL } from "./brand";

// Ссылки на юридические тексты. Тексты пишет владелец с юристом (docs/CABINET.md, раздел 2).
// offerUrl пока null: страница оферты есть (/oferta/), но адрес здесь добавляет в окно входа согласие с офертой.
// Это меняет текст согласия клиента, поэтому ставится отдельным PR.
export const LEGAL = {
  policyUrl: `${SITE_URL}/politika-konfidencialnosti/`,
  offerUrl: null as string | null,
};
export const CONTACT_URL = `${SITE_URL}/kontakty/`;
