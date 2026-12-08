import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api } from "../api/types";
import { SessionProvider } from "../auth/session";
import Login from "./Login";

const api = { me: vi.fn().mockResolvedValue(null), startLogin: () => Promise.resolve("https://oauth.yandex.ru/authorize?x=1") } as unknown as Api;
const assign = vi.fn();

async function setup(path = "/login") {
  render(
    <ApiProvider api={api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Login />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Вход в кабинет" });
}

describe("экран входа", () => {
  beforeEach(() => {
    assign.mockReset();
    Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
  });

  it("без согласия на вход не переходит и говорит почему", async () => {
    await setup();
    await userEvent.click(screen.getByRole("button", { name: "Войти через Яндекс ID" }));
    expect(assign).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("согласия");
  });

  it("с согласием просит адрес у сервера и переходит в Яндекс", async () => {
    await setup();
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "Войти через Яндекс ID" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.ru/authorize?x=1"));
  });

  it("показывает понятную ошибку по коду от сервера и не выдумывает ссылку на оферту", async () => {
    await setup("/login?auth_error=denied");
    expect(screen.getByRole("alert").textContent).toContain("не дали доступ");
    expect(screen.queryByText("оферту")).toBeNull();
  });

  it("незнакомый код показывается как есть", async () => {
    await setup("/login?auth_error=weird_code");
    expect(screen.getByRole("alert").textContent).toContain("weird_code");
  });
});
