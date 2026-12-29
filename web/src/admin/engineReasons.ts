import type { EngineReason } from "../api/types";

/** Причины из «Состояния движка», по которым «Клиенты» умеют отбирать (`?reason=`, список держит сервер). */
export const PROVIDERS = { yandex: "Яндекс", google: "Google" } as const;
export const SOURCES = [["goals", "Метрика"], ["indexing", "Вебмастер"], ["google_search", "Google Search Console"],
  ["google_traffic", "Google Analytics"], ["speed", "Скорость сайта"]] as const;

export const REASON_TITLE: Record<EngineReason, string> = {
  yandex: `Нужно переподключить ${PROVIDERS.yandex}`,
  google: `Нужно переподключить ${PROVIDERS.google}`,
  channels: "Нужно переподключить канал анонсов",
  ...(Object.fromEntries(SOURCES.map(([code, name]) => [code, `${name}: сбор со сбоем или числа устарели`])) as Record<(typeof SOURCES)[number][0], string>),
  site_error: "Сломалось подключение сайта",
  site_pending: "Подключение сайта ждет нас",
};

export const isReason = (v: string): v is EngineReason => Object.hasOwn(REASON_TITLE, v);
