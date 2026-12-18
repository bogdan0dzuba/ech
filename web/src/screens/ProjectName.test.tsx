import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { ProjectName } from "./ProjectName";

// Название проекта в «Настройках»: переименовывает только владелец, slug не меняется (решения 107, 949).

const base: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "Проект Иван", slug: "c-7d21e0aa" },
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

function show(me: Me, renameProject = vi.fn().mockResolvedValue({})) {
  const api = { me: vi.fn().mockResolvedValue(me), renameProject };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready>
            <dl>
              <ProjectName />
            </dl>
          </Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("ProjectName", () => {
  it("владелец переименовывает проект: уходит только название", async () => {
    const api = show(base);
    fireEvent.click(await screen.findByRole("button", { name: "Переименовать" }));
    fireEvent.change(screen.getByLabelText("Название проекта"), { target: { value: "  Echo AI " } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(api.renameProject).toHaveBeenCalledWith("c1", "Echo AI"));
  });

  it("ошибка сервера понятна, «Отмена» возвращает прежнее название", async () => {
    show(base, vi.fn().mockRejectedValue(new ApiRequestError("bad_name", 422)));
    fireEvent.click(await screen.findByRole("button", { name: "Переименовать" }));
    fireEvent.change(screen.getByLabelText("Название проекта"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/от 1 до 200 знаков, без служебных символов/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
    fireEvent.click(screen.getByRole("button", { name: "Переименовать" }));
    expect((screen.getByLabelText("Название проекта") as HTMLInputElement).value).toBe("Проект Иван");
  });

  it("участник: кнопки нет", async () => {
    show({ ...base, membership_role: "member" });
    expect(await screen.findByText("Проект Иван")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Переименовать" })).toBeNull();
  });

  it("режим поддержки: кнопки нет даже при роли владельца", async () => {
    show({ ...base, support: { expires_at: "2026-12-18T18:00:00Z" } });
    expect(await screen.findByText("Проект Иван")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Переименовать" })).toBeNull();
  });
});
