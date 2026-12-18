import { useEffect, useState } from "react";
import { useApi } from "../../api/context";
import type { ServicePlan } from "../../api/types";

/**
 * Включенные тарифы для назначения прямо из списка клиентов (решение 945). Справочник читает только раздел «ДДС и финансы»
 * (enabled), остальным админам выбора тарифа в списке нет. off: раздела нет; error: не загрузилось, ничего не выдумываем.
 */
export type TariffsView = { status: "off" } | { status: "loading" } | { status: "error" } | { status: "ready"; plans: ServicePlan[] };

export function useTariffs(enabled: boolean): TariffsView {
  const api = useApi();
  const [view, setView] = useState<TariffsView>({ status: enabled ? "loading" : "off" });
  useEffect(() => {
    if (!enabled) {
      setView({ status: "off" });
      return;
    }
    let alive = true;
    setView({ status: "loading" });
    Promise.resolve().then(() => api.listTariffs()).then(
      (plans) => alive && setView({ status: "ready", plans: plans.filter((p) => p.active) }),
      () => alive && setView({ status: "error" }),
    );
    return () => {
      alive = false;
    };
  }, [api, enabled]);
  return view;
}
