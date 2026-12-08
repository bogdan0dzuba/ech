import type { Api } from "../api/types";

/** Начало входа через Яндекс ID: сервер проверяет согласие и отдает адрес Яндекса, на него переводим браузер. */
export async function beginLogin(api: Api): Promise<void> {
  const url = await api.startLogin();
  window.location.assign(url);
}

/** Подключение Метрики и Вебмастера уже вошедшим владельцем: сервер отдает адрес Яндекса, возврат на кабинет с ?connected=1 или ?connect_error=. */
export async function beginConnect(api: Api): Promise<void> {
  const url = await api.startConnect();
  window.location.assign(url);
}
