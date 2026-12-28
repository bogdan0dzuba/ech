import type { Api } from "../api/types";
import { rememberReturn } from "../connectReturn";

/** Начало входа через Яндекс ID: сервер проверяет согласие и отдает адрес Яндекса, на него переводим браузер. */
export async function beginLogin(api: Api, offer = false): Promise<void> {
  const url = await api.startLogin(offer);
  window.location.assign(url);
}

/** Подключение Метрики и Вебмастера уже вошедшим владельцем: сервер отдает адрес Яндекса, возврат на кабинет с ?connected=1 или ?connect_error=. */
export async function beginConnect(api: Api, back?: string | null, webmasterAccess?: "statistics"): Promise<void> {
  const url = webmasterAccess ? await api.startConnect({ webmasterAccess }) : await api.startConnect();
  rememberReturn("yandex", back); // шаг мастера, на который вернуться после согласия (Issue #577)
  window.location.assign(url);
}

/** Привязка Яндекс ID к аккаунту (настройки): сервер отдает адрес Яндекса, возврат на /settings?linked=yandex или ?link_error=. */
export async function beginLink(api: Api): Promise<void> {
  const url = await api.linkYandex();
  window.location.assign(url);
}

/**
 * Подключение Search Console и GA4 (сервер просит оба права на чтение при любом ga4, решение владельца 19.12.2026): сервер отдает адрес
 * согласия Google, возврат на кабинет с ?connected=google или ?connect_error=...&provider=google. Это доступ к данным, не вход.
 */
export async function beginGoogleConnect(api: Api, back?: string | null, ga4 = false, add = false): Promise<void> {
  const url = await api.startGoogleConnect(ga4 || add ? { ...(ga4 ? { ga4 } : {}), ...(add ? { add } : {}) } : undefined);
  rememberReturn("google", back);
  window.location.assign(url);
}
