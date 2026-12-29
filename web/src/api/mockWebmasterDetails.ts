/** Подробности Вебмастера в демо: у c1 есть все, у c2 сбой чтения поверх прежних данных, у остальных данных нет. Сервер не вызывается. */
import { normalizeWebmasterDetails, type WebmasterDetails } from "./webmasterDetails";

const AT = "2026-12-18T03:10:00+00:00";
const ok = (items: unknown, extra: object = {}) => ({ status: "ok", attempted_at: AT, fetched_at: AT, error: null, truncated: false, stale_reason: null, items, ...extra });
const none = { status: "no_data", attempted_at: null, fetched_at: null, error: null, truncated: false, stale_reason: null, items: null };

export function demoWebmasterRaw(clientId: string) {
  if (clientId !== "c1" && clientId !== "c2") {
    return { host_id: null, kinds: { diagnostics: none, events: none, links_samples: none, links_history: none } };
  }
  const diagnostics = ok({
    problems: [
      { code: "URL_ALERT_5XX", severity: "CRITICAL", state: "PRESENT", title: "Страницы отвечают ошибками сервера 5xx", text: "Часть страниц отвечает ошибкой сервера. Попросите разработчика или хостинг посмотреть журнал ошибок сервера и устранить причину." },
      { code: "NO_SITEMAPS", severity: "POSSIBLE_PROBLEM", state: "PRESENT", title: "Яндекс не использует карту сайта", text: "Добавьте карту сайта в Вебмастере или укажите ее в robots.txt." },
      { code: "NO_REGIONS", severity: "RECOMMENDATION", state: "UNDEFINED", title: "У сайта не задан регион", text: "Задайте регион в Вебмастере, если бизнес работает в конкретном городе." },
    ],
    bad_codes: 0,
    checked: 2,
    unknown_state: 0,
  });
  if (clientId === "c2") {
    return { host_id: "demo", kinds: { diagnostics: { ...diagnostics, status: "error", error: "forbidden", attempted_at: "2026-12-20T03:10:00+00:00", stale_reason: "old" }, events: { ...none, status: "error", error: "forbidden", attempted_at: AT }, links_samples: none, links_history: none } };
  }
  return {
    host_id: "demo",
    kinds: {
      diagnostics,
      events: ok({
        rows: [
          { url: "https://echo-ai.tech/blog/staraya-statya-o-prodvizhenii-sayta-v-poiske-i-v-otvetah-neyrosetey", title: "Старая статья о продвижении", event_date: "2026-12-15T00:00:00+03:00", event: "REMOVED_FROM_SEARCH", bad_http_status: null, target_url: null, reason: { title: "Страница признана малополезной", text: "Алгоритм Яндекса пока не считает страницу достаточно полезной. Стоит дополнить ее тем, чего нет на похожих страницах.", may_be_intentional: false } },
          { url: "https://echo-ai.tech/price-old", title: null, event_date: "2026-12-12T00:00:00+03:00", event: "REMOVED_FROM_SEARCH", bad_http_status: 404, target_url: null, reason: { title: "Страница отвечает ошибкой", text: "Робот получил ошибку вместо страницы. Верните страницу или настройте переадресацию.", may_be_intentional: false } },
          { url: "https://echo-ai.tech/?utm=demo", title: null, event_date: "2026-12-10T00:00:00+03:00", event: "REMOVED_FROM_SEARCH", bad_http_status: null, target_url: "https://echo-ai.tech/", reason: { title: "В поиске другой адрес этой страницы", text: "Яндекс считает основным другой адрес.", may_be_intentional: true } },
          { url: "https://echo-ai.tech/blog/", title: "Блог", event_date: "2026-12-09T00:00:00+03:00", event: "APPEARED_IN_SEARCH", reason: null },
        ],
      }),
      links_samples: ok({
        rows: [
          { source_url: "https://catalog.example/companies/echo-ai", destination_url: "https://echo-ai.tech/", discovery_date: "2026-12-14T00:00:00" },
          { source_url: "https://media.example/obzor-servisov-prodvizheniya-dlya-malogo-biznesa", destination_url: "https://echo-ai.tech/blog/", discovery_date: "2026-12-11T00:00:00" },
        ],
        domains: { total_domains: 2, top: [{ domain: "catalog.example", links: 1 }, { domain: "media.example", links: 1 }] },
      }),
      links_history: ok({ points: [{ date: "2026-12-11", value: 3 }, { date: "2026-12-18", value: 5 }] }),
    },
  };
}

export const demoWebmasterDetails = (clientId: string): WebmasterDetails => normalizeWebmasterDetails(demoWebmasterRaw(clientId));
