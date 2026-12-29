import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminDeletion, type AdminDeletionList, type Api } from "../api/types";
import { DeletionRequests } from "./DeletionRequests";

const row = (over: Partial<AdminDeletion> = {}): AdminDeletion => ({
  id: "d1", number: "3f9a1c27", client_id: "c2", client_name: "ВентПром", status: "new", created_at: "2026-12-11T09:00:00Z", due_on: "2026-12-25", overdue: false, decided_at: null, note: null, client_ref: "c2", brief_copies: 0, overdue_from: "2026-12-26", decision_due_on: "2026-12-29", delete_by: null, delete_near: false, hold: null, ...over,
});
const list = (items: AdminDeletion[], can_decide = true): AdminDeletionList => ({
  can_decide,
  counts: { new: items.filter((i) => i.status === "new").length, approved: 0, done: 0, declined: 0, withdrawn: 0 },
  response_working_days: 10,
  items,
});

async function show(role: "super_admin" | "admin", over: Record<string, unknown> = {}, path = "/admin/clients") {
  const api = { listDeletionRequests: vi.fn().mockResolvedValue(list([row()], role === "super_admin")), ...over };
  render(
    <MemoryRouter initialEntries={[path]}><ApiProvider api={api as unknown as Api}>
      <DeletionRequests />
    </ApiProvider></MemoryRouter>,
  );
  await screen.findByRole("heading", { name: "Заявки на удаление данных" });
  return api;
}

describe("заявки на удаление данных в админке", () => {
  it("номер заявки из оповещения виден в строке", async () => {
    await show("super_admin");
    expect(await screen.findByText("Заявка 3f9a1c27")).toBeTruthy();
  });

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

  it("сбой по ссылке #deletion: после «Повторить» блок открыт", async () => {
    const failing = vi.fn().mockRejectedValueOnce(new Error("нет связи")).mockResolvedValue(list([row()]));
    render(<MemoryRouter initialEntries={["/admin/clients#deletion"]}><ApiProvider api={{ listDeletionRequests: failing } as unknown as Api}><DeletionRequests /></ApiProvider></MemoryRouter>);
    await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    expect((await screen.findByRole("heading", { name: "Заявки на удаление данных" })).closest("details")!.open).toBe(true);
  });

  it("без заявок блока нет; с заявкой он свернут, а новые и просроченные видны в строке", async () => {
    const empty = vi.fn().mockResolvedValue(list([]));
    const failing = vi.fn().mockRejectedValueOnce(new Error("нет связи")).mockResolvedValue(list([row()]));
    const first = render(<MemoryRouter><ApiProvider api={{ listDeletionRequests: failing } as unknown as Api}><DeletionRequests /></ApiProvider></MemoryRouter>);
    await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    expect(await screen.findByRole("heading", { name: "Заявки на удаление данных" })).toBeTruthy();
    first.unmount();
    const { container, unmount } = render(<MemoryRouter><ApiProvider api={{ listDeletionRequests: empty } as unknown as Api}><DeletionRequests /></ApiProvider></MemoryRouter>);
    await waitFor(() => expect(empty).toHaveBeenCalled());
    expect(container.textContent).toBe("");
    unmount();
    await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([row({ overdue: true })])) });
    const fold = document.querySelector("details")!;
    expect(fold.open).toBe(false);
    expect(within(fold.querySelector("summary")!).getByText("Новых: 1")).toBeTruthy();
    expect(within(fold.querySelector("summary")!).getByText("Есть просроченные")).toBeTruthy();
  });

  it("«Открыть заявку» со строки сайта (#deletion) открывает блок сразу", async () => {
    await show("super_admin", {}, "/admin/clients#deletion");
    await waitFor(() => expect(document.querySelector("details")!.open).toBe(true));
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

  it("у действующей заявки видно, что стоит и что еще работает, и когда остановка станет полной", async () => {
    const hold = { reason: "deletion_request", level: "light" as const, stopped: ["publisher" as const, "import" as const], running: ["metrika" as const, "notify" as const] };
    await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([row({ hold })])) });
    const box = screen.getByTestId("hold-d1");
    expect(box.textContent).toContain("заявка на удаление ждет решения (частичная)");
    expect(box.textContent).toContain("Стоит: публикация статей, импорт статей.");
    expect(box.textContent).toContain("Еще работает: сбор Метрики, сводки в Telegram.");
    expect(box.textContent).toMatch(/Остановка станет полной с .*26/);
    expect(box.textContent).toMatch(/Решение нужно не позже .*29/);
  });

  it("просроченная и одобренная заявки: остановка полная, ничего не работает, срок «станет полной» не показан", async () => {
    const hold = { reason: "deletion_approved", level: "full" as const, stopped: ["publisher" as const], running: [] };
    await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([row({ status: "approved", overdue: true, hold })])) });
    const box = screen.getByTestId("hold-d1");
    expect(box.textContent).toContain("заявка одобрена, исполнения еще не было (полная)");
    expect(box.textContent).toContain("Еще работает: ничего.");
    expect(box.textContent).not.toContain("станет полной");
  });

  it("у завершенной заявки блока остановки нет, неизвестная причина показана кодом", async () => {
    await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([row({ id: "d2", status: "declined", hold: null }), row({ id: "d3", hold: { reason: "new_code", level: "light", stopped: [], running: [] } })])) });
    expect(screen.queryByTestId("hold-d2")).toBeNull();
    expect(screen.getByTestId("hold-d3").textContent).toContain("new_code");
  });

  it("одобренную заявку суперадмин возвращает в рассмотрение с подтверждением; админ кнопки не видит", async () => {
    const reopenDeletion = vi.fn().mockResolvedValue(row({ status: "new" }));
    const approved = row({ status: "approved", hold: { reason: "deletion_approved", level: "full", stopped: [], running: [] } });
    const api = await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([approved])), reopenDeletion });
    await userEvent.click(screen.getByRole("button", { name: "Вернуть в рассмотрение" }));
    expect(reopenDeletion).not.toHaveBeenCalled();
    expect(screen.getByText(/Доступы, отозванные при одобрении, не возвращаются/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, вернуть" }));
    await waitFor(() => expect(reopenDeletion).toHaveBeenCalledWith("d1"));
    await waitFor(() => expect(api.listDeletionRequests).toHaveBeenCalledTimes(2));
  });

  it("возврат: отмена ничего не отправляет, ошибка устаревшего входа по-русски, админу кнопки нет", async () => {
    const reopenDeletion = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    const approved = row({ status: "approved" });
    await show("super_admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([approved])), reopenDeletion });
    await userEvent.click(screen.getByRole("button", { name: "Вернуть в рассмотрение" }));
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(reopenDeletion).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Вернуть в рассмотрение" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, вернуть" }));
    expect(await screen.findByText("Для изменений подтвердите вход кодом из приложения.")).toBeTruthy();
  });

  it("админ без роли суперадмина кнопку возврата не видит", async () => {
    await show("admin", { listDeletionRequests: vi.fn().mockResolvedValue(list([row({ status: "approved" })], false)) });
    expect(screen.queryByRole("button", { name: "Вернуть в рассмотрение" })).toBeNull();
  });

  it("список не загрузился: понятная ошибка", async () => {
    render(
      <MemoryRouter><ApiProvider api={{ listDeletionRequests: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) } as unknown as Api}>
        <DeletionRequests />
      </ApiProvider></MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Нет связи"));
  });
});
