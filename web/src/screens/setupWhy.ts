// Что вместо «выберите счетчик» и «подтвердите права» говорят экраны с числами, пока это ведет «Настройка сайта» (Issue #1206, замечание 30).
import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { HealthSource, Me, SiteSetup } from "../api/types";
import { useSessionOptional } from "../auth/session";
import type { Loadable } from "../connections";
import { googleActive } from "../google";
import { numbersWait, yandexState } from "../home";
import { webmasterRights } from "../setup";
import { LEAD_LOADING, metrikaLead, setupLeads, setupMatters, type SetupLead } from "../setupLead";

const LATE_MS = 8000;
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
    const done = (setup: Loadable<SiteSetup | null>) => { set(setup); clearTimeout(late); on = false; };
    // Ответ завис: действуют прежние слова, опоздавший ответ экран уже не меняет
    const late = setTimeout(() => done({ status: "failed" }), LATE_MS);
    api.getSiteSetup().then((data) => done({ status: "ready", data }), () => done({ status: "failed" }));
    return () => { on = false; clearTimeout(late); };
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

/** Из Вебмастера числа поиска идут и без счетчика. */
function searchOn(me: Me): boolean {
  const rights = webmasterRights(me.site);
  return Boolean(me.site?.webmaster_host_id) && rights !== "needs_confirm" && rights !== "setup";
}

/** Чисел нет ни у одного источника, потому что счетчик еще заводит настройка: ее шаг для «Аналитики». null: экран прежний. */
export function useSetupPending(): "loading" | SetupLead | null {
  const got = useSetup((me) => Boolean(me.site) && !me.site?.metrika_counter_id && !searchOn(me) && yandexState(me) === "on" && !googleActive(me.connections.find((c) => c.provider === "google")));
  if (!got) return null;
  if (got.setup.status === "loading") return "loading";
  const data = got.setup.status === "ready" ? got.setup.data : null;
  // needs_confirm бывает и у подтвержденного сайта, если отказал один запрос Вебмастера: собранные числа поиска не прячем
  if (data?.steps.webmaster) return null;
  return numbersWait(got.me, data) === "setup" ? metrikaLead(got.me, data) : null;
}
