import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { RequireAuth, SessionProvider } from "../auth/session";
import AdminApp from "./AdminApp";

const me = (role: Me["platform_role"], sections: string[], client = "c"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: client, name: "К", slug: "k" },
  platform_role: role, membership_role: "owner", admin_sections: sections, connections: [], site: null,
});

function draw(who: Me, path: string, more: Record<string, unknown> = {}) {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue(who), listTariffs: vi.fn().mockResolvedValue([]), getReceipts: vi.fn(() => new Promise(() => {})), ...more } as unknown as Api}>
      <SessionProvider><MemoryRouter initialEntries={[path]}><Routes>
        <Route element={<RequireAuth />}><Route path="admin/*" element={<AdminApp />} /></Route>
      </Routes></MemoryRouter></SessionProvider>
    </ApiProvider>,
  );
}

async function show(who: Me, path = "/admin/settings", more: Record<string, unknown> = {}) {
  draw(who, path, more);
  return (await screen.findAllByRole("link")).map((x) => [x.textContent, x.getAttribute("href")]);
}

describe("«Настройки» управления (Issue #1671)", () => {
  it("владелец: аккаунт и вся система, без того, что стоит в «Финансах»", async () => {
    expect(await show(me("super_admin", []))).toEqual([
      ["Мой аккаунт", "/account"], ["Защита входа", "/admin/security"], ["Уведомления", "/notifications"],
      ["Состояние движка", "/admin/engine"], ["Ключи и боты", "/admin/ai-keys"], ["Замер нейросетей", "/admin/ai-probe"], ["Журнал действий", "/admin/audit"],
      ["Банк", "/admin/telegram-bot#bank"], ["Регистрация", "/admin/team#registration"],
    ]);
  });

  it("менеджер: тарифы и поступления, системы нет", async () => {
    const links = await show(me("admin", ["clients", "tariffs", "receipts"]));
    expect(links.map((x) => x[0])).toEqual(["Мой аккаунт", "Защита входа", "Уведомления", "Тарифы", "Поступления без клиента"]);
    expect(screen.queryByRole("heading", { name: "Система" })).toBeNull();
  });

  it("поступления без «Клиентов» стоят в меню, здесь их не повторяем", async () => {
    expect((await show(me("admin", ["receipts"]))).map((x) => x[0])).toEqual(["Мой аккаунт", "Защита входа", "Уведомления"]);
  });

  it("«Банк» и «Регистрация» только у суперадмина; без сайта нет «Уведомлений»", async () => {
    expect((await show(me("admin", ["finance", "ai_keys", "audit", "tariffs"], ""))).map((x) => x[0])).toEqual(["Мой аккаунт", "Защита входа", "Ключи и боты", "Журнал действий"]);
  });

  it.each([
    [["clients", "tariffs"], "/admin/finance/tariffs", "← Настройки", "/admin/settings"],
    [["clients", "receipts"], "/admin/finance/receipts", "← Клиенты", "/admin/clients"],
  ])("%s: с %s есть путь назад", async (sections, path, label, to) => {
    expect((await show(me("admin", sections), path))[0]).toEqual([label, to]);
  });

  it("«Продажи»: заявки и аудит ссылаются друг на друга, только если открыты оба", async () => {
    const audit = { listAuditLeads: vi.fn(() => new Promise(() => {})), getSales: vi.fn(() => new Promise(() => {})) };
    expect(await show(me("admin", ["clients", "leads"]), "/admin/leads", audit)).toContainEqual(["Аудит для продаж", "/admin/site-audit"]);
    cleanup();
    expect((await show(me("admin", ["clients", "leads"]), "/admin/site-audit", audit))[0]).toEqual(["← Продажи", "/admin/leads"]);
    cleanup();
    draw(me("admin", ["leads"]), "/admin/leads", audit);
    expect(await screen.findByRole("heading", { level: 1, name: "Продажи" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Аудит для продаж" })).toBeNull();
    cleanup();
    draw(me("admin", ["clients"]), "/admin/site-audit", audit);
    expect(await screen.findByRole("heading", { level: 1, name: "Аудит для продаж" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "← Продажи" })).toBeNull();
  });

  it("«В заявки» у готового отчета видит только тот, кому открыты «Продажи»", async () => {
    const report = { id: "r", domain: "shop.example", status: "done", site_status: "ok", by: null, created_at: "2026-12-24T15:00:00Z", checked_at: null, pages_checked: null, pages_total: null, error: null, pdf: true };
    const audit = { listSiteAudits: vi.fn().mockResolvedValue([report]) };
    draw(me("admin", ["clients"]), "/admin/site-audit", audit);
    await screen.findByRole("button", { name: "Скачать PDF: shop.example" });
    expect(screen.queryByRole("link", { name: "В заявки: shop.example" })).toBeNull();
    cleanup();
    draw(me("admin", ["clients", "leads"]), "/admin/site-audit", audit);
    expect((await screen.findByRole("link", { name: "В заявки: shop.example" })).getAttribute("href")).toBe("/admin/leads?add=shop.example");
  });
});
