import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeBankCode, normalizeBankIncome } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type BankIncome as Feed, type BankPick } from "../api/types";
import BankIncome, { bankProblem } from "./BankIncome";

const off: Feed = { server_ip: "192.0.2.7", configured: false, key_hint: "", linked: false, group: false, topic: null, code_pending: false, show_payer: false, error: null, ok_at: null, missed_since: null, accounts: [] };
const saved: Feed = { ...off, configured: true, key_hint: "…6789", accounts: [{ key: "k2", name: "Копилка", last4: "2222", error: null, picked: true, shown: true, notify: true }] };
const on: Feed = { ...saved, linked: true, ok_at: "2026-12-24T10:00:00Z" };
const CODE = { link: "https://t.me/echo_bot?start=bank-AbCdEfGhIjKlMnOpQrStUv", group_link: "https://t.me/echo_bot?startgroup=bank-AbCdEfGhIjKlMnOpQrStUv", expires_at: new Date(Date.now() + 30 * 60_000).toISOString() };

async function show(over: Record<string, unknown>, onReauth = vi.fn(), path = "/") {
  const api = {
    getBankIncome: vi.fn().mockResolvedValue(off),
    setBankToken: vi.fn().mockResolvedValue(saved),
    setBankShowPayer: vi.fn().mockResolvedValue({ ...on, show_payer: true }),
    issueBankCode: vi.fn().mockResolvedValue(CODE),
    testBankChat: vi.fn().mockResolvedValue({ sent: true }),
    removeBankIncome: vi.fn().mockResolvedValue(undefined),
    ...over,
  };
  render(<ApiProvider api={api as unknown as Api}><MemoryRouter initialEntries={[path]}><BankIncome botReady onReauth={onReauth} /></MemoryRouter></ApiProvider>);
  await waitFor(() => expect(screen.getByText(/^(Не подключены|Включены|Без сообщений|Есть ошибка)$/)).toBeTruthy());
  return api;
}

