import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api } from "../api/types";
import Profitability from "./Profitability";
import type { ProfitabilityReport } from "./profitabilityTypes";

const report = (scenario = false): ProfitabilityReport => ({
  month: "2026-12", today: "2026-12-19", through: "2026-12-19", by_articles: scenario,
  organizations: [], grouping_until: "2026-12-19T13:00:00+03:00",
  sites: [{
    organization_id: null, organization_state: "missing", id: "c1", name: "Проект 1", site_url: null, articles: 2, accrued_minor: 1900, covered_minor: 1000,
    accrual_state: "estimated", marked_minor: 9300, direct_minor: 2000, models_minor: null, unknown_probes: 0,
    conflict: false, margin_minor: -100, share_minor: scenario ? 125 : null, result_minor: scenario ? -225 : null,
  }],
  entries: [{
    id: "cost1", client_id: "c1", kind: "work", state: "document", occurred_on: "2026-12-02",
    amount_minor: 2000, model_name: null, tokens_in: null, tokens_out: null,
  }],
  transactions: [{ id: "tx1", client_id: "c1", occurred_on: "2026-12-02", amount_minor: 2000 }],
  subscription_minor: 125, allocated_minor: scenario ? 125 : null, direct_minor: 2000,
});

function show(over: Partial<Api> = {}, path = "/") {
  const api = {
    getProfitability: vi.fn(async (_month: string, allocate: boolean) => report(allocate)),
    recordSiteCost: vi.fn().mockResolvedValue({ id: "cost1" }),
    voidSiteCost: vi.fn().mockResolvedValue({ id: "cost1" }),
    ...over,
  };
  render(<ApiProvider api={api as Api}><MemoryRouter initialEntries={[path]}><Profitability /></MemoryRouter></ApiProvider>);
  return api;
}

