import type { Api } from "../api/types";

/** Начало входа через Яндекс ID: сервер проверяет согласие и отдает адрес Яндекса, на него переводим браузер. */
export async function beginLogin(api: Api): Promise<void> {
  const url = await api.startLogin();
  window.location.assign(url);
}
