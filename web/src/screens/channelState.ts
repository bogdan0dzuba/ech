import { useEffect, useRef } from "react";

/** Что карточка Telegram или ВКонтакте знает о канале: для ее строки в «Подключениях». hidden: этот канал сейчас не предлагаем. */
export interface ChannelState {
  status: "loading" | "failed" | "none" | "active" | "needs_action";
  hidden: boolean;
  name: string | null;
  /** Адрес канала или сообщества: название в строке становится ссылкой. Нет: у площадки нет открытого адреса. */
  url?: string | null;
  /** Подключен, но анонсы новых статей выключены. */
  muted?: boolean;
  /** Нашли канал и ждем ответа «Это ваш?». */
  asks?: boolean;
  /** Внутри есть что прочесть: причина сбоя, ошибка загрузки или вопрос. Клиенту такая строка открывается сама. */
  alert?: boolean;
}

export function useChannelState(tell: ((s: ChannelState) => void) | undefined, status: string | null, loading: boolean, hidden: boolean, name: string | null,
  more: { reason?: string | null; muted?: boolean; asks?: boolean; url?: string | null } = {}): void {
  const fn = useRef(tell);
  fn.current = tell;
  const st: ChannelState["status"] = status === "active" || status === "needs_action" ? status : status !== null ? "none" : loading ? "loading" : "failed";
  const muted = st === "active" && Boolean(more.muted), asks = Boolean(more.asks);
  const url = more.url ?? null;
  const alert = st === "needs_action" || st === "failed" || asks || Boolean(more.reason && more.reason !== "client");
  useEffect(() => fn.current?.({ status: st, hidden, name, url, muted, asks, alert }), [st, hidden, name, url, muted, asks, alert]);
}
