// «О компании» с автозаполнением с сайта (решение 935, docs/COMPANY-PROFILE.md, раздел 8.3): разбор ответов
// /api/company-profile. Нет данных остается null или пустым списком, не нулем; неизвестный статус не придумывается:
// элемент с непонятным статусом считается «нужно уточнить» (его не подтвердить молча), а непонятное состояние
// изучения «не запускали».
import {
  type AdminCompanyProfile,
  ApiRequestError,
  type CompanyAnalysisStatus,
  type CompanyChange,
  type CompanyConfirmResult,
  type CompanyConflictOption,
  type CompanyField,
  type CompanyItem,
  type CompanyItemOrigin,
  type CompanyItemStatus,
  type CompanyProfileState,
  type CompanyQuestion,
  type CompanySource,
} from "./types";

const bad = () => new ApiRequestError("bad_response", 502);
const obj = (raw: unknown): Record<string, unknown> => {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw bad();
  return raw as Record<string, unknown>;
};
const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
const str = (v: unknown): string => (typeof v === "string" ? v : "");
const strOrNull = (v: unknown): string | null => (typeof v === "string" && v !== "" ? v : null);
const int = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0);
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const strings = (v: unknown): string[] => list(v).filter((x): x is string => typeof x === "string");

const ANALYSIS: readonly CompanyAnalysisStatus[] = ["not_started", "queued", "running", "done", "partial", "unavailable", "skipped", "failed"];
const ITEM_STATUS: readonly CompanyItemStatus[] = ["found", "suggested", "confirmed", "needs_input"];
const ORIGIN: readonly CompanyItemOrigin[] = ["site", "system", "client", "brief"];

function conflict(v: unknown): CompanyConflictOption[] | null {
  if (!Array.isArray(v)) return null;
  const out = v.filter(isObj).map((o) => ({ text: str(o.text), page_title: strOrNull(o.page_title), quote: str(o.quote) }));
  return out.length ? out : null;
}

function item(o: Record<string, unknown>): CompanyItem {
  const status = ITEM_STATUS.find((s) => s === o.status) ?? "needs_input";
  const origin = ORIGIN.find((s) => s === o.origin) ?? "site";
  return {
    id: str(o.id),
    text: str(o.text),
    status,
    origin,
    sensitive: o.sensitive === true,
    sources: list(o.sources).filter(isObj).map((s) => ({ page_title: strOrNull(s.page_title) })),
    conflict: conflict(o.conflict),
    ...(typeof o.priority === "boolean" ? { priority: o.priority } : {}),
    ...(typeof o.reason === "string" && o.reason !== "" ? { reason: o.reason } : {}),
  };
}

function field(o: Record<string, unknown>): CompanyField {
  return {
    id: str(o.id),
    required: o.required === true,
    collapsed: o.collapsed === true,
    items: list(o.items).filter(isObj).map(item),
    empty_text: strOrNull(o.empty_text),
  };
}

function question(o: Record<string, unknown>): CompanyQuestion {
  return {
    id: str(o.id),
    ...(typeof o.field === "string" ? { field: o.field } : {}),
    text: str(o.text),
    options: list(o.options).filter(isObj).map((x) => ({
      id: str(x.id),
      label: str(x.label),
      preselected: x.preselected === true,
      ...(x.suggested === true ? { suggested: true } : {}),
    })),
    multiple: o.multiple === true,
    own: typeof o.own === "string" ? o.own : "",
  };
}

export function normalizeCompanyProfile(raw: unknown): CompanyProfileState {
  const r = obj(raw);
  const a = isObj(r.analysis) ? r.analysis : {};
  return {
    enabled: r.enabled === true,
    analysis: {
      status: ANALYSIS.find((s) => s === a.status) ?? "not_started",
      pages_read: int(a.pages_read),
      facts: int(a.facts),
      finished_at: strOrNull(a.finished_at),
      reason_text: strOrNull(a.reason_text),
    },
    fields: list(r.fields).filter(isObj).map(field),
    questions: list(r.questions).filter(isObj).map(question),
    changes_pending: int(r.changes_pending),
    version: int(r.version),
    saved_at: strOrNull(r.saved_at),
    confirmed_at: strOrNull(r.confirmed_at),
    needs_confirm: r.needs_confirm === true,
    unseen: strings(r.unseen),
    required_missing: strings(r.required_missing),
  };
}

