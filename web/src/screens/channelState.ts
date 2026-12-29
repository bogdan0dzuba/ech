import { useEffect, useRef } from "react";

/** Что Дзен ждет от клиента: те же три случая, что в сводке Telegram (dzen_setup.news). */
export const DZEN_ASKS: Record<string, string> = {
  dzen_tag: "Метатег стоит на сайте, нажмите «Проверить» в Студии Дзена",
  dzen_ready: "Лента готова, можно подать заявку",
  dzen_down: "Лента на сайте не открывается больше суток",
};

/** Что карточка Telegram или ВКонтакте знает о канале: для ее строки в «Подключениях». hidden: этот канал сейчас не предлагаем. */
export interface ChannelState {
  status: "loading" | "failed" | "none" | "active" | "needs_action";
  hidden: boolean;
  name: string | null;
  /** Адрес канала или сообщества: название в строке становится ссылкой. Нет: у площадки нет открытого адреса. */
  url?: string | null;
  /** Подключен, но анонсы новых статей выключены. */
  muted?: boolean;
  /** Выключатель анонсов этого канала для строки. Нет: подключать нечего или менять может только владелец. */
  pause?: { busy: boolean; set: (enabled: boolean) => void };
  /** Чего ждем от клиента, готовым текстом для строки: ответа «Это ваш?» или шага для Дзена. */
  asks?: string | null;
  /** Внутри есть что прочесть: причина сбоя, ошибка загрузки или вопрос. Клиенту такая строка открывается сама. */
  alert?: boolean;
  /** Дзен берет статьи лентой с сайта: пауза Telegram его не касается. */
  feed?: boolean;
}

export function useChannelState(tell: ((s: ChannelState) => void) | undefined, status: string | null, loading: boolean, hidden: boolean, name: string | null,
  more: { reason?: string | null; muted?: boolean; asks?: string | null; url?: string | null; busy?: boolean; feed?: boolean; set?: (enabled: boolean) => void } = {}): void {
  const fn = useRef(tell);
  fn.current = tell;
  const st: ChannelState["status"] = status === "active" || status === "needs_action" ? status : status !== null ? "none" : loading ? "loading" : "failed";
  const muted = st === "active" && Boolean(more.muted), asks = more.asks || null;
  const url = more.url ?? null;
  const alert = st === "needs_action" || st === "failed" || asks !== null || Boolean(more.reason && more.reason !== "client");
  const set = useRef(more.set);
  set.current = more.set;
  const can = st === "active" && Boolean(more.set), busy = Boolean(more.busy), feed = st === "active" && Boolean(more.feed);
  useEffect(() => fn.current?.({ status: st, hidden, name, url, muted, asks, alert, feed, ...(can ? { pause: { busy, set: (on: boolean) => set.current?.(on) } } : {}) }),
    [st, hidden, name, url, muted, asks, alert, feed, can, busy]);
}
