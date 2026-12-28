// Разбор ответов админки «Замер нейросетей» (Issue #662). По этим числам человек соглашается на расход, поэтому сумма,
// которую не удалось прочитать, это сбой ответа, а не ноль.
import { money } from "./ledger";
import { ApiRequestError, type AiPanelAdmin, type AiPanelDraft, type AiPanelIssue, type AiProbeState } from "./types";

type Obj = Record<string, unknown>;
const bad = () => new ApiRequestError("bad_response", 502);
const isObj = (v: unknown): v is Obj => !!v && typeof v === "object" && !Array.isArray(v);
const obj = (v: unknown): Obj => {
  if (!isObj(v)) throw bad();
  return v;
};
const objs = (v: unknown): Obj[] => {
  if (!Array.isArray(v)) throw bad();
  return v.map(obj);
};
const text = (v: unknown): string => {
  if (typeof v !== "string" || !v) throw bad();
  return v;
};
const sum = (v: unknown): number => {
  const n = money(v);
  if (n < 0) throw bad();
  return n;
};
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);
const textOrNull = (v: unknown): string | null => (typeof v === "string" && v ? v : null);

export function normalizeAiProbe(raw: unknown): AiProbeState {
  const r = obj(raw);
  if (r.per_month !== 1 && r.per_month !== 2) throw bad();
  return {
    server_on: r.mode === "live",
    launched: r.launched === true,
    per_month: r.per_month,
    budget_short: r.budget_short === true,
    clients: sum(r.clients),
    client_cap_kop: sum(r.client_month_cap_kop),
    limit_kop: sum(obj(r.effective).total_month),
    spent_kop: sum(obj(obj(r.spent).live).month_kop),
    systems: objs(r.systems).map((s) => ({
      system: text(s.system),
      title: text(s.title),
      kind: s.kind === "model" ? "model" : "search",
      key: s.key === "ok" || s.key === "failed" ? s.key : "missing",
      key_url: text(s.key_url),
      key_model: text(s.key_model),
      chosen: s.chosen === true,
      client_kop: sum(s.client_kop),
    })),
    client_list: objs(r.client_list).map((c) => ({
      id: text(c.id),
      name: textOrNull(c.name) ?? "Без названия",
      site: textOrNull(c.site) ?? "",
      approved: c.approved === true,
      draft: c.draft === true,
      last_done: textOrNull(c.last_done),
    })),
  };
}

const issues = (v: unknown): AiPanelIssue[] =>
  (Array.isArray(v) ? v.filter(isObj) : []).map((p) => ({ code: text(p.code), key: textOrNull(p.key), keys: strings(p.keys), value: textOrNull(p.value) }));

function panel(raw: unknown): AiPanelDraft | null {
  if (raw === null) return null;
  const r = obj(raw);
  return {
    version: sum(r.version),
    questions: objs(r.questions).map((q) => ({ key: text(q.key), kind: q.kind === "branded" ? "branded" : "general", text: text(q.text) })),
    brands: strings(r.brands),
    domains: strings(r.domains),
    // уходят обратно при сохранении названий: потерянная запись стерла бы конкурента
    competitors: objs(r.competitors).map((c) => ({ label: text(c.label), names: strings(c.names), domains: strings(c.domains) })),
    problems: issues(r.problems),
    warnings: issues(r.warnings),
  };
}

export function normalizeAiPanel(raw: unknown): AiPanelAdmin {
  const r = obj(raw);
  return { approved: panel(r.approved), draft: panel(r.draft) };
}
