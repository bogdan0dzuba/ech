import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeClientPayment, normalizeFinClients } from "../api/client";
import { ApiRequestError, type Api, type ClientPayment, type FinanceStatus, type FinClient, type FinClientCard } from "../api/types";
import FinanceMore from "./FinanceMore";
import { BusinessFinance } from "./BusinessFinance";
import FinanceClients from "./FinanceClients";
import { payBadge } from "./paymentsModel";
import Payments, { Reconciliation } from "./Payments";

vi.mock("./ServicePackage", () => ({ default: ({ onClose, onManualPay, onPaid, onChanged, paymentsVersion }: Record<"onClose" | "onManualPay" | "onPaid" | "onChanged", () => void> & { paymentsVersion?: number }) => <>
  <button onClick={onClose}>Закрыть</button><button onClick={onManualPay}>Вручную</button><button onClick={onPaid}>Оплачено</button><button onClick={onChanged}>Сохранено</button><i>версия {paymentsVersion}</i></> }));
const session = vi.hoisted(() => ({ sections: null as string[] | null }));
vi.mock("../auth/session", async (real) => ({ ...(await real<typeof import("../auth/session")>()), useMe: () => ({ platform_role: "super_admin", admin_sections: [] }),
  useSessionOptional: () => session.sections && { state: { status: "ready", me: { platform_role: "admin", admin_sections: session.sections } } } }));

const noData = { state: "no_data", period_from: null, period_to: null, days_left: null, days_overdue: null, next_from: null, next_to: null, last: null } as const;
const pay = (over: Partial<ClientPayment> = {}): ClientPayment => ({
  id: "p1", client_id: "c1", amount_minor: 4500000, currency: "RUB", paid_on: "2026-12-01", period_from: "2026-12-01", period_to: "2027-02-28",
  product_label: null, note: "", created_at: "2026-12-01T10:00:00Z", voided_at: null, void_reason: null, monthly: [], link: "none", transaction: null, ...over,
});
const card = (over: Partial<FinClientCard> = {}): FinClientCard => ({
  id: "c1", name: "Клиент 1", site_url: null, status: null, status_changed_at: null, created_at: "2026-12-01T00:00:00Z", last_login_at: null,
  payment: { ...noData }, payments: [], candidates: [], today: "2026-12-11", ...over,
});
const noReceipts: Api["getReceipts"] = async () => ({ account: "ECHO AI", today: "2026-12-11", total: 0, read_at: "2026-12-11T09:00:00Z", read_failed: false, items: [], clients: [] });
const Where = () => { const l = useLocation(); return <span data-testid="where">{l.pathname + l.search}</span>; };
const at = (path: string, api: Partial<Api>) =>
  render(
    <ApiProvider api={{ getReceipts: noReceipts, ...api } as Api}>
      <MemoryRouter initialEntries={[path]}>
        <Where />
        <Routes>
          <Route path="/admin/finance" element={<FinanceClients />} />
          <Route path="/admin/finance/payments/*" element={<Payments />} />
          <Route path="/admin/finance/more" element={<FinanceMore />} />
          <Route path="/admin/finance/reconciliation" element={<Reconciliation />} />
        </Routes>
      </MemoryRouter>
    </ApiProvider>,
  );