describe("Прибыльность", () => {
  it("месяц берется из адреса, чужой и будущий не принимаются", async () => {
    for (const [path, month] of [["/?month=2026-11", "2026-11"], ["/?month=2999-01", ""], ["/?month=x", ""], ["/", ""]]) {
      const api = show({}, path);
      await waitFor(() => expect(api.getProfitability).toHaveBeenCalledWith(month, false));
      cleanup();
    }
  });

  it("закрытый раздел не показывает суммы", async () => {
    show({ getProfitability: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    expect(await screen.findByText("Раздел закрыт")).toBeTruthy();
    expect(screen.queryByText("Внести расход")).toBeNull();
  });

  it("сценарий по статьям меняет только запрос отчета", async () => {
    const api = show();
    const checkbox = await screen.findByRole("checkbox", { name: /долю подписки/ });
    expect(screen.getByText(/Затраты на модели: нет данных/)).toBeTruthy();
    expect(screen.getByText(/^-1,00\s₽/)).toBeTruthy();
    expect(screen.queryByText("До налогов по сценарию")).toBeNull();
    fireEvent.click(checkbox);
    expect(await screen.findByText(/^-2,25\s₽/)).toBeTruthy();
    expect(api.getProfitability).toHaveBeenLastCalledWith("", true);
    expect(api.recordSiteCost).not.toHaveBeenCalled();
    expect(api.voidSiteCost).not.toHaveBeenCalled();
  });

  it("передает копейки и номер операции, блокирует повторный ввод по ответу сервера", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("duplicate_cost", 409));
    show({ recordSiteCost: save });
    fireEvent.click(await screen.findByText("Внести расход"));
    const submit = screen.getByRole("button", { name: "Записать расход" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Проект"), { target: { value: "c1" } });
    fireEvent.change(screen.getByLabelText("Сумма в рублях"), { target: { value: "35,16" } });
    fireEvent.change(screen.getByLabelText("Номер операции поставщика"), { target: { value: "invoice-17" } });
    fireEvent.click(submit);
    expect(await screen.findByText(/уже использованы/)).toBeTruthy();
    expect(save).toHaveBeenCalledWith(expect.objectContaining({ client_id: "c1", amount_minor: 3516, operation_key: "invoice-17" }));
  });

  it("требует подтвердить похожий расход и отменяет подтверждение при изменении формы", async () => {
    const save = vi.fn()
      .mockRejectedValueOnce(new ApiRequestError("similar_cost", 409))
      .mockRejectedValueOnce(new ApiRequestError("similar_cost", 409))
      .mockResolvedValueOnce({ id: "cost2" });
    const api = show({ recordSiteCost: save });
    fireEvent.click(await screen.findByText("Внести расход"));
    fireEvent.change(screen.getByLabelText("Проект"), { target: { value: "c1" } });
    fireEvent.change(screen.getByLabelText("Дата расхода"), { target: { value: "2026-12-02" } });
    fireEvent.change(screen.getByLabelText("Сумма в рублях"), { target: { value: "20" } });
    const key = screen.getByLabelText("Номер операции поставщика");
    fireEvent.change(key, { target: { value: "invoice-17" } });
    fireEvent.click(screen.getByText("Записать расход"));
    expect((await screen.findByText(/Возможный повтор/)).textContent).toContain("списания за три дня до и после");
    expect(save).toHaveBeenCalledTimes(1);
    expect(save.mock.calls[0][0].confirm_similar).toBeUndefined();
    expect(api.getProfitability).toHaveBeenCalledTimes(1);
    fireEvent.change(key, { target: { value: "invoice-18" } });
    expect(screen.queryByText("Подтвердить отдельный расход")).toBeNull();
    fireEvent.click(screen.getByText("Записать расход"));
    fireEvent.click(await screen.findByText("Подтвердить отдельный расход"));
    expect(save.mock.calls[1][0].confirm_similar).toBeUndefined();
    expect(save).toHaveBeenLastCalledWith({ ...save.mock.calls[1][0], operation_key: "invoice-18", confirm_similar: true });
    await waitFor(() => expect(api.getProfitability).toHaveBeenCalledTimes(2));
  });

  it("просит сверить документы до и после списания и сбрасывает подтверждение при смене операции", async () => {
    const data = report();
    data.transactions[0].occurred_on = "2026-12-03";
    const save = vi.fn().mockRejectedValueOnce(new ApiRequestError("similar_cost", 409))
      .mockRejectedValueOnce(new ApiRequestError("similar_cost", 409)).mockResolvedValueOnce({ id: "cost2" });
    show({ getProfitability: async () => data, recordSiteCost: save });
    fireEvent.click(await screen.findByText("Внести расход"));
    fireEvent.change(screen.getByLabelText("Проект"), { target: { value: "c1" } });
    const statement = screen.getByLabelText("Операция для сверки");
    fireEvent.change(statement, { target: { value: "tx1" } });
    fireEvent.change(screen.getByLabelText("Номер операции поставщика"), { target: { value: "invoice-18" } });
    fireEvent.click(screen.getByText("Записать расход"));
    expect((await screen.findByText(/документы за три дня до и после списания/)).textContent)
      .toContain("Если даты различаются, связать записи нельзя");
    fireEvent.change(statement, { target: { value: "" } });
    expect(screen.queryByText("Подтвердить отдельный расход")).toBeNull();
    fireEvent.change(statement, { target: { value: "tx1" } });
    fireEvent.click(screen.getByText("Записать расход"));
    fireEvent.click(await screen.findByText("Подтвердить отдельный расход"));
    expect(save.mock.calls[1][0].confirm_similar).toBeUndefined();
    expect(save).toHaveBeenLastCalledWith({ ...save.mock.calls[1][0], fin_transaction_id: "tx1", confirm_similar: true });
  });

  it("связывает запись с выпиской только после выбора и подтверждения", async () => {
    const api = show();
    fireEvent.click(await screen.findByText("Сверить"));
    fireEvent.change(screen.getByLabelText("Совпадающая операция"), { target: { value: "tx1" } });
    expect(api.recordSiteCost).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Подтвердить связь"));
    await waitFor(() => expect(api.recordSiteCost).toHaveBeenCalledWith({ existing_cost_id: "cost1", fin_transaction_id: "tx1" }));
  });

  it("аннулирование требует отдельного подтверждения, затем запрашивается новая сводка", async () => {
    const api = show();
    fireEvent.click(await screen.findByText("Аннулировать"));
    expect(api.voidSiteCost).not.toHaveBeenCalled();
    expect(screen.getByText(/потребуется новый номер операции/)).toBeTruthy();
    fireEvent.click(screen.getByText("Подтвердить аннулирование"));
    expect(api.voidSiteCost).toHaveBeenCalledWith("cost1");
    await waitFor(() => expect(api.getProfitability).toHaveBeenCalledTimes(2));
  });

  it("сводит только неизменный состав и оставляет сайты с перерывом или без связи отдельно", async () => {
    const data = report();
    const first = data.sites[0];
    data.sites = [
      { ...first, organization_id: "org", organization_state: "linked" },
      { ...first, id: "c2", name: "Проект 2", organization_id: "org", organization_state: "linked", direct_minor: null },
      { ...first, id: "c3", name: "Проект 3", organization_state: "changed" },
      { ...first, id: "c4", name: "Проект 4" },
    ];
    data.organizations = [{
      id: "org", label: "Компания", site_ids: ["c1", "c2"], articles: 4, marked_minor: 18600,
      accrued_minor: 3800, covered_minor: 2000, direct_minor: null, models_minor: null,
      unknown_probes: 0, conflict: false, margin_minor: null, share_minor: null, result_minor: null,
    }];
    const api = show({ getProfitability: vi.fn().mockResolvedValue(data) });
    fireEvent.click(await screen.findByRole("checkbox", { name: /по организациям/ }));
    expect(screen.getByText(/Оценка до налогов по/)).toBeTruthy();
    expect(screen.getByText(/Состав проверен на .*13:00/)).toBeTruthy();
    const grouped = within(screen.getByRole("table", { name: "По организациям" }));
    expect(grouped.getByText("Компания")).toBeTruthy();
    expect(grouped.getByText(/38,00\s₽/)).toBeTruthy();
    expect(grouped.getAllByText("нет данных").length).toBeGreaterThanOrEqual(2);
    expect(grouped.queryByText("Доля подписки")).toBeNull();
    const rest = within(screen.getByRole("table", { name: "По сайтам" }));
    expect(rest.queryByText("Проект 1")).toBeNull();
    expect(rest.getByText("Проект 3")).toBeTruthy();
    expect(rest.getByText("Проект 4")).toBeTruthy();
    expect(rest.getByText(/Привязка менялась/)).toBeTruthy();
    expect(rest.getByText("Нет подтвержденной организации")).toBeTruthy();
    expect(api.getProfitability).toHaveBeenCalledTimes(1);
    expect(api.recordSiteCost).not.toHaveBeenCalled();
  });
});

function choose(name: string, value: string) {
  fireEvent.change(screen.getByLabelText(name, { exact: true }), { target: { value } });
}

async function startWithBankOperation() {
  fireEvent.click(await screen.findByRole("button", { name: "Внести расход" }));
  choose("Проект", "c1");
  choose("Операция для сверки", "tx1");
}

const link = () => screen.getByRole<HTMLButtonElement>("button", { name: "Связать с выпиской" });

describe("Сверка расходов с выпиской при вводе", () => {
  it("предлагает только активные несвязанные записи нужного проекта, даты и суммы", async () => {
    const data = report();
    const saved = data.entries[0];
    data.entries.push(
      { ...saved, id: "earlier", occurred_on: "2026-12-01" },
      { ...saved, id: "shared", client_id: null, kind: "claude" },
      { ...saved, id: "voided", state: "void" },
      { ...saved, id: "matched", state: "matched" },
      { ...saved, id: "other-sum", amount_minor: 130 },
    );
    const api = show({ getProfitability: vi.fn().mockResolvedValue(data) });
    await startWithBankOperation();
    const candidates = screen.getByLabelText<HTMLSelectElement>("Расход для связи с выпиской");
    expect(Array.from(candidates.options, (option) => option.value)).toEqual(["", "cost1"]);
    expect(link().disabled).toBe(true);
    expect(screen.queryByLabelText("Номер операции поставщика")).toBeNull();
    choose("Расход для связи с выпиской", "cost1");
    fireEvent.click(link());
    expect(api.recordSiteCost).toHaveBeenCalledExactlyOnceWith({ existing_cost_id: "cost1", fin_transaction_id: "tx1" });
    await waitFor(() => expect(api.getProfitability).toHaveBeenCalledTimes(2));
  });

  it("после конфликта на открытой вкладке перечитывает журнал и ожидает явного выбора", async () => {
    const load = vi.fn().mockResolvedValue(report()).mockResolvedValueOnce({ ...report(), entries: [] });
    const save = vi.fn().mockResolvedValue({ id: "cost1" }).mockRejectedValueOnce(new ApiRequestError("cost_link_required", 409));
    show({ getProfitability: load, recordSiteCost: save });
    await startWithBankOperation();
    choose("Номер операции поставщика", "invoice-002");
    fireEvent.click(screen.getByRole("button", { name: "Записать расход" }));
    expect(await screen.findByLabelText("Расход для связи с выпиской")).toBeTruthy();
    expect(link().disabled).toBe(true);
    expect(save).toHaveBeenCalledTimes(1);
    choose("Расход для связи с выпиской", "cost1");
    fireEvent.click(link());
    expect(save).toHaveBeenLastCalledWith({ existing_cost_id: "cost1", fin_transaction_id: "tx1" });
    await waitFor(() => expect(load).toHaveBeenCalledTimes(3));
  });

  it("после подтверждения входа не связывает расход автоматически", async () => {
    const save = vi.fn().mockResolvedValue({ id: "cost1" }).mockRejectedValueOnce(new ApiRequestError("reauth_required", 403));
    const verify = vi.fn().mockResolvedValue({});
    const api = show({ recordSiteCost: save, totpVerify: verify });
    await startWithBankOperation();
    choose("Расход для связи с выпиской", "cost1");
    fireEvent.click(link());
    const code = await screen.findByLabelText("Код из приложения");
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(screen.queryByLabelText("Код из приложения")).toBeNull());
    expect(verify).toHaveBeenCalledExactlyOnceWith("123456");
    expect(save).toHaveBeenCalledTimes(1);
    fireEvent.click(link());
    expect(save).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(api.getProfitability).toHaveBeenCalledTimes(2));
  });
});