describe("админка: приходы на счет", () => {
  it("ссылка «Банк» из «Настроек» прокручивает к этой карточке", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    try {
      await show({}, vi.fn(), "/admin/telegram-bot#bank");
      await waitFor(() => expect(scroll).toHaveBeenCalled());
      expect((scroll.mock.contexts[0] as HTMLElement).getAttribute("aria-labelledby")).toBe("bi-h");
    } finally {
      delete (Element.prototype as Partial<Element>).scrollIntoView;
    }
  });

  it("токен сохраняется, поле исчезает, дальше предлагают чат", async () => {
    const api = await show({});
    expect(screen.getByLabelText("Токен Т-Банка").getAttribute("aria-describedby")).toBe("bi-token-h");
    expect(document.getElementById("bi-token-h")!.textContent).toContain("адрес сервера Echo AI 192.0.2.7");
    await userEvent.type(screen.getByLabelText("Токен Т-Банка"), "  t.secret-token-0123456789 ");
    await userEvent.click(screen.getByRole("button", { name: "Подключить банк" }));
    expect(api.setBankToken).toHaveBeenCalledWith("t.secret-token-0123456789");
    await screen.findByText(/Копилка, …2222/);
    expect(screen.queryByLabelText("Токен Т-Банка")).toBeNull();
    expect(document.body.innerHTML).not.toContain("secret-token");
    await userEvent.click(screen.getByRole("button", { name: "Подключить чат" }));
    expect((await screen.findByRole("link", { name: "В личный чат" })).getAttribute("href")).toBe(CODE.link);
    expect(screen.getByRole("link", { name: "В группу" }).getAttribute("href")).toBe(CODE.group_link);
  });

  it("отказ банка и просьба войти заново показаны, форма остается", async () => {
    const onReauth = vi.fn();
    const setBankToken = vi.fn().mockRejectedValueOnce(new ApiRequestError("bank_rejected", 400)).mockRejectedValueOnce(new ApiRequestError("reauth_required", 403));
    await show({ setBankToken }, onReauth);
    await userEvent.type(screen.getByLabelText("Токен Т-Банка"), "t.token-0123456789-abc");
    await userEvent.click(screen.getByRole("button", { name: "Подключить банк" }));
    await screen.findByText(/Банк не принял токен/);
    await userEvent.click(screen.getByRole("button", { name: "Подключить банк" }));
    await waitFor(() => expect(onReauth).toHaveBeenCalled());
    expect(screen.getByLabelText("Токен Т-Банка")).toBeTruthy();
  });

  it("ошибка банка не выглядит как «все хорошо»", async () => {
    await show({ getBankIncome: vi.fn().mockResolvedValue({ ...on, error: "rejected" }) });
    expect(screen.getByText("Есть ошибка")).toBeTruthy();
    expect(screen.getByText(/Банк не принимает токен/)).toBeTruthy();
  });

  it("после сохранения видно, сколько приходов прочитано", async () => {
    await show({ setBankToken: vi.fn().mockResolvedValue({ ...saved, checked: { incomes: 4, unclear: 1, shape: "операция {sum:number}" } }) });
    await userEvent.type(screen.getByLabelText("Токен Т-Банка"), "t.token-0123456789-abc");
    await userEvent.click(screen.getByRole("button", { name: "Подключить банк" }));
    await screen.findByText(/приходов за последние 7 дней 4/);
    expect(screen.getByText(/операция \{sum:number\}/)).toBeTruthy();
  });

  it("счета другой компании: видно, что чат надо подключить заново", async () => {
    const answer = { ...saved, linked: false, chat_dropped: true };
    await show({ setBankToken: async () => normalizeBankIncome(answer) });
    await userEvent.type(screen.getByLabelText("Токен Т-Банка"), "t.token-0123456789-abc");
    await userEvent.click(screen.getByRole("button", { name: "Подключить банк" }));
    await screen.findByText(/счета другой компании/);
    expect(normalizeBankIncome({ ...answer, chat_dropped: false }).chat_dropped).toBeUndefined();
  });

  it("непонятный ответ и сертификат банка названы по-разному", async () => {
    const setBankToken = vi.fn().mockRejectedValueOnce(new ApiRequestError("bank_tls", 502)).mockRejectedValueOnce(new ApiRequestError("bank_bad_answer", 502, { shape: "счета {x:number}" }));
    await show({ setBankToken });
    await userEvent.type(screen.getByLabelText("Токен Т-Банка"), "t.token-0123456789-abc");
    await userEvent.click(screen.getByRole("button", { name: "Подключить банк" }));
    await screen.findByText(/проверить сертификат банка/);
    await userEvent.click(screen.getByRole("button", { name: "Подключить банк" }));
    await screen.findByText(/счета \{x:number\}/);
  });

  it("счет с пометкой говорит, что именно не так", async () => {
    const accounts = [["Р", "1111", "refused"], ["Б", "2222", "bad_answer"], ["Налог", "", "refused"], ["С", "3333", "missing"]].map(([name, last4, error]) => ({ key: name, name, last4, error, picked: true, shown: true, notify: true }));
    await show({ setBankToken: vi.fn().mockResolvedValue({ ...saved, accounts, checked: { incomes: 0, unclear: 0, shape: "выписка {rows:number}" } }) });
    await userEvent.type(screen.getByLabelText("Токен Т-Банка"), "t.token-0123456789-abc");
    await userEvent.click(screen.getByRole("button", { name: "Подключить банк" }));
    await screen.findByText(/Р, …1111 \(банк не дает выписку/);
    expect(screen.getByText(/Б, …2222 \(не смогли разобрать выписку/)).toBeTruthy();
    expect(screen.getByText(/Налог \(банк не назвал номер счета/)).toBeTruthy();
    expect(screen.getByText(/С, …3333 \(счета больше нет/)).toBeTruthy();
    expect(screen.getByText(/Выписку по одному из счетов не смогли разобрать/)).toBeTruthy();
    expect(bankProblem({ ...saved, linked: true, error: "tls" })).toMatch(/сертификат банка/);
  });

  it("две беды сразу: названы обе", () => {
    const text = bankProblem({ ...on, error: "account_unclear" });
    expect(text).toContain("по одному из счетов");
    expect(text).toContain("не смогли разобрать");
  });

  it("имя плательщика выключено, включается галочкой; отключение спрашивает", async () => {
    const api = await show({ getBankIncome: vi.fn().mockResolvedValue(on) });
    const box = screen.getByRole("checkbox", { name: /Писать, кто заплатил/ }) as HTMLInputElement;
    expect(box.checked).toBe(false);
    await userEvent.click(box);
    expect(api.setBankShowPayer).toHaveBeenCalledWith(true);
    await userEvent.click(screen.getByRole("button", { name: "Отключить" }));
    expect(api.removeBankIncome).not.toHaveBeenCalled();
    expect(screen.getByText(/Токен банка будет стерт/)).toBeTruthy();
  });

  it("экран открывается с настоящим ответом сервера: checked в нем есть только после сохранения токена", async () => {
    // тела ответов bank_income.view и set_token, без демо-API: он этот разбор обходит
    const empty = { server_ip: "192.0.2.7", configured: false, key_hint: "", linked: false, group: false, topic: null, code_pending: false, show_payer: false, error: null, ok_at: null, missed_since: null, accounts: [] };
    const filled = { ...empty, configured: true, key_hint: "…6789", accounts: [{ key: "k2", name: "Копилка", last4: "2222", error: null, picked: true, shown: false, notify: true }] };
    const checked = { incomes: 4, unclear: 0, shape: "" };
    const answers = [empty, filled, { ...filled, checked }];
    const api = createHttpApi("https://api.example", (async () => new Response(JSON.stringify(answers.shift()), { status: 200, headers: { "Content-Type": "application/json" } })) as typeof fetch);
    expect(await api.getBankIncome()).toEqual(empty);
    expect(await api.getBankIncome()).toEqual(filled);
    expect(await api.setBankToken("t.token-0123456789-abc")).toEqual({ ...filled, checked });
  });

  it("получать, показывать и писать выбирают отдельно; пустой выбор не сохранить", async () => {
    const accounts = ["Налог", "ECHO AI", "Лида"].map((name, i) => ({ key: `k${i}`, name, last4: `000${i}`, error: i === 2 ? "refused" : null, picked: true, shown: true, notify: true }));
    const setBankAccounts = vi.fn(async (p: BankPick) => ({ ...on, accounts: accounts.map((a) => ({ ...a, picked: p.keys.includes(a.key), shown: p.show.includes(a.key), notify: p.notify.includes(a.key), error: p.notify.includes(a.key) ? a.error : null })) }));
    await show({ getBankIncome: vi.fn().mockResolvedValue({ ...on, accounts }), setBankAccounts });
    const box = (name: string, what: string) => screen.getByRole("checkbox", { name: new RegExp(`${name}.*: ${what}`) }) as HTMLInputElement;
    const button = () => screen.queryByRole("button", { name: "Сохранить выбор" }) as HTMLButtonElement | null;
    await screen.findByText(/Лида, …0002 \(банк не дает/);
    expect(button()).toBeNull();
    for (const name of ["Налог", "ECHO AI", "Лида"]) await userEvent.click(box(name, "показывать"));
    expect(button()!.disabled).toBe(true);
    await userEvent.click(box("ECHO AI", "показывать"));
    await userEvent.click(box("Лида", "писать"));
    expect(screen.queryByText(/отчеты будут неполными/)).toBeNull();
    await userEvent.click(button()!);
    await waitFor(() => expect(button()).toBeNull());
    expect(setBankAccounts).toHaveBeenLastCalledWith({ keys: ["k0", "k1", "k2"], show: ["k1"], notify: ["k0", "k1"] });
    expect([box("Лида", "получать").checked, box("Лида", "показывать").checked, box("Лида", "писать").checked]).toEqual([true, false, false]);
    expect(screen.queryByText(/банк не дает/)).toBeNull();
    await userEvent.click(box("ECHO AI", "получать"));
    expect(screen.getByText(/отчеты будут неполными/)).toBeTruthy();
    for (const name of ["Налог", "ECHO AI"]) await userEvent.click(box(name, "писать"));
    await userEvent.click(button()!);
    expect(await screen.findByText("Без сообщений")).toBeTruthy();
  });

  it("выбор уходит на сервер тремя списками; прежний ответ сервера читается как один выбор на все", async () => {
    const sent: unknown[] = [];
    const answer = { ...saved, accounts: [{ key: "k2", name: "Копилка", last4: "2222", error: null, picked: false }] };
    const api = createHttpApi("https://api.example", (async (_url: unknown, init?: RequestInit) => {
      sent.push(JSON.parse(String(init?.body)));
      return new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } });
    }) as typeof fetch);
    const got = await api.setBankAccounts({ keys: ["a"], show: ["a", "b"], notify: [] });
    expect(sent).toEqual([{ keys: ["a"], show: ["a", "b"], notify: [] }]);
    expect(got.accounts[0]).toMatchObject({ picked: false, shown: false, notify: false });
  });

  it("тема группы: указать, ошибиться, вернуть общий чат", async () => {
    const group = { ...on, group: true };
    const setBankTopic = vi.fn().mockRejectedValueOnce(new ApiRequestError("topic_other_group", 409)).mockResolvedValueOnce({ ...group, topic: 77 }).mockResolvedValueOnce(group);
    await show({ getBankIncome: vi.fn().mockResolvedValue(group), setBankTopic });
    expect(screen.getByText("Бот пишет в общий чат группы.")).toBeTruthy();
    expect(screen.getByText(/увидят все участники группы/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Указать тему" }));
    await userEvent.type(screen.getByLabelText("Ссылка на тему"), " https://t.me/c/1234567890/77 ");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить тему" }));
    await screen.findByText(/ведет в другую группу/);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить тему" }));
    await screen.findByText("Бот пишет в тему № 77 группы.");
    expect(setBankTopic).toHaveBeenLastCalledWith("https://t.me/c/1234567890/77");
    await userEvent.click(screen.getByRole("button", { name: "Сменить тему" }));
    await userEvent.click(screen.getByRole("button", { name: "Писать в общий чат" }));
    await screen.findByText("Бот пишет в общий чат группы.");
    expect(setBankTopic).toHaveBeenLastCalledWith("");
  });

  it("личный чат темы не предлагает, потерянная тема названа", async () => {
    await show({ getBankIncome: vi.fn().mockResolvedValue(on) });
    expect(screen.getByText("Бот пишет в личный чат.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Указать тему" })).toBeNull();
    expect(screen.queryByText(/увидят все участники/)).toBeNull();
    expect(bankProblem({ ...on, group: true, topic: 77, error: "topic" })).toMatch(/Приходы ждут/);
    expect(bankProblem({ ...on, group: true, error: "telegram" })).toMatch(/боту разрешено писать/);
  });

  it("чат отключили: сказано, с какого времени приходы не придут", async () => {
    const cut = normalizeBankIncome({ ...saved, missed_since: "2026-12-26T11:05:00Z" });
    await show({ getBankIncome: vi.fn().mockResolvedValue(cut) });
    expect(screen.getByText(/Приходы с 26\.12\.2026, 14:05 МСК в Telegram не придут/)).toBeTruthy();
  });

  it("чата еще не было: о пропуске не говорим", async () => {
    await show({ getBankIncome: vi.fn().mockResolvedValue(saved) });
    expect(screen.queryByText(/в Telegram не придут/)).toBeNull();
  });

  it("чужой вид ответа сервера не принимается", () => {
    expect(() => normalizeBankCode({ ...CODE, group_link: "https://evil.example/?startgroup=bank-a" })).toThrow();
    expect(normalizeBankCode(CODE)).toEqual(CODE);
    expect(() => normalizeBankIncome({})).toThrow();
    expect(() => normalizeBankCode({ link: "https://evil.example/?start=bank-a", expires_at: "x" })).toThrow();
  });
});
