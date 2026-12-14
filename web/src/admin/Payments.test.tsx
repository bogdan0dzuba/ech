import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeClientPayment, normalizeFinClients } from "../api/client";
import { ApiRequestError, type Api, type ClientPayment, type FinClientCard } from "../api/types";
import Payments, { Reconciliation } from "./Payments";

const noData = { state: "no_data", period_from: null, period_to: null, days_left: null, days_overdue: null, next_from: null, next_to: null, last: null } as const;
const pay = (over: Partial<ClientPayment> = {}): ClientPayment => ({
  id: "p1", client_id: "c1", amount_minor: 4500000, currency: "RUB", paid_on: "2026-12-01", period_from: "2026-12-01", period_to: "2027-02-28",
  product_label: null, note: "", created_at: "2026-12-01T10:00:00Z", voided_at: null, void_reason: null, monthly: [], link: "none", transaction: null, ...over,
});
const card = (over: Partial<FinClientCard> = {}): FinClientCard => ({
  id: "c1", name: "Клиент 1", site_url: null, status: null, status_changed_at: null, created_at: "2026-12-01T00:00:00Z", last_login_at: null,
  payment: { ...noData }, payments: [], candidates: [], today: "2026-12-11", ...over,
});
const at = (path: string, api: Partial<Api>) =>
  render(
    <ApiProvider api={api as Api}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/admin/finance/payments/*" element={<Payments />} />
          <Route path="/admin/finance/reconciliation" element={<Reconciliation />} />
        </Routes>
      </MemoryRouter>
    </ApiProvider>,
  );

describe("Оплаты клиентов (админка)", () => {
  it("без оплат и статуса: «Нет данных» и «Не задан», не ноль", async () => {
    const list = vi.fn().mockResolvedValue({ total: 1, active: 0, status_unset: 1, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 1, today: "2026-12-11",
      items: [{ id: "c1", name: "Клиент 1", site_url: null, status: null, status_changed_at: null, created_at: "2026-12-01T00:00:00Z", last_login_at: null, payment: { ...noData } }] });
    at("/admin/finance/payments", { listPaymentClients: list });
    expect(await screen.findByText("Не задан")).toBeTruthy();
    expect(screen.getByText("Нет данных")).toBeTruthy();
    expect(screen.getByText("не входил")).toBeTruthy();
    expect(screen.getByText(/Без данных об оплате: 1/)).toBeTruthy();
  });

  it("раздел закрыт: «Раздел закрыт», данных нет", async () => {
    at("/admin/finance/payments", { listPaymentClients: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
  });

  it("ввод оплаты: сумма в копейках, пересечение требует подтверждения", async () => {
    const add = vi.fn().mockResolvedValue(pay());
    const get = vi.fn().mockResolvedValue(card({ payments: [pay({ period_from: "2026-12-01", period_to: "2026-12-31" })] }));
    at("/admin/finance/payments/c1", { getPaymentClient: get, addClientPayment: add });
    fireEvent.click(await screen.findByText("Внести оплату"));
    fireEvent.change(screen.getByLabelText("Сумма, рублей"), { target: { value: "15 000,50" } });
    fireEvent.change(screen.getByLabelText("Период с"), { target: { value: "2026-12-20" } });
    fireEvent.change(screen.getByLabelText("Период по"), { target: { value: "2027-03-19" } });
    const save = screen.getByRole("button", { name: "Сохранить оплату" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true); // пересечение не подтверждено
    expect(screen.getByText(/Период пересекается с оплатами/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText(/Пересечение верное/));
    fireEvent.click(save);
    await vi.waitFor(() => expect(add).toHaveBeenCalled());
    expect(add.mock.calls[0][1]).toMatchObject({ amount_minor: 1500050, currency: "RUB", period_from: "2026-12-20", period_to: "2027-03-19", allow_overlap: true, product_label: null });
  });

  it("неверная сумма не отправляется", async () => {
    const add = vi.fn();
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card()), addClientPayment: add });
    fireEvent.click(await screen.findByText("Внести оплату"));
    fireEvent.change(screen.getByLabelText("Сумма, рублей"), { target: { value: "10,555" } });
    expect((screen.getByRole("button", { name: "Сохранить оплату" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/не больше двух знаков/)).toBeTruthy();
  });

  it("нужен свежий код: поле ввода кода вместо ошибки, после кода оно скрывается", async () => {
    const add = vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403));
    const totpVerify = vi.fn().mockResolvedValue({ method: "totp", fresh_until: "2099-01-01T00:00:00Z", recovery_left: 10 });
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card()), addClientPayment: add, totpVerify });
    fireEvent.click(await screen.findByText("Внести оплату"));
    fireEvent.change(screen.getByLabelText("Сумма, рублей"), { target: { value: "100" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить оплату" }));
    expect(await screen.findByText("Для изменений подтвердите вход кодом из приложения.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Код из приложения"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(totpVerify).toHaveBeenCalledWith("123456"));
    await waitFor(() => expect(screen.queryByLabelText("Код из приложения")).toBeNull());
  });

  it("аннулирование только с причиной", async () => {
    const voidPay = vi.fn().mockResolvedValue(pay({ voided_at: "2026-12-11T00:00:00Z", void_reason: "ошибка" }));
    const get = vi.fn().mockResolvedValue(card({ payments: [pay()] }));
    at("/admin/finance/payments/c1", { getPaymentClient: get, voidClientPayment: voidPay });
    fireEvent.click(await screen.findByRole("button", { name: "Аннулировать" }));
    const go = screen.getAllByRole("button", { name: "Аннулировать" })[0] as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/Причина аннулирования/), { target: { value: "ошибка" } });
    fireEvent.click(go);
    await vi.waitFor(() => expect(voidPay).toHaveBeenCalledWith("p1", "ошибка"));
    await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  });

  it("поступление без записи: «Создать запись оплаты» подставляет сумму и связь", async () => {
    const add = vi.fn().mockResolvedValue(pay());
    const tx = { id: "t1", occurred_on: "2026-12-02", amount_minor: 1234505, currency: "RUB", deleted: false };
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card({ candidates: [tx] })), addClientPayment: add });
    fireEvent.click(await screen.findByText("Создать запись оплаты"));
    expect((screen.getByLabelText("Сумма, рублей") as HTMLInputElement).value).toBe("12345,05");
    fireEvent.click(screen.getByRole("button", { name: "Сохранить оплату" }));
    await vi.waitFor(() => expect(add).toHaveBeenCalled());
    expect(add.mock.calls[0][1]).toMatchObject({ amount_minor: 1234505, paid_on: "2026-12-02", fin_transaction_id: "t1" });
  });

  it("сверка: три очереди, ожидание выписки не ошибка", async () => {
    const rec = { waiting: { total: 1, items: [{ ...pay(), client_name: "Клиент 1" }] }, no_period: { total: 0, items: [] },
      mismatch: { total: 1, items: [{ ...pay({ id: "p2", link: "mismatch", transaction: { id: "t", occurred_on: "2026-12-02", amount_minor: 100, currency: "RUB", deleted: false } }), client_name: "Клиент 1" }] } };
    at("/admin/finance/reconciliation", { getReconciliation: vi.fn().mockResolvedValue(rec) });
    expect(await screen.findByText("Расхождение сумм: 1")).toBeTruthy();
    expect(screen.getByText(/в выписке 1,00/)).toBeTruthy();
    expect(screen.getByText("Ждет подтверждения выпиской: 1")).toBeTruthy();
    expect(screen.getByText("Таких поступлений нет.")).toBeTruthy();
  });

  it("ответ сервера с дробной суммой это сбой ответа, а не округление", () => {
    expect(() => normalizeClientPayment({ ...pay(), amount_minor: 10.5 })).toThrow("bad_response");
    const list = normalizeFinClients({ items: [{ id: "c1", payment: { state: "weird" } }] });
    expect(list.items[0].payment.state).toBe("no_data");
    expect(list.items[0].status).toBeNull();
  });
});
