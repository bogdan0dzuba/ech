// Что вместо «выберите счетчик» и «подтвердите права» говорят экраны с числами, пока это ведет «Настройка сайта» (Issue #1206, замечание 30).
import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { HealthSource, Me, SiteSetup } from "../api/types";
import { useSessionOptional } from "../auth/session";
import type { Loadable } from "../connections";
import { googleActive } from "../google";
import { numbersWait, yandexState } from "../home";
import { LEAD_LOADING, setupLeads, setupMatters, type SetupLead } from "../setupLead";

const COUNTER = ["counter_not_selected"];
const WEBMASTER = ["host_not_selected", "verification_needed"];

/** Ход настройки сайта. Экран «Аналитика» показывают и без сеанса: тогда настройки нет. */
function useSetup(need: (me: Me) => boolean): { me: Me; setup: Loadable<SiteSetup | null> } | null {
  const api = useApi();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const run = me && need(me) ? me.client.id : null;
  const [got, setGot] = useState<{ run: string; setup: Loadable<SiteSetup | null> } | null>(null);
  useEffect(() => {
    if (run === null) return;
    let on = true;
    const set = (setup: Loadable<SiteSetup | null>) => { if (on) setGot({ run, setup }); };
    api.getSiteSetup().then((data) => set({ status: "ready", data }), () => set({ status: "failed" }));
    return () => { on = false; };
  }, [api, run]);
  if (!me || run === null) return null;
  return { me, setup: got?.run === run ? got.setup : { status: "loading" } };
}

/** Слова и ссылка для источников, которые ждут настройку сайта. null: действует причина источника. */
export function useSetupWhy(sources: HealthSource[]): (s: HealthSource) => Pick<SetupLead, "note" | "to" | "label"> | null {
  const waits = sources.some((s) => [...COUNTER, ...WEBMASTER].includes(s.reason ?? ""));
  const got = useSetup((me) => waits && setupMatters(me));
  return (s) => {
    if (!got) return null;
    const leads = setupLeads(got.me, got.setup);
    const lead = COUNTER.includes(s.reason ?? "") ? leads.metrika : WEBMASTER.includes(s.reason ?? "") ? leads.webmaster : null;
    return lead === "loading" ? { note: LEAD_LOADING, to: "/connect", label: "Открыть «Подключения»" } : lead;
  };
}

/** Чисел нет, потому что счетчик еще заводит настройка: «Аналитике» показывать нечего. С подключенным Google его числа есть. */
export function useSetupPending(): "loading" | boolean {
  const got = useSetup((me) => Boolean(me.site) && !me.site?.metrika_counter_id && yandexState(me) === "on" && !googleActive(me.connections.find((c) => c.provider === "google")));
  if (!got) return false;
  if (got.setup.status === "loading") return "loading";
  return numbersWait(got.me, got.setup.status === "ready" ? got.setup.data : null) === "setup";
}
