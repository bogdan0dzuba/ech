import { describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeProject, normalizeStatementDaily } from "./client";
import { ApiRequestError } from "./types";

/** Проверяем HTTP-контракт на искусственных ответах, без сетевых вызовов. */
function transport(status = 200, body: unknown = { marker: "ответ" }) {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  const api = createHttpApi("https://example.test", fetcher as unknown as typeof fetch);
  const request = (index: number) => {
    const [url, init] = fetcher.mock.calls[index];
    return { url: String(url), method: init?.method, credentials: init?.credentials, body: init?.body === undefined ? undefined : JSON.parse(String(init.body)), headers: init?.headers };
  };
  return { api, fetcher, request };
}

describe("HTTP-контракт управления", () => {
  it("скрывает проект и показывает снова своим маршрутом", async () => {
    const { api, request } = transport(200, { hidden: true });
    await api.setClientHidden("c/1", true);
    await api.setClientHidden("c/1", false);
    expect([0, 1].map((i) => [request(i).method, request(i).url, request(i).body])).toEqual([true, false].map((hidden) => ["POST", "https://example.test/api/admin/clients/c%2F1/hidden", { hidden }]));
  });

  it("у участника принимает только паузу текущего проекта", () => {
    const row = { id: "p", name: "Сайт", role: "member", current: true, promotion: "paused" };
    expect(normalizeProject({ ...row, role: "owner", has_package: true })?.has_package).toBe(true);
    for (const extra of [{ has_package: true }, { role: "owner", has_package: "true" }, { role: "owner" }]) expect(normalizeProject({ ...row, ...extra })).not.toHaveProperty("has_package");
    expect(normalizeProject({ ...row, role: "member", team_shared: true, owner_name: "ai.elevetex" })?.owner_name).toBe("ai.elevetex");
    expect(normalizeProject({ ...row, owner_name: "ai.elevetex" })).not.toHaveProperty("owner_name");
    expect(normalizeProject({ ...row, test: true, internal: true })).toMatchObject({ test: true, internal: true });
    for (const key of ["test", "internal"]) expect(normalizeProject({ ...row, test: "true", internal: null })).not.toHaveProperty(key);
    expect(normalizeProject({ ...row, hidden: true })).toMatchObject({ hidden: true });
    expect(normalizeProject({ ...row, hidden: "true" })).not.toHaveProperty("hidden");
    expect(normalizeProject(row)?.promotion).toBe("paused");
    expect(normalizeProject({ ...row, current: false })?.promotion).toBeUndefined();
    expect(normalizeProject({ ...row, role: null })?.promotion).toBeUndefined();
    for (const promotion of ["scheduled", "awaiting_payment", "finishing", "completed", "enabled", "setup"]) {
      expect(normalizeProject({ ...row, promotion })?.promotion).toBeUndefined();
      expect(normalizeProject({ ...row, role: "owner", promotion })?.promotion).toBe(promotion);
    }
  });

  it("принимает только согласованный дневной ряд поступлений", () => {
    const rows = [{ date: "2026-12-01", amount_minor: 100 }, { date: "2026-12-04", amount_minor: 25 }];
    expect(normalizeStatementDaily(rows, 125, "2026-12-11")).toEqual(rows);
    expect(normalizeStatementDaily([], 0, "2026-12-11")).toEqual([]);
    for (const invalid of [
      [{ date: "2026-12-32", amount_minor: 125 }],
      [{ date: "2026-02-30", amount_minor: 125 }],
      [{ date: "2026-12-12", amount_minor: 125 }],
      [{ date: "2026-11-01", amount_minor: 125 }],
      [{ date: "2026-12-01", amount_minor: 125.5 }],
      [{ date: "2026-12-01", amount_minor: -125 }],
      [...rows].reverse(),
      [rows[0], rows[0]],
    ]) expect(normalizeStatementDaily(invalid, 125, "2026-12-11")).toBeNull();
    expect(normalizeStatementDaily(rows, 126, "2026-12-11")).toBeNull();
    expect(normalizeStatementDaily(undefined, 0)).toBeNull();
  });

  it("отклоняет повтор дня даже при совпадающей сумме", () => {
    const row = { date: "2026-12-01", amount_minor: 50 };
    expect(normalizeStatementDaily([row, { ...row }], 100, "2026-12-11")).toBeNull();
    expect(normalizeStatementDaily([row, { ...row, date: "2026-12-02" }], 100, "2026-12-11")).toHaveLength(2);
  });

  it("отклоняет нарушенный порядок и отрицательные дни даже при совпадающем итоге", () => {
    const today = "2026-12-11";
    const first = { date: "2026-12-01", amount_minor: 100 };
    const second = { date: "2026-12-04", amount_minor: 25 };
    expect(normalizeStatementDaily([first, second], 125, today)).toEqual([first, second]);
    expect(normalizeStatementDaily([second, first], 125, today)).toBeNull();
    expect(normalizeStatementDaily([first, { ...second, amount_minor: -25 }], 75, today)).toBeNull();
    expect(normalizeStatementDaily([{ ...first, amount_minor: -100 }, second], -75, today)).toBeNull();
  });

  it("различает нули и неполные данные при чтении показателей", async () => {
    const missing = transport(200, { items: [], counts: {} }).api;
    expect((await missing.listAuditLeads()).counts_incomplete).toBe(true);
    expect((await missing.listAttention()).counts_incomplete).toBe(true);
    const complete = transport(200, { items: [], exhausted: [], counts: { new: 0, in_work: 0, done: 0, total: 0,
      unknown: 0, unknown_needs_human: 0, failed: 0, awaiting_needs_human: 0, revision_requested: 0, rejected: 0, blog_files: 0, formats: 0 } }).api;
    expect((await complete.listAuditLeads()).counts_incomplete).toBeUndefined();
    expect((await complete.listAttention()).counts_incomplete).toBeUndefined();
  });

  it("запрашивает точный вариант PDF и отклоняет подмену файлом другого типа", async () => {
    const { api, request, fetcher } = transport();
    await expect(api.getAuditPdf("a/b", "full")).rejects.toMatchObject({ code: "bad_response" });
    expect(request(0)).toMatchObject({ url: "https://example.test/api/audit/reports/a%2Fb/pdf?scope=full", credentials: "include" });
    fetcher.mockResolvedValueOnce(new Response("%PDF", { headers: { "content-type": "application/pdf" } }));
    expect((await api.getAuditPdf("a/b", "preview")).size).toBe(4);
    expect(request(1).url).toContain("/pdf?scope=preview");
    await expect(transport(409, { error: "report_locked" }).api.getAuditPdf("a", "full")).rejects.toMatchObject({ code: "report_locked" });
  });

  it("подготовка нового домена, выдача доступа и отмена работают с исходным проектом", async () => {
    const { api, request } = transport();
    const urls = { expected_url: "https://old.example/", url: "https://new.example/", confirmed: true as const };
    const prepare = { ...urls, reason: "relocation" as const };
    const target = { ...urls, project_id: "new" };
    await api.getDomainMove("old/1");
    await api.prepareDomainMove("old/1", prepare);
    await api.activateDomainMove("old/1", target);
    await api.cancelDomainMove("old/1", target);
    const url = "https://example.test/api/admin/clients/old%2F1/domain-move";
    expect(request(0)).toMatchObject({ method: "GET", url });
    expect(request(1)).toMatchObject({ method: "POST", url, body: prepare });
    expect(request(2)).toMatchObject({ method: "POST", url: url + "/activate", body: target });
    expect(request(3)).toMatchObject({ method: "POST", url: url + "/cancel", body: target });
  });

  it("организации: чтение, создание и назначение с проверкой версии", async () => {
    const { api, request, fetcher } = transport();
    expect(await api.listOrganizations()).toEqual({ marker: "ответ" });
    await api.createOrganization("Пример");
    const assignment = { organization_id: "org-2", expected_link_id: "old-1", confirmed: true };
    await api.setOrganization("project/1", assignment);
    const rename = { label: "Маяк", expected_version: "v1" };
    await api.renameOrganization("org/1", rename);
    expect(fetcher).toHaveBeenCalledTimes(4);
    expect(request(3)).toMatchObject({ url: "https://example.test/api/admin/finance/organizations/org%2F1", method: "PUT", body: rename });
    expect(request(0)).toMatchObject({ url: "https://example.test/api/admin/finance/organizations", method: "GET", credentials: "include" });
    expect(request(1)).toMatchObject({ url: "https://example.test/api/admin/finance/organizations", method: "POST", body: { label: "Пример" }, credentials: "include", headers: { "Content-Type": "application/json" } });
    expect(request(2)).toMatchObject({ url: "https://example.test/api/admin/finance/organizations/projects/project%2F1", method: "PUT", body: assignment });
  });

  it("прибыльность и расходы: период, распределение, тело и отмена записи", async () => {
    const { api, request } = transport();
    const cost = { client_id: "site-1", fin_transaction_id: null, operation_key: "operation-1", kind: "generation" as const, occurred_on: "2026-12-01", amount_minor: 1200, model_name: null, tokens_in: null, tokens_out: null };
    await api.getProfitability("2026-12", false);
    await api.getProfitability("2026-12", true);
    await api.recordSiteCost(cost);
    await api.voidSiteCost("cost/1");
    expect(request(0)).toMatchObject({ url: "https://example.test/api/admin/finance/profitability?month=2026-12&by_articles=false", method: "GET" });
    expect(request(1).url).toBe("https://example.test/api/admin/finance/profitability?month=2026-12&by_articles=true");
    expect(request(2)).toMatchObject({ url: "https://example.test/api/admin/finance/costs", method: "POST", body: cost });
    expect(request(3)).toMatchObject({ url: "https://example.test/api/admin/finance/costs/cost%2F1/void", method: "POST", body: {} });
  });

  it("список и изменение заявки: фильтры, экранирование и версия", async () => {
    const { api, request } = transport();
    const event = { kind: "contact" as const, expected_lead_at: "stamp", revision: "rev-1", owner_id: "owner-1", next_on: "2026-12-20", step: "Позвонить", result: "callback" as const, reason: null };
    await api.getSales({ status: "in_work", owner: "a/b", due: "overdue", result: "callback", before: "cursor+1" });
    await api.getSales();
    await api.getSale("lead/1");
    await api.recordSale("lead/1", event);
    await api.recordSale("lead/1", { kind: "link", expected_lead_at: "stamp", revision: "rev-2", project_id: "project-1" });
    const url = new URL(request(0).url);
    expect(url.pathname).toBe("/api/admin/sales");
    expect(Object.fromEntries(url.searchParams)).toEqual({ status: "in_work", owner: "a/b", due: "overdue", result: "callback", before: "cursor+1" });
    expect(request(1)).toMatchObject({ url: "https://example.test/api/admin/sales", method: "GET" });
    expect(request(2)).toMatchObject({ url: "https://example.test/api/admin/sales/lead%2F1", method: "GET" });
    expect(request(3)).toMatchObject({ url: "https://example.test/api/admin/sales/lead%2F1", method: "POST", body: event });
    expect(request(4)).toMatchObject({ url: "https://example.test/api/admin/sales/lead%2F1", method: "POST", body: { kind: "link", expected_lead_at: "stamp", revision: "rev-2", project_id: "project-1" } });
  });

  it("заявка вручную, повторная проверка и заметки: свой адрес у каждого действия, время заявки в теле", async () => {
    const { api, request } = transport();
    const input = { site: "a.ru", contact_kind: "phone" as const, contact: "+79990000000", source: "call" as const, asked: true as const };
    await expect(api.addLead(input)).rejects.toMatchObject({ code: "bad_response" }); // ответ без номера заявки за успех не считаем
    await expect(api.recheckLead("lead/1", "stamp")).rejects.toMatchObject({ code: "bad_response" });
    await api.saveSaleNote("lead/1", "stamp", "Текст");
    await api.saveSaleNote("lead/1", "stamp", "Другой", "note/2");
    await api.saveSaleNote("lead/1", "stamp", null, "note/2");
    await expect(api.saveSaleNote("lead/1", "stamp", null)).rejects.toMatchObject({ code: "note_not_found" }); // без номера запрос не уходит
    const base = "https://example.test/api/admin/sales";
    expect(request(0)).toMatchObject({ url: base, method: "POST", body: input });
    expect(request(1)).toMatchObject({ url: `${base}/lead%2F1/recheck`, method: "POST", body: { expected_lead_at: "stamp" } });
    expect(request(2)).toMatchObject({ url: `${base}/lead%2F1/notes`, method: "POST", body: { expected_lead_at: "stamp", text: "Текст" } });
    expect(request(3)).toMatchObject({ url: `${base}/lead%2F1/notes/note%2F2`, method: "PUT", body: { expected_lead_at: "stamp", text: "Другой" } });
    expect(request(4)).toMatchObject({ url: `${base}/lead%2F1/notes/note%2F2/delete`, method: "POST", body: { expected_lead_at: "stamp" } });
  });

  it("предложения и атрибуция: отдельные адреса и контроль версии", async () => {
    const { api, request } = transport();
    const content = { package: "Тариф", prerequisites: "Бриф", validity: "10 дней", conclusion: "Вывод", terms: "Условия", duration: "Месяц", scope: "Работы", price: "По запросу", first_month_plan: "План" };
    const attribution = { payment_id: "payment-1", report_id: "report-1", expected_link: "link-1", expected_version: "version-1", reason: "correction" as const };
    await api.listAuditProposals("lead/1");
    await api.createAuditProposal("lead/1", content, "stamp");
    await api.approveAuditProposal("lead/1", "proposal/1");
    await api.listLeadAttribution();
    await api.assignLeadCredit(attribution);
    expect(request(0)).toMatchObject({ url: "https://example.test/api/admin/audit-leads/lead%2F1/proposals", method: "GET" });
    expect(request(1)).toMatchObject({ url: "https://example.test/api/admin/audit-leads/lead%2F1/proposals", method: "POST", body: { ...content, expected_lead_at: "stamp" } });
    expect(request(2)).toMatchObject({ url: "https://example.test/api/admin/audit-leads/lead%2F1/proposals/proposal%2F1/approve", method: "POST" });
    expect(request(3)).toMatchObject({ url: "https://example.test/api/admin/finance/lead-credit", method: "GET" });
    expect(request(4)).toMatchObject({ url: "https://example.test/api/admin/finance/lead-credit", method: "POST", body: attribution });
  });

  it("ошибки запроса: отказ в доступе и устаревшая версия не превращаются в успех", async () => {
    const denied = transport(403, { error: "forbidden" });
    await expect(denied.api.getSales()).rejects.toMatchObject({ code: "forbidden", status: 403 });
    const stale = transport(409, { error: "version_conflict" });
    const result = stale.api.recordSale("lead-1", { kind: "unlink", expected_lead_at: "stamp", revision: "old" });
    await expect(result).rejects.toBeInstanceOf(ApiRequestError);
    await expect(result).rejects.toMatchObject({ code: "version_conflict", status: 409 });
    expect(stale.request(0).body).toEqual({ kind: "unlink", expected_lead_at: "stamp", revision: "old" });
  });

  it("недоступность сети возвращает ошибку, а не пустые данные", async () => {
    const fetcher = vi.fn(async () => { throw new TypeError("network"); });
    const api = createHttpApi("https://example.test", fetcher as unknown as typeof fetch);
    await expect(api.getProfitability("2026-12", false)).rejects.toMatchObject({ code: "network", status: 0 });
  });
});
