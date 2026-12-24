// Что вместо «выберите счетчик» и «подтвердите права» говорят экраны с числами, пока это ведет «Настройка сайта» (Issue #1206, замечания 30, 34, 35).
import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { HealthSource, Me, SiteSetup } from "../api/types";
import { useSessionOptional, useSiteOff } from "../auth/session";
import type { Loadable } from "../connections";
import { googleActive } from "../google";
import { NUMBERS_WAIT, numbersWait, yandexState } from "../home";
import { webmasterRights } from "../setup";
import { LEAD_LOADING, metrikaLead, setupLeads, setupMatters, type SetupLead } from "../setupLead";
import { SITE_SETUP_PATH } from "../siteSetup";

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
    // сбой самого вызова тоже «ответа нет», а не падение экрана
    new Promise<SiteSetup | null>((resolve) => resolve(api.getSiteSetup())).then((data) => done({ status: "ready", data }), () => done({ status: "failed" }));
    return () => { on = false; clearTimeout(late); };
  }, [api, run]);
  if (!me || run === null) return null;
  return { me, setup: got?.run === run ? got.setup : { status: "loading" } };
}

/** Источник без чисел: чей он и почему пуст. */
type Stop = Pick<HealthSource, "key" | "reason">;
/** self: от человека сейчас ничего не нужно. */
export type SetupWhy = Pick<SetupLead, "note" | "to" | "label" | "self">;
/** Свежих визитов нет: еще не загружены или Метрика их не прислала («Сейчас на сайте»). */
const FRESH_EMPTY = ["fresh_not_loaded", "fresh_no_visits"];
/** Чисел еще не было. Без кода на сайте их и не будет: ждем не сбор, а код (Issue #1206, замечания 35, 36). */
const isFirst = (s: Stop) => (s.reason === "not_collected_yet" && ["goals", "search", "indexing"].includes(s.key)) || (s.key === "goals" && FRESH_EMPTY.includes(s.reason ?? ""));
const CODE_WAIT: SetupWhy = { note: NUMBERS_WAIT.counter, to: SITE_SETUP_PATH, label: "Что сделать", self: false };
const CHECKING: SetupWhy = { note: LEAD_LOADING, to: "/connect", label: "Открыть «Подключения»", self: true };

/**
 * Слова и ссылка для источников, которые ждут настройку сайта. null: действует причина источника.
 * first: отвечать и за источники без первого сбора; «Здоровье сайта» говорит о них своей общей строкой.
 */
export function useSetupWhy(sources: Stop[], first = false): (s: Stop) => SetupWhy | null {
  const waits = sources.some((s) => [...COUNTER, ...WEBMASTER].includes(s.reason ?? ""));
  const empty = first && sources.some(isFirst);
  const off = useSiteOff() && first; // экраны с числами отключенного сайта шаг настройки не называют
  const got = useSetup((me) => !off && ((waits && setupMatters(me)) || (empty && Boolean(me.site?.metrika_counter_id) && yandexState(me) === "on")));
  return (s) => {
    if (!got) return null;
    if (first && isFirst(s)) {
      if (got.setup.status === "loading") return CHECKING; // не мелькаем обещанием сбора
      const data = got.setup.status === "ready" ? got.setup.data : null;
      if (s.key !== "goals" && data?.steps.webmaster) return null; // права подтверждены: числа Вебмастера кода не ждут
      return numbersWait(got.me, data) === "counter" ? CODE_WAIT : null;
    }
    const leads = setupLeads(got.me, got.setup);
    const lead = COUNTER.includes(s.reason ?? "") ? leads.metrika : WEBMASTER.includes(s.reason ?? "") ? leads.webmaster : null;
    return lead === "loading" ? CHECKING : lead;
  };
}

/** То же для одного источника. */
export function useStopWhy(key: string, reason: string | null): SetupWhy | null {
  const stop = { key, reason };
  return useSetupWhy([stop], true)(stop);
}

/** Из Вебмастера числа поиска идут и без счетчика. */
function searchOn(me: Me): boolean {
  const rights = webmasterRights(me.site);
  return Boolean(me.site?.webmaster_host_id) && rights !== "needs_confirm" && rights !== "setup";
}

/** Чисел нет ни у одного источника, потому что счетчик еще заводит настройка: ее шаг для «Аналитики». null: экран прежний. */
export function useSetupPending(): "loading" | SetupLead | null {
  const off = useSiteOff(); // настройка отключенного сайта стоит: шага не называем
  const got = useSetup((me) => !off && Boolean(me.site) && !me.site?.metrika_counter_id && !searchOn(me) && yandexState(me) === "on" && !googleActive(me.connections.find((c) => c.provider === "google")));
  if (!got) return null;
  if (got.setup.status === "loading") return "loading";
  const data = got.setup.status === "ready" ? got.setup.data : null;
  // needs_confirm бывает и у подтвержденного сайта, если отказал один запрос Вебмастера: собранные числа поиска не прячем
  if (data?.steps.webmaster) return null;
  return numbersWait(got.me, data) === "setup" ? metrikaLead(got.me, data) : null;
}
