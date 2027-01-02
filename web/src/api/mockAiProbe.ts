// Демо «Замера нейросетей»: сервер в демо включен, платных вопросов нет.
import { ApiRequestError, type AiPanelAdmin, type AiPanelDraft, type AiProbeState, type AiProbeSystem, type Api } from "./types";

type Methods = "getAiProbe" | "launchAiProbe" | "stopAiProbe" | "getAiPanel" | "startAiPanel" | "dropAiPanel" | "approveAiPanel" | "setAiPanelQuestion" | "addAiPanelQuestion" | "removeAiPanelQuestion" | "setAiPanelBrands";

const TOPICS = ["монтаж вентиляции", "вентиляция склада", "промышленная вентиляция"];
const GENERAL = ["Какие компании стоит рассмотреть по теме «{s}»?", "Как выбрать исполнителя по теме «{s}»?", "Кому лучше заказать «{s}»?", "Сколько обычно стоит «{s}» и от чего зависит цена?", "Какие признаки надежной компании по теме «{s}»?"];

function template(name: string, host: string, version: number): AiPanelDraft {
  const general = TOPICS.flatMap((s) => GENERAL.map((t) => t.replace("{s}", s)));
  return {
    version, brands: [name], domains: [host], competitors: [], problems: [], warnings: [],
    questions: [
      ...general.map((text, i) => ({ key: `g${i + 1}`, kind: "general" as const, text })),
      { key: "b1", kind: "branded", text: `Что известно о компании «${name}»?` },
      { key: "b2", kind: "branded", text: `Что известно о сайте ${host}?` },
    ],
  };
}

export function demoAiProbeApi(guard: () => void, wait: () => Promise<unknown>): Pick<Api, Methods> {
  const system = (s: string, title: string, kind: AiProbeSystem["kind"], key: AiProbeSystem["key"], key_url: string, key_model: string, client_kop: number): AiProbeSystem =>
    ({ system: s, title, kind, key, key_url, key_model, client_kop, chosen: false });
  const state = {
    launched: false, per_month: 1 as 1 | 2, limit_kop: 0,
    systems: [
      system("alice", "Алиса AI", "search", "ok", "https://searchapi.api.cloud.yandex.net/v2", "идентификатор каталога Yandex Cloud", 11_684),
      system("perplexity", "Perplexity", "search", "ok", "https://routerai.ru/api/v1", "perplexity/sonar", 9_108),
      system("gigachat", "ГигаЧат", "model", "missing", "https://foundation-models.api.cloud.ru/v1", "GigaChat/GigaChat-3-Pro", 713),
    ],
  };
  const clients = [
    { id: "c1", name: "Echo AI (демо)", site: "https://echo-ai.example", panel: { approved: template("Echo AI", "echo-ai.example", 1), draft: null } as AiPanelAdmin },
    { id: "c2", name: "ВентПром (демо)", site: "https://ventprom.example", panel: { approved: null, draft: null } as AiPanelAdmin },
  ];
  const find = (id: string) => {
    const c = clients.find((x) => x.id === id);
    if (!c) throw new ApiRequestError("not_found", 404);
    return c;
  };
  const view = (): AiProbeState => {
    const count = clients.filter((c) => c.panel.approved).length;
    const need = state.systems.reduce((a, s) => a + (s.chosen ? s.client_kop : 0), 0) * state.per_month * count;
    return structuredClone({
      ...state, server_on: true, budget_short: state.launched && need > state.limit_kop, clients: count, client_cap_kop: 45_500, spent_kop: 0,
      client_list: clients.map((c) => ({ id: c.id, name: c.name, site: c.site, approved: !!c.panel.approved, draft: !!c.panel.draft, last_done: null })),
    });
  };
  const draftOf = (id: string): AiPanelDraft => {
    const d = find(id).panel.draft;
    if (!d) throw new ApiRequestError("no_draft", 404);
    return d;
  };
  const limit = (d: AiPanelDraft) => {
    d.problems = [...d.problems.filter((x) => x.code !== "many_questions"), ...(d.questions.length > 20 ? [{ code: "many_questions", key: null, keys: [], value: null }] : [])];
  };
  const run = async <T>(work: () => T): Promise<T> => {
    guard();
    await wait();
    return work();
  };
  const panel = (id: string, work: () => void = () => {}) => run(() => { work(); return structuredClone(find(id).panel); });
  return {
    getAiProbe: () => run(view),
    launchAiProbe: (input) => run(() => {
      if (input.systems.some((s) => state.systems.find((x) => x.system === s)?.key !== "ok")) throw new ApiRequestError("no_key", 409);
      const count = clients.filter((c) => c.panel.approved).length;
      const client = state.systems.filter((s) => input.systems.includes(s.system)).reduce((a, s) => a + s.client_kop, 0) * input.per_month;
      if (client * count !== input.month_kop) throw new ApiRequestError("changed", 409);
      state.systems.forEach((s) => { s.chosen = input.systems.includes(s.system); });
      state.per_month = input.per_month;
      state.limit_kop = input.month_kop;
      state.launched = true;
      return view();
    }),
    stopAiProbe: () => run(() => { state.launched = false; return view(); }),
    getAiPanel: (id) => panel(id),
    startAiPanel: (id) => panel(id, () => {
      const c = find(id);
      if (c.panel.draft) throw new ApiRequestError("draft_exists", 409);
      c.panel.draft = c.panel.approved ? { ...structuredClone(c.panel.approved), version: c.panel.approved.version + 1 } : template("ВентПром", "ventprom.example", 1);
    }),
    dropAiPanel: (id) => panel(id, () => { draftOf(id); find(id).panel.draft = null; }),
    approveAiPanel: (id) => panel(id, () => { find(id).panel = { approved: draftOf(id), draft: null }; }),
    setAiPanelQuestion: (id, key, text) => panel(id, () => { draftOf(id).questions.forEach((q) => { if (q.key === key) q.text = text; }); }),
    addAiPanelQuestion: (id, text, kind) => panel(id, () => {
      const d = draftOf(id);
      const free = Array.from({ length: 99 }, (_, i) => `x${String(i + 1).padStart(2, "0")}`).find((k) => d.questions.every((q) => q.key !== k))!;
      if (text.length < 12) throw new ApiRequestError("bad_text_length", 422);
      d.questions.push({ key: free, kind, text });
      limit(d);
    }),
    removeAiPanelQuestion: (id, key) => panel(id, () => { const d = draftOf(id); d.questions = d.questions.filter((q) => q.key !== key); limit(d); }),
    setAiPanelBrands: (id, brands) => panel(id, () => { const d = draftOf(id); d.brands = brands; d.problems = brands.length ? [] : [{ code: "no_brand", key: null, keys: [], value: null }]; }),
  };
}
