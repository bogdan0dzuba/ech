import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminDeletion, type AdminDeletionList, type Api } from "../api/types";
import { DeletionRequests } from "./DeletionRequests";

const row = (over: Partial<AdminDeletion> = {}): AdminDeletion => ({
  id: "d1", client_id: "c2", client_name: "ВентПром", status: "new", created_at: "2026-12-11T09:00:00Z", due_on: "2026-12-25", overdue: false, decided_at: null, note: null, client_ref: "c2", brief_copies: 0, ...over,
});
const list = (items: AdminDeletion[], can_decide = true): AdminDeletionList => ({
  can_decide,
  counts: { new: items.filter((i) => i.status === "new").length, approved: 0, done: 0, declined: 0, withdrawn: 0 },
  response_working_days: 10,
  items,
});

async function show(role: "super_admin" | "admin", over: Record<string, unknown> = {}) {
  const api = { listDeletionRequests: vi.fn().mockResolvedValue(list([row()], role === "super_admin")), ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <DeletionRequests />
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Заявки на удаление данных" });
  return api;
}

describe("заявки на удаление данных в админке", () => {
  it("копии брифа вне России видны в строке заявки, без копий отметки нет", async () => {
    await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([row({ brief_copies: 2 }), row({ id: "d2" })])) });
    expect(await screen.findByText("Копии брифа вне России: 2")).toBeTruthy();
    expect(screen.getAllByText(/Копии брифа вне России/)).toHaveLength(1);
  });

  it("журнал копий удаленного клиента открывается из строки заявки, отметка с подтверждением обновляет список", async () => {
    const entry = { id: "e1", sha: "abc123def456", schema_version: 1, fields: ["company" as const], recipient: "ech-content" as const, recipient_label: "ech-content", path: "content/c-2/brief-public.md", approved_at: null, exported_at: "2026-12-14T09:01:00Z", copy_deleted_at: null };
    const j = (deleted: boolean) => ({ can_mark: true, schema_version: 1, recipients: [], outstanding: deleted ? 0 : 1, items: [{ ...entry, copy_deleted_at: deleted ? "2026-12-15T10:00:00Z" : null }] });
    const listDeletionRequests = vi.fn().mockResolvedValueOnce(list([row({ client_id: null, client_name: null, brief_copies: 1 })])).mockResolvedValue(list([row({ client_id: null, client_name: null })]));
    const getBriefExportsByRef = vi.fn().mockResolvedValue(j(false));
    const markBriefCopyDeleted = vi.fn().mockResolvedValue(j(true));
    await show("super_admin", { listDeletionRequests, getBriefExportsByRef, markBriefCopyDeleted });
    await userEvent.click(screen.getByRole("button", { name: "Журнал копий" }));
    expect(getBriefExportsByRef).toHaveBeenCalledWith("c2");
    await userEvent.click(await screen.findByRole("button", { name: "Копия удалена" }));
    expect(markBriefCopyDeleted).not.toHaveBeenCalled(); // сначала подтверждение
    await userEvent.click(screen.getByRole("button", { name: "Да, удалена" }));
    await waitFor(() => expect(markBriefCopyDeleted).toHaveBeenCalledWith("e1"));
    expect(await screen.findByText(/не отмеченных удаленными: 0/)).toBeTruthy();
    await waitFor(() => expect(listDeletionRequests).toHaveBeenCalledTimes(2));
  });

  it("пустой список: «Заявок нет», не ноль и не пустая таблица", async () => {
    await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([])) });
    expect(screen.getByText("Заявок нет.")).toBeTruthy();
  });

  it("суперадмин одобряет заявку, список перечитывается; данные не трогаются", async () => {
    const decideDeletion = vi.fn().mockResolvedValue(row({ status: "approved" }));
    const api = await show("super_admin", { decideDeletion });
    expect(screen.getByText("ВентПром")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Одобрить" }));
    expect(decideDeletion).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Одобрить заявку" }));
    await waitFor(() => expect(decideDeletion).toHaveBeenCalledWith("d1", "approve", ""));
    await waitFor(() => expect(api.listDeletionRequests).toHaveBeenCalledTimes(2));
  });

  it("отказ без причины недоступен, с причиной уходит на сервер", async () => {
    const decideDeletion = vi.fn().mockResolvedValue(row({ status: "declined" }));
    await show("super_admin", { decideDeletion });
    await userEvent.click(screen.getByRole("button", { name: "Отклонить" }));
    const send = screen.getByRole("button", { name: "Отклонить заявку" });
    expect(send.hasAttribute("disabled")).toBe(true);
    await userEvent.type(screen.getByLabelText(/Причина отказа/), "Заявку подал не владелец");
    await userEvent.click(send);
    await waitFor(() => expect(decideDeletion).toHaveBeenCalledWith("d1", "decline", "Заявку подал не владелец"));
  });

  it("устаревший вход: ошибка по-русски, заявка остается новой", async () => {
    const decideDeletion = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await show("super_admin", { decideDeletion });
    await userEvent.click(screen.getByRole("button", { name: "Одобрить" }));
    await userEvent.click(screen.getByRole("button", { name: "Одобрить заявку" }));
    expect(await screen.findByText("Для изменений подтвердите вход кодом из приложения.")).toBeTruthy();
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
  });

  it("админ без роли суперадмина видит список, но решать не может", async () => {
    await show("admin");
    expect(screen.getByText("ВентПром")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Одобрить" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Отклонить" })).toBeNull();
    expect(screen.getByText(/Решение принимает суперадмин/)).toBeTruthy();
  });

  it("просрочка и удаленный клиент помечены", async () => {
    await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([row({ overdue: true, client_name: null, client_id: null })])) });
    const tr = screen.getByText("клиента уже нет").closest("tr")!;
    expect(within(tr).getByText("Просрочено")).toBeTruthy();
  });

  it("список не загрузился: понятная ошибка", async () => {
    render(
      <ApiProvider api={{ listDeletionRequests: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) } as unknown as Api}>
        <DeletionRequests />
      </ApiProvider>,
    );
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Нет связи"));
  });
});
