import { useEffect, useRef } from "react";

/** Что карточка Telegram или ВКонтакте знает о канале: для ее строки в списке «Подключений» сотрудника. hidden: этот канал сейчас не предлагаем. */
export interface ChannelState {
  status: "loading" | "failed" | "none" | "active" | "needs_action";
  hidden: boolean;
  name: string | null;
}

export function useChannelState(tell: ((s: ChannelState) => void) | undefined, status: string | null, loading: boolean, hidden: boolean, name: string | null): void {
  const fn = useRef(tell);
  fn.current = tell;
  const st: ChannelState["status"] = status === "active" || status === "needs_action" ? status : status !== null ? "none" : loading ? "loading" : "failed";
  useEffect(() => fn.current?.({ status: st, hidden, name }), [st, hidden, name]);
}
