import { render, screen } from "@testing-library/react";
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

async function show(who: Me, path = "/admin/settings") {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue(who), listTariffs: vi.fn().mockResolvedValue([]), getReceipts: vi.fn(() => new Promise(() => {})) } as unknown as Api}>
      <SessionProvider><MemoryRouter initialEntries={[path]}><Routes>
        <Route element={<RequireAuth />}><Route path="admin/*" element={<AdminApp />} /></Route>
      </Routes></MemoryRouter></SessionProvider>
    </ApiProvider>,
  );
  return (await screen.findAllByRole("link")).map((x) => [x.textContent, x.getAttribute("href")]);
}

describe("«Настройки» управления (Issue #1671)", () => {
  it("владелец: аккаунт и вся система, без того, что стоит в «Финансах»", async () => {
    expect(await show(me("super_admin", []))).toEqual([
      ["Защита входа", "/admin/security"], ["Уведомления", "/notifications"],
      ["Ключи и боты", "/admin/ai-keys"], ["Журнал действий", "/admin/audit"],
      ["Банк", "/admin/telegram-bot#bank"], ["Регистрация", "/admin/team#registration"],
    ]);
  });

  it("менеджер: тарифы и поступления, системы нет", async () => {
    const links = await show(me("admin", ["clients", "tariffs", "receipts"]));
    expect(links.map((x) => x[0])).toEqual(["Защита входа", "Уведомления", "Тарифы", "Поступления без клиента"]);
    expect(screen.queryByRole("heading", { name: "Система" })).toBeNull();
  });

  it("поступления без «Клиентов» стоят в меню, здесь их не повторяем", async () => {
    expect((await show(me("admin", ["receipts"]))).map((x) => x[0])).toEqual(["Защита входа", "Уведомления"]);
  });

  it("«Банк» и «Регистрация» только у суперадмина; без сайта нет «Уведомлений»", async () => {
    expect((await show(me("admin", ["finance", "ai_keys", "audit", "tariffs"], ""))).map((x) => x[0])).toEqual(["Защита входа", "Ключи и боты", "Журнал действий"]);
  });

  it.each([
    [["clients", "tariffs"], "/admin/finance/tariffs", "← Настройки", "/admin/settings"],
    [["clients", "receipts"], "/admin/finance/receipts", "← Клиенты", "/admin/clients"],
  ])("%s: с %s есть путь назад", async (sections, path, label, to) => {
    expect((await show(me("admin", sections), path))[0]).toEqual([label, to]);
  });
});
