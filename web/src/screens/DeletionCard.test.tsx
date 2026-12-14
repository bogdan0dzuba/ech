import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type DeletionState, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { DeletionCard } from "./DeletionCard";
import { canRequestAgain, isConfirmWord } from "./deletion";

const owner: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const member: Me = { ...owner, membership_role: "member" };
const base = { response_working_days: 10, backup_retention_days: 56 };
const none: DeletionState = { request: null, ...base };
const filed: DeletionState = {
  request: { status: "new", created_at: "2026-12-14T09:00:00Z", due_on: "2026-12-28", decided_at: null, note: null, can_withdraw: true },
  ...base,
};

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <DeletionCard /> : null;
}

async function show(me: Me, over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    getDeletionRequest: vi.fn().mockResolvedValue(none),
    logout: vi.fn().mockResolvedValue(undefined),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Удаление данных" });
  return api;
}

describe("карточка удаления данных", () => {
  it("кнопка подачи доступна только после ввода слова и ничего не отправляет раньше", async () => {
    const requestDeletion = vi.fn().mockResolvedValue(filed);
    await show(owner, { requestDeletion });
    await userEvent.click(await screen.findByRole("button", { name: "Запросить удаление данных" }));
    const send = screen.getByRole("button", { name: "Подать заявку" });
    expect(send.hasAttribute("disabled")).toBe(true);
    await userEvent.type(screen.getByLabelText("Слово подтверждения"), "да");
    expect(send.hasAttribute("disabled")).toBe(true);
    await userEvent.clear(screen.getByLabelText("Слово подтверждения"));
    await userEvent.type(screen.getByLabelText("Слово подтверждения"), " Удалить ");
    expect(requestDeletion).not.toHaveBeenCalled();
    await userEvent.click(send);
    await waitFor(() => expect(requestDeletion).toHaveBeenCalledWith(" Удалить "));
    await screen.findByText(/Заявка подана 14\.12\.2026\. Ответим до 28\.12\.2026/);
    expect(screen.getByText("На рассмотрении")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Запросить удаление данных" })).toBeNull();
  });

  it("отзыв заявки, пока ее не рассмотрели", async () => {
    const withdrawDeletion = vi.fn().mockResolvedValue({ request: { ...filed.request!, status: "withdrawn", can_withdraw: false }, ...base });
    await show(owner, { getDeletionRequest: vi.fn().mockResolvedValue(filed), withdrawDeletion });
    await userEvent.click(await screen.findByRole("button", { name: "Отозвать заявку" }));
    await waitFor(() => expect(withdrawDeletion).toHaveBeenCalledOnce());
    await screen.findByText("Заявка отозвана. Данные не менялись.");
    expect(screen.getByRole("button", { name: "Запросить удаление данных" })).toBeTruthy(); // подать снова можно
  });

  it("устаревший вход: понятный текст и кнопка «Выйти и войти заново»", async () => {
    const requestDeletion = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    const api = await show(owner, { requestDeletion });
    await userEvent.click(await screen.findByRole("button", { name: "Запросить удаление данных" }));
    await userEvent.type(screen.getByLabelText("Слово подтверждения"), "удалить");
    await userEvent.click(screen.getByRole("button", { name: "Подать заявку" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("войдите заново"));
    await userEvent.click(screen.getByRole("button", { name: "Выйти и войти заново" }));
    await waitFor(() => expect(api.logout).toHaveBeenCalledOnce());
  });

  it("одобренная заявка: данные пока на месте, отозвать нельзя, комментарий виден", async () => {
    const approved: DeletionState = {
      request: { status: "approved", created_at: "2026-12-14T09:00:00Z", due_on: "2026-12-28", decided_at: "2026-12-15T09:00:00Z", note: "личность подтверждена", can_withdraw: false },
      ...base,
    };
    await show(owner, { getDeletionRequest: vi.fn().mockResolvedValue(approved) });
    await screen.findByText(/Заявка одобрена 15\.12\.2026\. Комментарий: личность подтверждена\./);
    expect(screen.queryByRole("button", { name: "Отозвать заявку" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Запросить удаление данных" })).toBeNull();
  });

  it("отказ показывает причину и разрешает подать новую", async () => {
    const declined: DeletionState = {
      request: { status: "declined", created_at: "2026-12-14T09:00:00Z", due_on: "2026-12-28", decided_at: "2026-12-15T09:00:00Z", note: "Заявку подал не владелец", can_withdraw: false },
      ...base,
    };
    await show(owner, { getDeletionRequest: vi.fn().mockResolvedValue(declined) });
    await screen.findByText(/Причина: Заявку подал не владелец/);
    expect(screen.getByRole("button", { name: "Запросить удаление данных" })).toBeTruthy();
  });

  it("участник без роли владельца видит состояние, но без кнопок", async () => {
    await show(member, { getDeletionRequest: vi.fn().mockResolvedValue(filed) });
    await screen.findByText(/Заявка подана/);
    expect(screen.getByText(/подает и отзывает только владелец клиента/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Отозвать заявку" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Запросить удаление данных" })).toBeNull();
  });

  it("нет связи: ошибка по-русски, без кнопок подачи до загрузки состояния", async () => {
    await show(owner, { getDeletionRequest: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Нет связи"));
    expect(screen.queryByRole("button", { name: "Запросить удаление данных" })).toBeNull();
  });

  it("правила слова и повторной подачи", () => {
    expect(isConfirmWord("  УДАЛИТЬ ")).toBe(true);
    expect(isConfirmWord("удалить все")).toBe(false);
    expect(isConfirmWord("")).toBe(false);
    expect(canRequestAgain(null) && canRequestAgain("declined") && canRequestAgain("withdrawn")).toBe(true);
    expect(canRequestAgain("new") || canRequestAgain("approved") || canRequestAgain("done")).toBe(false);
  });
});
