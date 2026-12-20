import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type AuditLead } from "../api/types";
import SalesPanel, { SalesFilters, SalesSummary } from "./SalesPanel";
import type { ActiveSales, SaleDetail, SaleEvent } from "./salesTypes";

vi.mock("./Proposal", () => ({ default: () => null }));

const lead: AuditLead = {
  id: "a", domain: "a.example", status: "in_work", lead_at: "2026-12-10T09:20:00Z",
  expires_at: "2027-12-10T09:20:00Z", consent_version: "2026-12-10", contact_kind: "phone",
  contact_readable: true, contact_masked: "+7********00", report_status: "done", checked_at: null, claimed: false,
};
const last: SaleEvent = {
  revision: "12", actor_id: "me", owner_id: "me", kind: "contact", at: "2026-12-10T10:00:00Z",
  result: "no_answer", reason: null, next_on: null,
};
const index: ActiveSales = {
  enabled: true, staff: ["me", "second"], me: "me", today: "2026-12-12", summaries: { a: last },
  page: {
    items: [lead], counts: { new: 0, in_work: 1, done: 0, total: 1 },
    next_before: null, retention_days: 365, revoke_working_days: 10,
  },
};

function openPanel(overrides: Partial<SaleDetail> = {}) {
  const detail: SaleDetail = { lead_at: lead.lead_at!, status: "in_work", can_link: false, events: [last], ...overrides };
  const getSale = vi.fn().mockResolvedValue(detail);
  const recordSale = vi.fn().mockResolvedValue(detail);
  const revealAuditLead = vi.fn();
  const refresh = vi.fn();
  const api: Partial<Api> = { getSale, recordSale, revealAuditLead };
  const view = render(
    <ApiProvider api={api as Api}>
      <MemoryRouter>
        <SalesPanel index={index} lead={lead} close={vi.fn()} refresh={refresh} />
      </MemoryRouter>
    </ApiProvider>,
  );
  return { getSale, recordSale, revealAuditLead, refresh, view };
}

describe("Переговоры по заявке", () => {
  it("открывает историю без показа телефона и без доступа к проектам, для повторного звонка требует дату", async () => {
    const { getSale, recordSale, revealAuditLead, refresh } = openPanel();
    await screen.findByText(/Общение · Не дозвонились/);
    expect(getSale).toHaveBeenCalledWith("a");
    expect(screen.queryByText("Связь с проектом")).toBeNull();
    expect(revealAuditLead).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText(/Кто ведет заявку/), { target: { value: "second" } });
    fireEvent.change(screen.getByLabelText(/Результат общения/), { target: { value: "callback" } });
    const save = screen.getByRole("button", { name: "Сохранить переговоры" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Дата звонка/), { target: { value: "2026-12-15" } });
    fireEvent.click(save);
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(recordSale.mock.calls).toEqual([["a", {
      kind: "contact", revision: "12", expected_lead_at: lead.lead_at, result: "callback", reason: null, owner_id: "second", next_on: "2026-12-15",
    }]]);
  });

  it("требует причину отказа и снимает прежнюю дату звонка", async () => {
    const { recordSale } = openPanel({ events: [{ ...last, next_on: "2026-12-20" }] });
    fireEvent.change(await screen.findByLabelText(/Результат общения/), { target: { value: "declined" } });
    const save = screen.getByRole("button", { name: /Записать отказ/ }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    expect(screen.queryByLabelText(/Дата звонка/)).toBeNull();
    fireEvent.change(screen.getByLabelText(/Причина отказа/), { target: { value: "budget" } });
    fireEvent.click(save);
    await waitFor(() => expect(recordSale).toHaveBeenCalledWith("a", {
      kind: "contact", revision: "12", expected_lead_at: lead.lead_at, owner_id: "me", result: "declined", reason: "budget", next_on: null,
    }));
  });

  it("связывает проект только после выбора и подтверждения, даже при совпадении домена", async () => {
    const { recordSale } = openPanel({ can_link: true, projects: [{ id: "p1", domain: lead.domain }] });
    const confirm = await screen.findByRole("button", { name: "Подтвердить связь" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Существующий проект/), { target: { value: "p1" } });
    expect(recordSale).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    await waitFor(() => expect(recordSale.mock.calls).toEqual([["a", { kind: "link", revision: "12", expected_lead_at: lead.lead_at, project_id: "p1" }]]));
  });

  it("у обработанной заявки видна история, повторная запись результата закрыта", async () => {
    const { recordSale } = openPanel({ status: "done", can_link: true, project_id: "p1" });
    const link = await screen.findByRole("link", { name: /Открыть карточку проекта/ });
    expect(link.getAttribute("href")).toBe("/admin/clients/p1");
    expect(screen.queryByLabelText(/Результат общения/)).toBeNull();
    expect(screen.getByText("История переговоров")).toBeTruthy();
    fireEvent.click(screen.getByText("Снять связь"));
    await waitFor(() => expect(recordSale).toHaveBeenCalledWith("a", { kind: "unlink", revision: "12", expected_lead_at: lead.lead_at }));
  });

  it("не открывает историю нового обращения со старой строки доски", async () => {
    const { recordSale } = openPanel({ lead_at: "2026-12-10T09:20:00.000001Z" });
    await screen.findByText(/Заявка изменилась в другой вкладке/);
    expect(screen.queryByText("История переговоров")).toBeNull();
    expect(screen.queryByText("Сохранить переговоры")).toBeNull();
    expect(recordSale).not.toHaveBeenCalled();
  });

  it("при конфликте версий убирает устаревшие данные и не повторяет запись", async () => {
    const { recordSale, refresh } = openPanel();
    recordSale.mockRejectedValueOnce(new ApiRequestError("stale_sale", 409));
    fireEvent.click(await screen.findByText("Сохранить переговоры"));
    await screen.findByText(/Заявка изменилась в другой вкладке/);
    expect(screen.queryByText("История переговоров")).toBeNull();
    expect(recordSale).toHaveBeenCalledTimes(1);
    expect(refresh).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Обновить список"));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("завершение записи после закрытия панели не загружает список с прежними фильтрами", async () => {
    const { recordSale, refresh, view } = openPanel();
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    recordSale.mockReturnValueOnce(pending);
    fireEvent.click(await screen.findByText("Сохранить переговоры"));
    expect(recordSale).toHaveBeenCalledTimes(1);
    view.unmount();
    await act(async () => { finish(); await pending; });
    expect(refresh).not.toHaveBeenCalled();
  });

  it("отмечает просрочку и сохраняет остальные фильтры при выборе срока", () => {
    const change = vi.fn();
    render(<>
      <SalesSummary id="a" index={{ ...index, summaries: { a: { ...last, next_on: "2026-12-11" } } }} />
      <SalesFilters index={index} query={{ owner: "me", result: "no_answer" }} change={change} disabled={false} />
    </>);
    expect(screen.getByText("Просрочено · 2026-12-11")).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/Следующий контакт/), { target: { value: "overdue" } });
    expect(change).toHaveBeenCalledWith({ owner: "me", result: "no_answer", due: "overdue" });
    fireEvent.click(screen.getByText("Сбросить фильтры переговоров"));
    expect(change).toHaveBeenLastCalledWith({});
  });
});
