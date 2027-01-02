/** «Где появиться» в демо: у ВентПрома (c2) замер есть, у остальных его еще не было. Сервер не вызывается. */
import { normalizeAiPlaces, type AiPlaces } from "./aiInsights";

const run = (system: string) => ({ system, kind: "search", measured_on: "2026-12-30", status: "done" });
const site = (domain: string, cls: string, answers: number, urls: string[], competitor?: string) =>
  ({ domain, class: cls, answers, questions: answers, systems: [], examples: urls.map((url) => ({ url, answers: 1 })), ...(competitor ? { competitor } : {}) });

const NONE = {
  sources: { panel_version: null, runs: [], ok_answers: 0, by_class: { own: { domains: 0, answers: 0 } }, total_domains: 0, domains: [] },
  gaps: { items: [], competitors_listed: 0 },
};
const VENT = {
  sources: {
    panel_version: 1, runs: [run("alice"), run("perplexity")], ok_answers: 28, by_class: { own: { domains: 1, answers: 3 } }, total_domains: 9,
    domains: [
      site("yandex.ru/maps", "other", 9, ["https://yandex.ru/maps/org/klimat_mont/100/", "https://yandex.ru/maps/org/vozduh_plyus/200/"]),
      site("2gis.ru", "other", 7, ["https://2gis.ru/moscow/firm/100"]),
      site("vc.example", "other", 6, ["https://vc.example/services/100-luchshie-kompanii-po-ventilyacii", "https://vc.example/marketing/200-kak-vybrat-podryadchika", "https://vc.example/life/300-remont-sklada"]),
      site("klimat-mont.example", "competitor", 5, ["https://klimat-mont.example/ventilyaciya-sklada/", "https://klimat-mont.example/ceny/"], "Климат Монтаж"),
      site("dzen.ru", "other", 4, ["https://dzen.ru/a/demo-ventilyaciya-sklada"]),
      site("ventprom.example", "own", 3, ["https://ventprom.example/ventilyaciya-sklada/"]),
      site("otzovik.com", "other", 2, ["https://otzovik.com/reviews/demo/"]),
      site("xn----9sbemhjaazsfc0a6a3d5h.example", "other", 1, ["https://xn----9sbemhjaazsfc0a6a3d5h.example/%D0%BE%D0%B1%D0%B7%D0%BE%D1%80/"]),
      site("wikipedia.org", "other", 1, ["https://ru.wikipedia.org/wiki/%D0%92%D0%B5%D0%BD%D1%82%D0%B8%D0%BB%D1%8F%D1%86%D0%B8%D1%8F"]),
    ],
  },
  gaps: {
    competitors_listed: 2,
    items: [
      { question: "Кому лучше заказать «вентиляция склада»?", system: "alice", kind: "search", competitors: [{ label: "Климат Монтаж" }, { label: "Воздух Плюс" }] },
      { question: "Кому лучше заказать «вентиляция склада»?", system: "perplexity", kind: "search", competitors: [{ label: "Климат Монтаж" }] },
      { question: "Какие компании стоит рассмотреть по теме «монтаж вентиляции»?", system: "alice", kind: "search", competitors: [{ label: "Воздух Плюс" }] },
    ],
  },
};

const page = (path: string, title: string) => ({ url: `https://ventprom.example${path}`, title, noindex: false });
const NO_SERVICES = { source: "none", services: [], pages: "none", why: null, prices_on: null };
const VENT_SERVICES = {
  source: "brief", pages: "partial", why: "прочитано 40 из 52 адресов карты сайта и ссылок", prices_on: "2026-12-28",
  abroad: { since: "2026-12-26", last: "2026-12-29", days: 4, opened_on: "2026-12-28" },
  services: [
    { name: "Вентиляция склада", page: page("/ventilyaciya-sklada/", "Вентиляция склада под ключ"), price: { value: "Вентиляция склада: от 180 000 руб.", own: true, sure: true } },
    { name: "Монтаж вентиляции", page: page("/montazh/", "Монтаж вентиляции"), price: null },
    { name: "Обслуживание вентиляции", page: null, price: null },
    { name: "Проектирование вентиляции", page: page("/proekt/", "Проектирование вентиляции"), price: { value: "Проектирование вентиляции: от 25 000 руб.", own: false, sure: true } },
  ],
};

export function demoAiPlaces(clientId: string): AiPlaces {
  const [raw, services] = clientId === "c2" ? [VENT, VENT_SERVICES] : [NONE, NO_SERVICES];
  return normalizeAiPlaces(raw.sources, raw.gaps, services);
}