export function normalizeCompanyChanges(raw: unknown): CompanyChange[] {
  const r = obj(raw);
  return list(r.changes).filter(isObj).map((o) => ({
    id: str(o.id),
    field: str(o.field),
    action: o.action === "replace" || o.action === "remove" ? o.action : "add",
    item_id: strOrNull(o.item_id),
    old_text: strOrNull(o.old_text),
    new_text: strOrNull(o.new_text),
    sources: list(o.sources).filter(isObj).map((s) => ({ page_title: strOrNull(s.page_title), quote: str(s.quote) })),
  }));
}

export function normalizeCompanySource(raw: unknown): CompanySource {
  const r = obj(raw);
  if (typeof r.page_url !== "string" || !/^https?:\/\//.test(r.page_url)) throw bad();
  return { page_url: r.page_url, page_title: strOrNull(r.page_title), quotes: strings(r.quotes), captured_at: str(r.captured_at) };
}

/** Id элементов из new_items: строки или объекты {field, id} (решение 967). Не больше 200 по 64 знака. */
export function itemIdList(v: unknown): string[] {
  return list(v)
    .map((x) => (typeof x === "string" ? x : isObj(x) && typeof x.id === "string" ? x.id : ""))
    .filter((x) => x && x.length <= 64)
    .slice(0, 200);
}

export function normalizeCompanyConfirm(raw: unknown): CompanyConfirmResult {
  const r = obj(raw);
  return {
    confirmed_at: str(r.confirmed_at),
    fields: strings(r.fields),
    left: strings(r.left),
    unseen: strings(r.unseen),
    new_items: itemIdList(r.new_items),
    ...(typeof r.version === "number" && Number.isInteger(r.version) ? { version: r.version } : {}),
  };
}

/** Раздел «О компании» карточки клиента в админке. Ответ сервера (решение 967): поля GET /api/company-profile плюс
 * admin {runs, facts, confirms, changes, brief_public}. Значения облачного брифа (brief_public) экран не повторяет. */
export function normalizeAdminCompanyProfile(raw: unknown): AdminCompanyProfile {
  const r = obj(raw);
  const a = isObj(r.admin) ? r.admin : {};
  const dropped: Record<string, number> | null = isObj(a.dropped) ? {} : null;
  if (dropped && isObj(a.dropped)) for (const [k, v] of Object.entries(a.dropped)) if (/^[a-z_]{1,40}$/.test(k)) dropped[k] = int(v);
  const changes = list(a.changes).filter((o) => isObj(o) && (o.status === undefined || o.status === "pending"));
  return {
    profile: normalizeCompanyProfile(r),
    runs: list(a.runs).filter(isObj).map((o) => ({
      status: ANALYSIS.find((s) => s === o.status) ?? "not_started",
      reason: strOrNull(o.reason),
      reason_text: strOrNull(o.reason_text),
      trigger: strOrNull(o.trigger),
      pages_read: int(o.pages_read),
      facts: int(o.facts),
      extractor_version: typeof o.extractor_version === "number"
        ? (Number.isSafeInteger(o.extractor_version) && o.extractor_version > 0 ? String(o.extractor_version) : null)
        : (typeof o.extractor_version === "string" && /^[1-9][0-9]*$/.test(o.extractor_version) ? o.extractor_version : null),
      started_at: strOrNull(o.started_at),
      finished_at: strOrNull(o.finished_at),
      host: strOrNull(o.host),
    })),
    dropped,
    confirms: list(a.confirms).filter(isObj).map((o) => ({
      confirmed_at: str(o.confirmed_at),
      fields: strings(o.fields),
      brief_sha_before: strOrNull(o.brief_sha_before),
      brief_sha_after: strOrNull(o.brief_sha_after),
    })),
    changes: normalizeCompanyChanges({ changes }),
    facts: list(a.facts).filter(isObj).slice(0, 500).map((o) => ({
      field: str(o.field),
      kind: str(o.kind),
      value: str(o.value),
      quotes: strings(o.quotes).slice(0, 3),
      page_path: str(o.page_path),
      page_title: strOrNull(o.page_title),
      rule: str(o.rule),
      sensitive: o.sensitive === true,
    })),
  };
}
