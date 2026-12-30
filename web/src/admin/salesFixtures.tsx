// Данные и открытие экрана для тестов «Продаж».
import { fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, Link, Outlet, RouterProvider } from "react-router-dom";
import { vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type AuditLead, type AuditLeadPage } from "../api/types";
import Sales from "./Sales";
import type { ActiveSales, SaleDetail, SaleEvent } from "./salesTypes";

export const leadAt = "2026-12-10T12:20:00.123456+03:00";
export const lead = (id: string, over: Partial<AuditLead> = {}): AuditLead => ({
  id, domain: `${id}.example`, lead_at: leadAt, expires_at: new Date(Date.now() + 86_400_000).toISOString(), status: "in_work",
  contact_kind: "phone", contact_masked: "+7********00", contact_readable: true, consent_version: "2026-12-10",
  report_status: "done", site_status: "ok", can_recheck: false, checked_at: "2026-12-10T09:15:00Z", claimed: false, page: null, test: false, mail: null, ...over,
});
export const event = (over: Partial<SaleEvent> = {}): SaleEvent => ({
  revision: "12", kind: "plan", at: "2026-12-10T10:00:00Z", actor_id: "me", owner_id: "me", next_on: null, step: null,
  result: null, reason: null, source: null, ...over,
});
export const page = (items: AuditLead[], over: Partial<AuditLeadPage> = {}): AuditLeadPage => ({
  items, next_before: null, retention_days: 365, revoke_working_days: 10,
  counts: { new: 0, in_work: items.length, done: 0, total: items.length }, ...over,
});
export const names = { me: "Дарина", second: "Кирилл" };
export const index = (items: AuditLead[], over: Partial<ActiveSales> = {}): ActiveSales => ({
  enabled: true, me: "me", staff: ["me", "second"], names, today: "2026-12-12", summaries: {}, notes: {}, page: page(items), ...over,
});
export const detail = (over: Partial<SaleDetail> = {}): SaleDetail => ({
  lead_at: leadAt, status: "in_work", events: [event()], notes: [], staff: ["me", "second"], names, can_link: false, ...over,
});
export const changed = (code: string, status = 409) => new ApiRequestError(code, status);

export function open(api: Partial<Api>, path = "/admin/leads") {
  const router = createMemoryRouter([{
    element: <><Link to="/admin/clients">Меню: клиенты</Link><Outlet /></>,
    children: [{ path: "/admin/leads", element: <Sales siteAudit /> }, { path: "*", element: <p>Другой экран</p> }],
  }], { initialEntries: [path] });
  render(<ApiProvider api={api as Api}><RouterProvider router={router} /></ApiProvider>);
  return router;
}
/** Открытая карточка одной заявки. */
export async function openCard(api: Partial<Api>, item = lead("a"), over: Partial<ActiveSales> = {}) {
  const getSales = api.getSales ?? vi.fn().mockResolvedValue(index([item], over));
  const all = { getSale: vi.fn().mockResolvedValue(detail()), ...api, getSales };
  const router = open(all);
  fireEvent.click(await screen.findByRole("button", { name: item.domain }));
  await screen.findByRole("heading", { level: 1, name: item.domain });
  return { router, getSales: getSales as ReturnType<typeof vi.fn> };
}
export const button = (name: string | RegExp) => screen.getByRole("button", { name }) as HTMLButtonElement;
export const field = (name: string) => screen.getByLabelText(name) as HTMLInputElement;
export const type = (name: string, value: string) => fireEvent.change(field(name), { target: { value } });
