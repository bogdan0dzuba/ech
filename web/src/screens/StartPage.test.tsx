import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { startPages } from "../startPage";
import { ToastHost } from "../ui/kit";
import { ADMIN_NAV, visibleAdminItems } from "./Layout";
import { StartPageRow } from "./StartPage";

const staff: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  projects: [{ id: "ours", name: "Echo AI", slug: "e", role: "team_viewer", team_shared: true, site_url: "https://echo-ai.tech", current: false }],
  platform_role: "admin", membership_role: "owner", admin_sections: ["clients", "receipts"], connections: [], site: null,
};

function Ready() {
  return useSession().state.status === "ready" ? <StartPageRow /> : null;
}
async function show(me: Me, api: Partial<Api> = {}) {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue(me), ...api } as unknown as Api}>
      <SessionProvider><MemoryRouter><Ready /></MemoryRouter><ToastHost /></SessionProvider>
    </ApiProvider>,
  );
}
const select = () => screen.findByRole("combobox", { name: "При входе открывать" });

describe("стартовая страница сотрудника (Issue #1671)", () => {
  it("на выбор только открытые страницы", async () => {
    await show(staff);
    expect(within(await select()).getAllByRole("option").map((x) => x.textContent)).toEqual(
      ["Обычная: Клиенты", "Обзор echo-ai.tech", "Клиенты", "Поступления", "Аудит для продаж"]);
  });

  it("совпадает с меню управления при любом наборе прав: лишнего не предлагает и ничего не теряет", () => {
    const sections = [...new Set(ADMIN_NAV.map((x) => x.section).filter((x): x is string => Boolean(x)))];
    for (let mask = 0; mask < 2 ** sections.length; mask++) {
      const me: Me = { ...staff, admin_sections: sections.filter((_, i) => mask & (1 << i)) };
      const menu = visibleAdminItems(me).filter((x) => x.section).map((x) => x.to).sort();
      const offered = startPages(me).map((x) => x.to).filter((to) => to.startsWith("/admin") && to !== "/admin/finance/view/account").sort();
      expect(offered, me.admin_sections.join()).toEqual(menu);
    }
    const boss: Me = { ...staff, platform_role: "super_admin", admin_sections: [] };
    expect(startPages(boss).map((x) => x.key)).toEqual(expect.arrayContaining(["team", "tests", "finance"]));
  });

  it("выбор сохраняется на сервере и виден после ответа; возврат к обычной шлет null", async () => {
    let page: string | null = null;
    const setStartPage = vi.fn().mockImplementation(async (x: string | null) => void (page = x));
    await show(staff, { me: vi.fn().mockImplementation(async () => ({ ...staff, start_page: page })), setStartPage });
    await userEvent.selectOptions(await select(), "Поступления");
    expect(setStartPage).toHaveBeenLastCalledWith("receipts");
    await waitFor(async () => expect(((await select()) as HTMLSelectElement).value).toBe("receipts"));
    expect(document.querySelector(".set-value")?.textContent).toBe("Поступления");
    await userEvent.selectOptions(await select(), "Обычная: Клиенты");
    expect(setStartPage).toHaveBeenLastCalledWith(null);
  });

  it("не сохранилось: сказано об этом, показан прежний выбор", async () => {
    await show({ ...staff, start_page: "receipts" }, { setStartPage: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    await userEvent.selectOptions(await select(), "Клиенты");
    expect(await screen.findByRole("status")).toBeTruthy();
    expect(((await select()) as HTMLSelectElement).value).toBe("receipts");
  });

  it("раздел закрыли: выбора больше нет; клиенту и в поддержке строки нет", async () => {
    await show({ ...staff, admin_sections: ["clients"], start_page: "receipts" });
    expect(((await select()) as HTMLSelectElement).value).toBe("");
    expect(startPages({ ...staff, platform_role: "client" })).toEqual([]);
    expect(startPages({ ...staff, support: { expires_at: "2030-01-01" } })).toEqual([]);
  });
});
