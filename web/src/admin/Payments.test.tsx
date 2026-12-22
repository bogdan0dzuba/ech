import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizePaymentWithTariff, normalizeClientPayment, normalizeFinClientCard, normalizeFinClients } from "../api/client";
import { ApiRequestError, type Api, type ClientPayment, type FinClientCard } from "../api/types";
import { BusinessFinance } from "./BusinessFinance";
import { paymentTariffText } from "./paymentsModel";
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
    expect(screen.getAllByText("Нет данных").length).toBe(2); // состояние оплаты и финансовый статус
    expect(screen.getByText("не входил")).toBeTruthy();
    expect(screen.getByText(/Без данных об оплате: 1/)).toBeTruthy();
    expect(screen.getByText(/поступления по подготовленным или отмененным карточкам/)).toBeTruthy();
  });

  it.each(["pending", "cancelled"] as const)("отличает оплаченный период от доступа при переходе %s", async (domain_move) => {
    const data = card({
      payment: { ...noData, state: "paid", period_from: "2026-12-01", period_to: "2027-02-28" },
      payments: [pay()],
      commerce: { finance_status: "unissued", domain_move, price_minor: 1_500_000, paid_until: null,
        days_paid_left: null, next_payment_on: null, last_paid_on: "2026-12-01", paid_beyond_term_until: null },
    });
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(data) });
    expect(await screen.findByText("Оплачен до 28.02.2027")).toBeTruthy();
    const warning = screen.getByText(/не открывает доступ к работе на этом сайте/);
    expect(warning.textContent).toContain(domain_move === "pending" ? "Доступ на новый домен не выдан" : "Переход отменен");
  });

  it("финансовый статус и показатели по договорам (решение 945): тариф без оплаты это «Ожидается оплата»", async () => {
    const commerce = { finance_status: "awaiting_payment", price_minor: 1_230_000, paid_until: null, days_paid_left: null, next_payment_on: "2026-12-01", last_paid_on: null } as const;
    const list = vi.fn().mockResolvedValue({ total: 1, active: 0, status_unset: 1, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 1, today: "2026-12-11",
      commerce: { paying: 2, mrr_minor: 1_230_000, avg_minor: 1_230_000, expected_30d_minor: 1_230_000, price_missing: 1, internal: 2 },
      items: [{ id: "c1", name: "Клиент 1", site_url: null, status: null, status_changed_at: null, created_at: "2026-12-01T00:00:00Z", last_login_at: null, payment: { ...noData }, commerce }] });
    at("/admin/finance/payments", { listPaymentClients: list });
    expect(await screen.findByText("Ожидается оплата")).toBeTruthy();
    expect(screen.getByText("Следующий платеж: 01.12.2026")).toBeTruthy();
    expect(screen.getByText(/сумма договоров в месяц: 12\s300,00/)).toBeTruthy();
    expect(screen.getByText(/цена не задана: 1, внутренних проектов вне расчета: 2/)).toBeTruthy();
  });

  it("раздел закрыт: «Раздел закрыт», данных нет", async () => {
    at("/admin/finance/payments", { listPaymentClients: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
  });

  it("предупреждает о несовпадении суммы за три месяца и не запрещает скидку", async () => {
    const add = vi.fn().mockResolvedValue(pay());
    const commerce = { finance_status: "awaiting_payment", price_minor: 1_500_000, paid_until: null,
      days_paid_left: null, next_payment_on: null, last_paid_on: null, paid_beyond_term_until: null } as const;
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card({ commerce })), addClientPayment: add });
    fireEvent.click(await screen.findByText("Внести оплату"));
    fireEvent.click(screen.getByText("3 мес."));
    const input = screen.getByLabelText("Сумма, рублей");
    fireEvent.change(input, { target: { value: "45000" } });
    expect(screen.queryByText(/Сумма отличается от тарифа/)).toBeNull();
    fireEvent.change(input, { target: { value: "43000" } });
    expect(screen.getByText(/Сумма отличается от тарифа/)).toBeTruthy();
    fireEvent.click(screen.getByText("Сохранить оплату"));
    await waitFor(() => expect(add).toHaveBeenCalledTimes(1));
    expect(add.mock.calls[0][1]).toMatchObject({ amount_minor: 4300000, period_from: "2026-12-11", period_to: "2027-03-10" });
  });

  it("единственный тариф: срок подставлен, после оплаты сказано, что тариф назначен", async () => {
    const add = vi.fn().mockResolvedValue({ ...pay(), tariff: { code: "assigned", title: "Старт" } });
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card({ only_plan: { title: "Старт", term_months: 3, price_minor: 100_000 } })), addClientPayment: add });
    fireEvent.click(await screen.findByText("Внести оплату"));
    expect(screen.getByText(/Тариф «Старт» назначится сам, если оплачен весь срок \(3 мес\.\)/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Сумма, рублей"), { target: { value: "3000" } });
    fireEvent.click(screen.getByText("Сохранить оплату"));
    expect(await screen.findByText(/тариф «Старт» назначен/)).toBeTruthy();
    expect(add.mock.calls[0][1]).toMatchObject({ amount_minor: 300_000, period_from: "2026-12-11", period_to: "2027-03-10" });
  });

  it("тариф сам не назначился: причина и ссылка на карточку", async () => {
    const add = vi.fn().mockResolvedValue({ ...pay(), tariff: { code: "amount", title: null } });
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card()), addClientPayment: add });
    fireEvent.click(await screen.findByText("Внести оплату"));
    fireEvent.change(screen.getByLabelText("Сумма, рублей"), { target: { value: "100" } });
    fireEvent.click(screen.getByText("Сохранить оплату"));
    expect(await screen.findByText(/тариф не назначен: сумма не равна цене тарифа/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Карточка клиента" }).getAttribute("href")).toBe("/admin/clients/c1");
  });

  it("ответ сервера: тариф из оплаты и единственный тариф карточки не теряются", () => {
    expect(normalizePaymentWithTariff({ ...pay(), tariff: { code: "period", title: null } }).tariff).toEqual({ code: "period", title: null });
    expect(normalizePaymentWithTariff(pay()).tariff).toBeUndefined();
    const plan = { title: "Старт", term_months: 3, price_minor: null };
    expect(normalizeFinClientCard({ ...card(), only_plan: plan }).only_plan).toEqual(plan);
    expect(normalizeFinClientCard(card()).only_plan).toBeNull();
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

  it("подтверждение отдельного поступления для другого проекта сбрасывается при правке", async () => {
    const add = vi.fn().mockRejectedValue(new ApiRequestError("similar_project_payment", 409));
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card()), addClientPayment: add });
    fireEvent.click(await screen.findByText("Внести оплату"));
    expect(screen.getByText(/проверьте соседние даты/).textContent).toContain("точное совпадение даты, валюты и суммы");
    const amount = screen.getByLabelText("Сумма, рублей");
    fireEvent.change(amount, { target: { value: "100" } });
    const save = screen.getByRole("button", { name: "Сохранить оплату" }) as HTMLButtonElement;
    fireEvent.click(save);
    const confirm = await screen.findByLabelText("Подтверждаю отдельное поступление");
    expect(save.disabled).toBe(true);
    fireEvent.click(confirm);
    expect(save.disabled).toBe(false);
    fireEvent.change(amount, { target: { value: "101" } });
    expect(screen.queryByLabelText("Подтверждаю отдельное поступление")).toBeNull();
    fireEvent.click(save);
    expect(add.mock.calls[1][1].confirm_other_project).toBeUndefined();
    fireEvent.click(await screen.findByLabelText("Подтверждаю отдельное поступление"));
    add.mockResolvedValueOnce({});
    fireEvent.click(save);
    await waitFor(() => expect(add.mock.calls[2][1].confirm_other_project).toBe(true));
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

  it("аннулировали оплату тарифа: экран просит проверить тариф и не теряет это после следующей", async () => {
    const get = vi.fn().mockResolvedValueOnce(card({ payments: [pay()] })).mockResolvedValue(card({ payments: [pay({ voided_at: "2026-12-11T00:00:00Z", void_reason: "ошибка" }), pay({ id: "p2" })] }));
    const voidPay = vi.fn().mockResolvedValue({ ...pay(), tariff: { code: "check_package", title: null } });
    at("/admin/finance/payments/c1", { getPaymentClient: get, voidClientPayment: voidPay });
    const go = async () => {
      fireEvent.click(await screen.findByRole("button", { name: "Аннулировать" }));
      fireEvent.change(screen.getByLabelText(/Причина аннулирования/), { target: { value: "ошибка" } });
      fireEvent.click(screen.getAllByRole("button", { name: "Аннулировать" })[0]);
    };
    await go();
    expect(await screen.findByText(/Оплата аннулирована, срок тарифа теперь закрыт/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Карточка клиента" }).getAttribute("href")).toBe("/admin/clients/c1");
    voidPay.mockResolvedValue(pay());
    await go();
    await waitFor(() => expect(voidPay).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/Оплата аннулирована, срок/)).toBeTruthy();
  });

  it("тариф после оплаты: у карточки без доступа и при расхождении с выпиской названа причина", () => {
    expect(paymentTariffText({ code: "unissued", title: null })?.text).toMatch(/доступ к новому сайту еще не выдан/);
    expect(paymentTariffText({ code: "move_cancelled", title: null })?.text).not.toMatch(/назначьте/i);
    expect(paymentTariffText({ code: "stopped", title: null })?.text).toMatch(/приостановлен или закрыт/);
    expect(paymentTariffText({ code: "statement", title: null })?.text).toMatch(/в выписке другая сумма/);
    expect(paymentTariffText({ code: "has_package", title: null })).toBeNull();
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

  it("финансовый статус из ответа: незнакомый статус и пустая сводка это «нет данных»", () => {
    const base = { id: "c1", name: "К", created_at: "2026-12-01T00:00:00Z", payment: { ...noData } };
    const r = normalizeFinClients({ total: 2, items: [{ ...base, commerce: { finance_status: "gift" } }, { ...base, id: "c2", commerce: { finance_status: "paid", price_minor: 1.5, paid_until: "2027-01-01" } }] });
    expect(r.commerce).toBeNull();
    expect(r.items[0].commerce).toBeNull();
    expect(r.items[1].commerce).toMatchObject({ finance_status: "paid", price_minor: null, paid_until: "2027-01-01" });
  });

  it("ответ сервера с дробной суммой это сбой ответа, а не округление", () => {
    expect(() => normalizeClientPayment({ ...pay(), amount_minor: 10.5 })).toThrow("bad_response");
    const list = normalizeFinClients({ items: [{ id: "c1", payment: { state: "weird" } }] });
    expect(list.items[0].payment.state).toBe("no_data");
    expect(list.items[0].status).toBeNull();
  });
});

describe("Обзор бизнеса", () => {
  const business = {
    covered_today: 1, paid_organizations: 0, covered_without_organization: 1, expected_missing: 0, annual_minor: 2_400_000, estimated_month_minor: 60_000,
    estimated_debt_minor: 30_000, estimate_missing: 0, marked_minor: 300_000, marked_count: 1,
    statement_minor: null, statement_complete: false, unassigned_minor: null, difference_minor: null,
  };
  const commerce = { paying: 2, mrr_minor: 200_000, avg_minor: 100_000, price_missing: 0, expected_30d_minor: 100_000, internal: 0, business };
  const data = normalizeFinClients({ items: [], today: "2026-12-11", commerce });

  it("отделяет покрытие от договоров и отметки от выписок независимо от страницы списка", async () => {
    const list = vi.fn().mockResolvedValue(data);
    at("/admin/finance/payments", { listPaymentClients: list });
    await screen.findByRole("region", { name: "Финансовая сводка" });
    const value = (label: string) => screen.getByText(label).nextElementSibling?.textContent;
    expect(value("Сайтов с действующим договором")).toBe("2");
    expect(value("Оплачено сайтов на сегодня")).toBe("1");
    expect(value("Платящие организации")).toBe("0");
    expect(screen.getByText(/Число организаций неполное/)).toBeTruthy();
    expect(value("Получено по отмеченным оплатам")).toMatch(/3\s000,00/);
    expect(value("Поступило по выпискам от внешних проектов")).toBe("нет данных");
    expect(value("Разница между отметками и выписками")).toBe("нет данных");
    expect(screen.getByText(/без подтвержденной организации — 1/)).toBeTruthy();
    expect(screen.queryByText(/Платящих клиентов/)).toBeNull();
    expect(list).toHaveBeenCalledTimes(1);
  });

  it("предупреждает о неизвестной дате паузы и не показывает нулевой долг", async () => {
    const paused = { ...business, pause_missing: 1, estimated_debt_minor: null };
    const response = normalizeFinClients({ items: [], today: "2026-12-11", commerce: { ...commerce, business: paused } });
    at("/admin/finance/payments", { listPaymentClients: vi.fn().mockResolvedValue(response) });
    expect(await screen.findByText(/неизвестных дат паузы пропущено договоров — 1/)).toBeTruthy();
    expect(screen.getByText("Долг на сегодня, оценка за весь срок").nextElementSibling?.textContent).toBe("нет данных");
    expect(screen.getByText(/День остановки исключаем/)).toBeTruthy();
  });

  it("нет цены и нет данных о поступлениях не становятся нулем", () => {
    const raw = { ...commerce, mrr_minor: 1.5 };
    expect(normalizeFinClients({ items: [], commerce: raw }).commerce).toBeNull();
    const broken = { ...business, marked_minor: 1.5 };
    expect(normalizeFinClients({ items: [], commerce: { ...commerce, business: broken } }).commerce?.business?.marked_minor).toBeNull();
    expect(normalizeFinClients({ items: [], commerce: { ...commerce, business: {} } }).commerce?.business).toBeNull();
  });

  it("скрывает сводку при отзыве доступа к финансам", async () => {
    const view = (api: Partial<Api>) => <ApiProvider api={api as Api}><BusinessFinance /></ApiProvider>;
    const { rerender } = render(view({ listPaymentClients: vi.fn().mockResolvedValue(data) }));
    await screen.findByRole("region", { name: "Финансовая сводка" });
    const closed = vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403));
    rerender(view({ listPaymentClients: closed }));
    await waitFor(() => expect(closed).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByRole("region", { name: "Финансовая сводка" })).toBeNull());
    expect(screen.queryByText(/3\s000,00/)).toBeNull();
  });
});
