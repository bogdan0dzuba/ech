import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { EmailNudge } from "./EmailNudge";

// Просьба привязать почту (решение 949): только когда почты нет и вход по почте включен; без обещаний рассылок.

const base: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true, yandex_email: "ivan@yandex.example" },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

function show(me: Me, email: boolean, at = "/") {
  const api = { me: vi.fn().mockResolvedValue(me), authMethods: vi.fn().mockResolvedValue({ yandex: true, email, password: false }) };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[at]}>
          <Ready>
            <p>экран</p>
            <EmailNudge />
          </Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("EmailNudge", () => {
  it("почты нет и вход по почте включен: короткая просьба со ссылкой на «Способы входа», без обещания отчетов", async () => {
    show(base, true);
    expect(await screen.findByText(/Привяжите почту: по ней можно будет войти без Яндекс ID/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Указать почту" }).getAttribute("href")).toBe("/settings#login-methods");
    expect(screen.queryByText(/отчет/)).toBeNull();
  });

  it("вход по почте выключен: просьбы нет (кнопки «Привязать почту» тоже нет)", async () => {
    const api = show(base, false);
    await screen.findByText("экран");
    await vi.waitFor(() => expect(api.authMethods).toHaveBeenCalled());
    expect(screen.queryByText(/Привяжите почту/)).toBeNull();
  });

  it("сотруднику о его почте напоминают «Настройки», а не каждый сайт", async () => {
    show({ ...base, platform_role: "admin" }, true, "/settings");
    expect(await screen.findByText(/Привяжите почту/)).toBeTruthy();
    cleanup();
    const api = show({ ...base, platform_role: "admin" }, true, "/overview");
    await screen.findByText("экран");
    expect(api.authMethods).not.toHaveBeenCalled();
    expect(screen.queryByText(/Привяжите почту/)).toBeNull();
  });

  it("почта уже есть: просьбы нет", async () => {
    show({ ...base, user: { ...base.user, email: "ivan@example.test" } }, true);
    await screen.findByText("экран");
    expect(screen.queryByText(/Привяжите почту/)).toBeNull();
  });
});
