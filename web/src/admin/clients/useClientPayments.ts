import { useEffect, useState } from "react";
import { useApi } from "../../api/context";
import type { FinClient } from "../../api/types";

/**
 * Оплата и статус аккаунта клиентов из раздела «ДДС и финансы» (Issue #93). Деньги живут в схеме finance, поэтому список
 * клиентов их не отдает: экран берет их у маршрута финансов, только если раздел открыт этому админу (enabled).
 * version: сменился, значит тариф меняли, и список читается заново.
 * off: раздела нет; ready: byId заполнен (клиента нет в byId: «нет данных»); error: не загрузилось, ничего не выдумываем.
 */
export type PaymentsView = { status: "off" | "loading" | "error" } | { status: "ready"; byId: Record<string, FinClient> };

const PAGE = 100; // размер страницы маршрута финансов
const MAX_PAGES = 10;

export function useClientPayments(enabled: boolean, version = 0): PaymentsView {
  const api = useApi();
  const [view, setView] = useState<PaymentsView>({ status: enabled ? "loading" : "off" });
  useEffect(() => {
    if (!enabled) {
      setView({ status: "off" });
      return;
    }
    let alive = true;
    setView({ status: "loading" });
    (async () => {
      const byId: Record<string, FinClient> = {};
      let total = 0;
      for (let page = 0; page < MAX_PAGES; page++) {
        const r = await api.listPaymentClients(page * PAGE);
        total = r.total;
        for (const c of r.items) byId[c.id] = c;
        if ((page + 1) * PAGE >= total || r.items.length === 0) break;
      }
      if (alive) setView({ status: "ready", byId });
    })().catch(() => alive && setView({ status: "error" }));
    return () => {
      alive = false;
    };
  }, [api, enabled, version]);
  return view;
}