describe("Оплаты клиентов (админка)", () => {
  it("без оплат и статуса: «Нет данных» и «Не задан», не ноль", async () => {
    const list = vi.fn().mockResolvedValue({ total: 1, active: 0, status_unset: 1, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 1, today: "2026-12-11",
      items: [{ id: "c1", name: "Клиент 1", site_url: null, status: null, status_changed_at: null, created_at: "2026-12-01T00:00:00Z", last_login_at: null, payment: { ...noData }, plan: null, commerce: { finance_status: "no_tariff", price_minor: null, paid_until: null, days_paid_left: null, next_payment_on: null, last_paid_on: null, paid_beyond_term_until: null } }] });
    at("/admin/finance/payments", { listPaymentClients: list });
    // прежний адрес списка ведет на «Оплаты»
    expect(await screen.findByText("Тариф не назначен")).toBeTruthy();
    expect(screen.getByText("Оплат нет")).toBeTruthy();
    expect(screen.queryByText(/₽/)).toBeNull();
    expect(screen.queryByRole("link", { name: /Внести оплату/ })).toBeNull();
  });

  it("окно тарифа на странице клиента: ручная форма сменяет окно, отметка оплаты закрывает его и перечитывает страницу", async () => {
    const getPaymentClient = vi.fn().mockResolvedValue(card());
    at("/admin/finance/payments/c1", { getPaymentClient });
    fireEvent.click(await screen.findByRole("button", { name: "Назначить" }));
    fireEvent.click(screen.getByRole("button", { name: "Вручную" }));
    expect(await screen.findByRole("button", { name: "Сохранить оплату" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Вручную" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
    fireEvent.click(await screen.findByRole("button", { name: "Назначить" }));
    const before = getPaymentClient.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Оплачено" }));
    await waitFor(() => expect(getPaymentClient).toHaveBeenCalledTimes(before + 1));
    expect(screen.queryByRole("button", { name: "Оплачено" })).toBeNull();
  });

  it("окно тарифа и «Поступления» над списком узнают об отметках друг друга", async () => {
    const item = { id: "r", day: "2026-12-10", amount_minor: 100, currency: "RUB", payer: "ООО А", purpose: "", suggestion: { client_id: "c1", by: "site" as const } };
    const getReceipts = vi.fn().mockResolvedValue({ ...(await noReceipts()), total: 1, items: [item], clients: [{ id: "c1", name: "Клиент 1", site_url: null, next_from: "2026-12-11", awaits_first_article: false, terms: "t" }] });
    const list = vi.fn().mockResolvedValue({ total: 1, active: 0, status_unset: 1, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 1, today: "2026-12-11", items: [card()] });
    at("/admin/finance", { getReceipts, listPaymentClients: list, assignReceipt: vi.fn().mockResolvedValue({ id: "r", client_name: "Клиент 1", period_from: "2026-12-11", period_to: "2027-01-10" }) });
    fireEvent.click(await screen.findByRole("button", { name: /^Назначить тариф/ }));
    fireEvent.click(screen.getByRole("button", { name: "Сохранено" }));
    await waitFor(() => expect(getReceipts).toHaveBeenCalledTimes(2));
    expect(screen.getByText("версия 0")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: /Указать клиента: ООО А/ }));
    await waitFor(() => expect((screen.getByRole("button", { name: "Привязать и отметить оплату" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Привязать и отметить оплату" }));
    expect(await screen.findByText("версия 1")).toBeTruthy();
  });

  it("оплату отметили, а список не перечитался: окно на месте, сказано, что список старый", async () => {
    const answer = { total: 1, active: 0, status_unset: 1, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 1, today: "2026-12-11", items: [card()] };
    at("/admin/finance", { listPaymentClients: vi.fn().mockResolvedValueOnce(answer).mockRejectedValueOnce(new Error("сеть")).mockResolvedValue(answer) });
    fireEvent.click(await screen.findByRole("button", { name: /^Назначить тариф/ }));
    fireEvent.click(screen.getByRole("button", { name: "Оплачено" }));
    expect(await screen.findByText("Не удалось обновить оплаты")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Закрыть" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(screen.queryByText("Не удалось обновить оплаты")).toBeNull());
    expect(screen.getByRole("button", { name: "Закрыть" })).toBeTruthy();
  });

  it("оплату отметили в окне под строкой: строка сразу новая и стоит на месте, после закрытия уходит к оплаченным", async () => {
    const row = (id: string, finance_status: FinanceStatus) => card({ id, name: id, commerce: { finance_status, price_minor: 100, paid_until: null, days_paid_left: null, next_payment_on: null, last_paid_on: null, paid_beyond_term_until: null } } as never);
    const answer = (first: FinanceStatus) => ({ total: 2, active: 0, status_unset: 2, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 2, today: "2026-12-11", items: [row("Первый", first), row("Второй", "expiring")] });
    const list = vi.fn().mockResolvedValueOnce(answer("awaiting_payment")).mockResolvedValue(answer("paid"));
    at("/admin/finance", { listPaymentClients: list });
    const order = () => screen.getAllByRole("link", { name: /^(Первый|Второй)$/ }).map((x) => x.textContent);
    fireEvent.click(await screen.findByRole("button", { name: "Назначить тариф Первый" }));
    fireEvent.click(screen.getByRole("button", { name: "Оплачено" }));
    await waitFor(() => expect(screen.queryByText("Ожидается оплата")).toBeNull());
    expect(order()).toEqual(["Первый", "Второй"]);
    fireEvent.click(screen.getByRole("button", { name: "Закрыть" }));
    await waitFor(() => expect(order()).toEqual(["Второй", "Первый"]));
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
    expect(screen.getByText("Платеж с 01.12.2026")).toBeTruthy();
    expect(screen.getByText("В месяц по тарифам").parentElement?.textContent).toMatch(/12\s300\s₽Без цены: 1$/);
    expect(screen.getByText("Оплатили в этом месяце").parentElement?.textContent).toContain("нет данных");
    expect(screen.getByRole("link", { name: "Внести оплату Клиент 1" }).getAttribute("href")).toBe("/admin/finance/payments/c1?pay=1");
  });

  const row = (id: string, finance_status: FinanceStatus, over: Partial<FinClient> = {}): FinClient => ({
    id, name: id, site_url: null, status: null, status_changed_at: null, created_at: "2026-12-01T00:00:00Z", last_login_at: null, payment: { ...noData },
    plan: { title: "3 месяца", kind: "paid", ends_on: "2027-02-28" },
    commerce: { finance_status, price_minor: 1_500_050, paid_until: "2027-02-28", days_paid_left: 1, next_payment_on: null, last_paid_on: null, paid_beyond_term_until: null }, ...over });
  const listed = (items: FinClient[], total = items.length) => ({ total, active: 0, status_unset: 0, paid_now: 0, expiring: 0, expired: 0, upcoming: 0, no_data: 0, today: "2026-12-11", commerce: null, items });

  it("список: сначала долги, наши и тестовые сайты отдельно, видны тариф, цена и срок", async () => {
    at("/admin/finance", { listPaymentClients: vi.fn().mockResolvedValue(listed([
      row("paid", "paid"), row("test", "overdue", { test: true }), row("late", "overdue"), row("own", "free", { internal: true }), row("wait", "awaiting_payment")])) });
    const main = await screen.findByRole("table", { name: "Клиенты" });
    expect(within(main).getAllByRole("row").slice(1).map((r) => r.querySelector("a")?.textContent)).toEqual(["late", "wait", "paid"]);
    expect(within(main).getAllByText(/15\s000,50\s₽ в месяц, до 28.02.2027/)).toHaveLength(3);
    const own = document.querySelector<HTMLDetailsElement>(".fin-own")!;
    expect(own.open).toBe(false);
    expect(own.textContent).toContain("Наши и тестовые сайты: 2");
    expect(screen.queryByText("Дальше")).toBeNull();
  });

  it("больше ста клиентов: вторая страница запрашивается", async () => {
    const list = vi.fn().mockResolvedValue(listed([row("a", "paid")], 101));
    at("/admin/finance", { listPaymentClients: list });
    fireEvent.click(await screen.findByText("Дальше"));
    await waitFor(() => expect(list).toHaveBeenLastCalledWith(100));
  });

  it("деньги без тарифа не теряются: видна оплата, а не «Оплат нет»", () => {
    const c = row("x", "no_tariff", { plan: null, payment: { ...noData, state: "expired", period_to: "2026-11-30" } });
    expect(payBadge(c)).toMatchObject({ label: "Просрочен с 01.12.2026", tone: "crit" });
  });

  it("«Внести оплату» из списка сразу открывает форму, отмена и сохранение убирают ее и метку в адресе", async () => {
    const where = () => screen.getByTestId("where").textContent;
    at("/admin/finance/payments/c1?pay=1", { getPaymentClient: vi.fn().mockResolvedValue(card()) });
    expect(await screen.findByLabelText("Сумма, рублей")).toBeTruthy();
    fireEvent.click(screen.getByText("Отмена"));
    expect(screen.queryByLabelText("Сумма, рублей")).toBeNull();
    expect(screen.getByText("Внести оплату")).toBeTruthy();
    expect(where()).toBe("/admin/finance/payments/c1");
    cleanup();
    at("/admin/finance/payments/c1?pay=1", { getPaymentClient: vi.fn().mockResolvedValue(card()), addClientPayment: vi.fn().mockResolvedValue(pay()) });
    fireEvent.change(await screen.findByLabelText("Сумма, рублей"), { target: { value: "100" } });
    fireEvent.click(screen.getByText("Сохранить оплату"));
    await waitFor(() => expect(where()).toBe("/admin/finance/payments/c1"));
    expect(screen.queryByLabelText("Сумма, рублей")).toBeNull();
  });

  // окно тарифа здесь подменено: проверяем, что с экраном «Финансов» происходит после него
  it.each(["Закрыть", "повторное нажатие"])("список: после окна тарифа (%s) строка перечитана, список не мигает", async (way) => {
    const list = vi.fn().mockResolvedValueOnce(listed([row("c1", "no_tariff", { plan: null }), row("c2", "paid")])).mockResolvedValue(listed([row("c1", "awaiting_payment"), row("c2", "paid")]));
    const receipts = vi.fn(noReceipts);
    at("/admin/finance", { listPaymentClients: list, getReceipts: receipts });
    fireEvent.click(await screen.findByRole("button", { name: "Назначить тариф c1" }));
    fireEvent.click(way === "Закрыть" ? await screen.findByRole("button", { name: "Закрыть" }) : screen.getByRole("button", { name: "Назначить тариф c1" }));
    expect(screen.getByRole("table", { name: "Клиенты" })).toBeTruthy();
    expect(await screen.findByText("Ожидается оплата")).toBeTruthy();
    expect(screen.queryByText("Тариф не назначен")).toBeNull();
    expect(receipts).toHaveBeenCalledTimes(2); // цена и период в форме поступления зависят от тарифа
  });

  it.each(["Закрыть", "повторное нажатие", "Внести оплату"])("карточка: после окна тарифа (%s) новый срок, форма начинается с него", async (way) => {
    const commerce = { ...row("c1", "awaiting_payment").commerce!, next_payment_on: "2026-12-01" };
    const get = vi.fn().mockResolvedValueOnce(card({ plan: null })).mockResolvedValue(card({ commerce, plan: { title: "3 месяца", kind: "paid", ends_on: "2027-02-28" } }));
    at("/admin/finance/payments/c1", { getPaymentClient: get });
    fireEvent.click(await screen.findByRole("button", { name: "Назначить" }));
    fireEvent.click(way === "повторное нажатие" ? screen.getByRole("button", { name: "Назначить" }) : await screen.findByRole("button", { name: way }));
    expect(await screen.findByText("Ожидается оплата")).toBeTruthy();
    if (way !== "Внести оплату") fireEvent.click(screen.getByRole("button", { name: "Внести оплату" }));
    expect((screen.getByLabelText("Период с") as HTMLInputElement).value).toBe("2026-12-01");
    // пока вводят оплату, окно тарифа не открыть: перечитывание стерло бы введенное
    expect(screen.queryByRole("button", { name: "Изменить" })).toBeNull();
    fireEvent.click(screen.getByText("Отмена"));
    expect(screen.getByRole("button", { name: "Изменить" })).toBeTruthy();
  });

  it("форма открыта, выбрано поступление: сумма и связь берутся из него; ссылка на приглашение переживает сохранение", async () => {
    const add = vi.fn().mockResolvedValue(pay());
    const tx = { id: "t1", occurred_on: "2026-12-02", amount_minor: 1234505, currency: "RUB", deleted: false };
    at("/admin/finance/payments/c1?from=invite&pay=1", { getPaymentClient: vi.fn().mockResolvedValue(card({ candidates: [tx] })), addClientPayment: add });
    fireEvent.change(await screen.findByLabelText("Сумма, рублей"), { target: { value: "1" } });
    fireEvent.click(screen.getByText("Создать запись оплаты"));
    expect((screen.getByLabelText("Сумма, рублей") as HTMLInputElement).value).toBe("12345,05");
    fireEvent.click(screen.getByText("Сохранить оплату"));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/admin/finance/payments/c1?from=invite"));
    expect(add.mock.calls[0][1]).toMatchObject({ fin_transaction_id: "t1" });
    expect(await screen.findByText("← Вернуться к приглашению")).toBeTruthy();
  });

  it("ссылка на карточку клиента есть только с разделом «Клиенты»", async () => {
    for (const sections of [["finance"], ["finance", "clients"]]) {
      session.sections = sections;
      at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card()) });
      await screen.findByText("История оплат");
      expect(screen.queryAllByRole("link", { name: "Карточка клиента" })).toHaveLength(sections.length - 1);
      cleanup();
    }
    session.sections = null;
  });

  it("до первой статьи форма говорит, что даты предварительные, после нее нет", async () => {
    for (const awaits_first_article of [true, false]) {
      at("/admin/finance/payments/c1?pay=1", { getPaymentClient: vi.fn().mockResolvedValue(card({ commerce: { ...row("c1", "awaiting_payment").commerce!, awaits_first_article } })) });
      await screen.findByLabelText("Сумма, рублей");
      expect(screen.queryAllByText(/даты предварительные/)).toHaveLength(awaits_first_article ? 1 : 0);
      cleanup();
    }
  });

  it("история: у связанной оплаты видны сумма и дата операции, расхождение выделено", async () => {
    const t = (amount_minor: number) => ({ id: "t", occurred_on: "2026-12-02", amount_minor, currency: "RUB", deleted: false });
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card({ payments: [pay({ link: "ok", transaction: t(4500000) }), pay({ id: "p2", link: "mismatch", transaction: t(100) })] })) });
    expect((await screen.findByText(/Подтверждена выпиской: операция 45\s000,00\s₽, 02.12.2026/)).className).not.toContain("crit");
    expect(screen.getByText(/Расхождение с выпиской: операция 1,00\s₽, 02.12.2026/).className).toContain("crit");
  });

  it("одна метка оплаты не прячет внесенный период и оплату дольше договора", () => {
    const paid = { ...noData, state: "paid" as const, period_from: "2026-12-05", period_to: "2027-01-04" };
    const wait = row("x", "awaiting_payment", { payment: paid });
    wait.commerce!.next_payment_on = "2026-12-01";
    expect(payBadge(wait)).toMatchObject({ label: "Ожидается оплата", note: "Платеж с 01.12.2026. Оплачен до 04.01.2027" });
    expect(payBadge(row("x", "free", { payment: paid })).note).toBe("Оплачен до 04.01.2027");
    expect(payBadge(row("x", "paid", { payment: paid })).note).toBeUndefined();
    const beyond = row("x", "paid");
    beyond.commerce!.paid_beyond_term_until = "2027-03-31";
    expect(payBadge(beyond).note).toContain("31.03.2027");
  });

  it("приостановленный клиент с долгом назван приостановленным, действующий без пометки", async () => {
    at("/admin/finance", { listPaymentClients: vi.fn().mockResolvedValue(listed([row("a", "overdue", { status: "suspended" }), row("b", "overdue", { status: "active" })])) });
    expect(await screen.findByText("Аккаунт: приостановлен")).toBeTruthy();
    expect(screen.queryByText("Аккаунт: активен")).toBeNull();
  });

  it("суммы: неизвестное названо, тестовые сайты в сумме названы", async () => {
    const business = { marked_count: 1, marked_minor: null, expected_missing: 2 };
    at("/admin/finance", { listPaymentClients: vi.fn().mockResolvedValue({ ...listed([row("a", "paid", { test: true })]),
      commerce: { paying: 2, mrr_minor: 0, avg_minor: null, price_missing: 2, expected_30d_minor: 0, internal: 0, business } }) });
    const tile = async (label: string) => (await screen.findByText(label)).parentElement?.textContent;
    expect(await tile("В месяц по тарифам")).toBe("В месяц по тарифамнет данныхБез цены: 2. Вместе с тестовыми сайтами");
    expect(await tile("Оплатили в этом месяце")).toBe("Оплатили в этом месяценет данных");
    expect(await tile("Ждем за 30 дней")).toBe("Ждем за 30 днейнет данныхБез цены: 2");
  });

  it("«Еще»: число у сверки складывает расхождения и приходы без периода, ожидание выписки не считает", async () => {
    const q = (total: number) => ({ total, items: [] });
    at("/admin/finance/more", { getReconciliation: vi.fn().mockResolvedValue({ waiting: q(7), no_period: q(2), mismatch: q(1) }), listLeadAttribution: vi.fn().mockResolvedValue({ enabled: false }) });
    expect(await screen.findByText("Проверить: 3")).toBeTruthy();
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
    expect(screen.getByText(/проверьте соседние даты/).textContent).toContain("только если совпали дата, валюта и сумма");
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

  it("тариф заменили без доплаты: видно в списке и на странице клиента, строка стоит выше оплаченных", async () => {
    const upgrade = { title: "Старт", price_minor: 1000000, articles_per_month: 8, new_articles_per_month: 21, changed_on: "2026-12-10" };
    const row = (id: string, commerce: object) => ({ id, name: `Клиент ${id}`, created_at: "2026-12-01T00:00:00Z", payment: { ...noData }, plan: { title: "Рост", kind: "paid" }, commerce: { finance_status: "paid", price_minor: 3000000, paid_until: "2027-01-01", ...commerce } });
    const list = normalizeFinClients({ total: 3, items: [row("c1", {}), row("c2", { upgrade }), row("c3", { finance_status: "overdue" })] });
    expect(list.items[1].commerce?.upgrade).toEqual(upgrade);
    // неполный ответ не показываем как догадку
    expect(normalizeFinClients({ total: 1, items: [row("c1", { upgrade: { title: "Старт" } })] }).items[0].commerce).not.toHaveProperty("upgrade");
    at("/admin/finance", { listPaymentClients: vi.fn().mockResolvedValue(list) });
    const table = await screen.findByRole("table", { name: "Клиенты" });
    const rows = [...table.querySelectorAll("tbody tr")].map((x) => (x.textContent ?? "").replace(/\u00a0|\u202f/g, " "));
    expect(rows.map((x) => /Клиент (c\d)/.exec(x)?.[1])).toEqual(["c3", "c2", "c1"]);
    const text = "Тариф без доплатыТариф заменили 10.12.2026. Оплачен «Старт»: 10 000 ₽, 8 статей в месяц. Сейчас 30 000 ₽, 21 статья в месяц.";
    expect(rows[1]).toContain(text);
    expect(rows[0] + rows[2]).not.toContain("без доплаты");
    cleanup();
    at("/admin/finance/payments/c1", { getPaymentClient: vi.fn().mockResolvedValue(card({ commerce: { ...list.items[1].commerce! } })) });
    expect(await screen.findByText(/^Тариф заменили 10\.12\.2026/)).toBeTruthy();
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

  const figures = (api: Partial<Api>) => render(<ApiProvider api={api as Api}><BusinessFinance /></ApiProvider>);

  it("отделяет покрытие от договоров и отметки от выписок независимо от страницы списка", async () => {
    const list = vi.fn().mockResolvedValue(data);
    figures({ listPaymentClients: list });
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
    figures({ listPaymentClients: vi.fn().mockResolvedValue(response) });
    expect(await screen.findByText(/неизвестных дат паузы пропущено договоров — 1/)).toBeTruthy();
    expect(screen.getByText("Долг на сегодня, оценка за весь срок").nextElementSibling?.textContent).toBe("нет данных");
    expect(screen.getByText(/день остановки не входят/)).toBeTruthy();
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
