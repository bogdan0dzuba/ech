import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type PublishingState } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { PublishingCard } from "./PublishingCard";

const me = (role: "owner" | "member"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: null, email: "i@example.ru", yandex_linked: false },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: role,
  admin_sections: [],
  connections: [],
  site: null,
});
const base: PublishingState = { site: { url: "https://v.example", engine: "unknown" }, paused: null, limits: { site_per_day: 2, channel_per_day: 1 }, channels: [] };

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <PublishingCard /> : null;
}
function show(role: "owner" | "member", api: Partial<Api>) {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue(me(role)), ...api } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

describe("PublishingCard", () => {
  it("без публикаций пишет «Нет данных», а не ноль", async () => {
    show("owner", { getPublishing: vi.fn().mockResolvedValue(base) });
    expect(await screen.findByText(/Нет данных: публикаций еще не было/)).toBeTruthy();
    expect(screen.getByText("на сайт: 2, в каждый канал: 1")).toBeTruthy();
  });

  it("сайт указан, публикаций не было: значок говорит только о паузе и не обещает работу", async () => {
    show("owner", { getPublishing: vi.fn().mockResolvedValue(base) });
    const badge = await screen.findByText("Паузы нет");
    expect(badge.className).not.toMatch(/\bok\b/);
    expect(screen.queryByText("В работе")).toBeNull();
  });

  it("пауза требует причину и отправляет ее", async () => {
    const paused = { ...base, paused: { at: "2026-12-10T10:00:00Z", reason: "ремонт", by: "client" as const } };
    const pausePublishing = vi.fn().mockResolvedValue(paused);
    show("owner", { getPublishing: vi.fn().mockResolvedValue(base), pausePublishing });
    await userEvent.click(await screen.findByRole("button", { name: "Поставить на паузу" }));
    const go = screen.getAllByRole("button", { name: "Поставить на паузу" })[0];
    expect((go as HTMLButtonElement).disabled).toBe(true);
    await userEvent.type(screen.getByLabelText(/Причина/), "ремонт");
    await userEvent.click(screen.getByRole("button", { name: "Поставить на паузу" }));
    await waitFor(() => expect(pausePublishing).toHaveBeenCalledWith("ремонт"));
    expect((await screen.findByText("На паузе")).className).toMatch(/\bwarn\b/);
    expect(screen.getByRole("button", { name: "Снять паузу" })).toBeTruthy();
  });

  it("участник видит состояние, но не кнопки", async () => {
    show("member", { getPublishing: vi.fn().mockResolvedValue(base) });
    expect(await screen.findByText(/только владелец клиента/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /паузу/ })).toBeNull();
  });

  it("паузу админа клиент не снимает", async () => {
    const paused = { ...base, paused: { at: "2026-12-10T10:00:00Z", reason: "проверка", by: "admin" as const } };
    show("owner", { getPublishing: vi.fn().mockResolvedValue(paused) });
    expect(await screen.findByText(/Паузу поставил администратор/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Снять паузу" })).toBeNull();
  });

  it("ошибка загрузки показывается текстом", async () => {
    show("owner", { getPublishing: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(await screen.findByText(/Нет связи с сервером/)).toBeTruthy();
  });
});
