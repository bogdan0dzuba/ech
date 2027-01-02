import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AiPanelAdmin, type AiPanelDraft, type AiProbeState, type Api } from "../api/types";
import { normalizeAiPanel, normalizeAiProbe } from "../api/aiProbe";
import AiProbe from "./AiProbe";
import { afterLaunch, blocker, firstPick, issueText, price, sameAsNow, waiting } from "./aiProbeModel";

const RAW = {
  mode: "live", live: false, launched: false, per_month: 1, budget_short: false, clients: 2, client_month_cap_kop: 45_500,
  limits: {}, effective: { total_month: 0 }, spent: { live: { month_kop: 0, day_kop: 0 }, fake: { month_kop: 7, day_kop: 7 } },
  systems: [
    { system: "alice", kind: "search", title: "Алиса AI", key: "ok", key_url: "https://searchapi.example/v2", key_model: "каталог", chosen: false, client_kop: 11_684 },
    { system: "perplexity", kind: "search", title: "Perplexity", key: "missing", key_url: "https://router.example/v1", key_model: "perplexity/sonar", chosen: false, client_kop: 9_108 },
    { system: "gigachat", kind: "model", title: "ГигаЧат", key: "ok", key_url: "https://giga.example/v1", key_model: "giga", chosen: false, client_kop: 713 },
  ],
  client_list: [
    { id: "a", name: "Альфа", site: "https://alfa.example/", approved: true, draft: false, last_done: "2026-12-20T10:00:00+00:00" },
    { id: "b", name: "Бета", site: "https://beta.example", approved: false, draft: false, last_done: null },
  ],
};
const STATE = normalizeAiProbe(RAW);
const DRAFT: AiPanelDraft = {
  version: 1, brands: [], domains: ["beta.example"], competitors: [{ label: "Гамма", names: ["Гамма"], domains: [] }],
  problems: [{ code: "no_brand", key: null, keys: [], value: null }], warnings: [],
  questions: [{ key: "g01", kind: "general", text: "Как выбрать исполнителя?" }, { key: "b01", kind: "branded", text: "Что известно о сайте beta.example?" }],
};

function open(over: Partial<Record<keyof Api, unknown>> = {}, state: AiProbeState = STATE) {
  const api = { getAiProbe: vi.fn().mockResolvedValue(state), ...over };
  render(<ApiProvider api={api as unknown as Api}><MemoryRouter><AiProbe /></MemoryRouter></ApiProvider>);
  return api;
}
const launchButton = () => screen.findByRole("button", { name: /^(Включить|Изменить) замер/ }) as Promise<HTMLButtonElement>;

describe("цена и условия включения", () => {
  it("сумма до копейки как на сервере: замеры, клиенты, выбранные системы", () => {
    expect(price(STATE, ["alice", "gigachat"], 1)).toEqual({ client: 12_397, month: 24_794 });
    expect(price(STATE, ["alice", "gigachat"], 2)).toEqual({ client: 24_794, month: 49_588 });
  });

  it("отмечает выбранное раньше, а без него нейросети с ключом", () => {
    expect(firstPick(STATE)).toEqual(["alice", "gigachat"]);
    expect(firstPick({ ...STATE, systems: STATE.systems.map((s) => ({ ...s, chosen: s.system === "perplexity" })) })).toEqual(["perplexity"]);
  });

  it("называет первую причину, почему включить нельзя", () => {
    expect(blocker(STATE, ["alice"], 1)).toBeNull();
    expect(blocker({ ...STATE, server_on: false }, ["alice"], 1)).toContain("выключен на сервере");
    expect(blocker(STATE, [], 1)).toContain("Отметьте");
    expect(blocker(STATE, ["alice", "perplexity"], 1)).toBe("Нужен ключ: Perplexity.");
    expect(blocker({ ...STATE, client_cap_kop: 12_396 }, ["alice", "gigachat"], 1)).toContain("Дороже предела 124 ₽");
    expect(blocker({ ...STATE, client_cap_kop: 12_397 }, ["alice", "gigachat"], 1)).toBeNull();
    expect(blocker({ ...STATE, clients: 0 }, ["alice"], 1)).toContain("Утвердите вопросы");
  });

  it("не обещает ответы за два дня, если часть суммы уже потрачена", () => {
    expect(afterLaunch({ ...STATE, spent_kop: 0 })).toContain("за один-два дня");
    expect(afterLaunch({ ...STATE, spent_kop: 508 })).toContain("уже потраченные 6 ₽");
    expect(afterLaunch({ ...STATE, spent_kop: 508 })).not.toContain("один-два дня");
  });

  it("включено, но ключ не подошел: говорит, кого не спрашиваем", async () => {
    const on: AiProbeState = { ...STATE, launched: true, server_on: true, systems: STATE.systems.map((s) => ({ ...s, chosen: s.system === "alice", key: s.system === "alice" ? "failed" : s.key })) };
    open({}, on);
    expect(await screen.findByText("Ждет ключ")).toBeTruthy();
    expect(screen.getByText(/Не спрашиваем: Алиса AI/)).toBeTruthy();
    expect(screen.queryByText("Замер идет")).toBeNull();
    expect(screen.queryByText("Так и работает сейчас.")).toBeNull();
    expect(waiting({ ...on, launched: false })).toEqual([]);
  });

  it("подтверждать нечего, только если на экране то, что идет", () => {
    const on: AiProbeState = { ...STATE, launched: true, systems: STATE.systems.map((s) => ({ ...s, chosen: s.system === "alice" })) };
    expect(sameAsNow(on, ["alice"], 1)).toBe(true);
    expect(sameAsNow(on, ["alice"], 2)).toBe(false);
    expect(sameAsNow(on, ["gigachat"], 1)).toBe(false);
    expect(sameAsNow({ ...on, budget_short: true }, ["alice"], 1)).toBe(false);
    expect(sameAsNow({ ...on, launched: false }, ["alice"], 1)).toBe(false);
  });
});

describe("разбор ответа", () => {
  it("нечитаемая сумма это сбой, а не ноль", () => {
    for (const broken of [{ clients: "2" }, { client_month_cap_kop: null }, { effective: {} }, { per_month: 3 }, { systems: [{ ...RAW.systems[0], client_kop: 1.5 }] }, { client_list: null }]) {
      expect(() => normalizeAiProbe({ ...RAW, ...broken })).toThrow(ApiRequestError);
    }
    expect(normalizeAiProbe({ ...RAW, mode: "fake" }).server_on).toBe(false);
  });

  it("конкурентов не теряет: они уходят обратно при сохранении названий", () => {
    const raw = { approved: null, versions: 1, draft: { ...DRAFT, status: "draft", warnings: [{ code: "near_duplicate", keys: ["g01", "b01"], similarity: 0.9 }], problems: [{ code: "no_brand" }] } };
    const { draft } = normalizeAiPanel(raw);
    expect(draft?.competitors).toEqual(DRAFT.competitors);
    expect(draft?.warnings[0].keys).toEqual(["g01", "b01"]);
    expect(() => normalizeAiPanel({ ...raw, draft: { ...raw.draft, competitors: [{ names: [] }] } })).toThrow(ApiRequestError);
  });

  it("замечания словами, с номером вопроса с экрана", () => {
    expect(issueText({ code: "pii", key: "b01", keys: [], value: null }, DRAFT.questions)).toBe("Вопрос 2: есть личные данные.");
    expect(issueText({ code: "near_duplicate", key: null, keys: ["g01", "b01"], value: null }, DRAFT.questions)).toBe("Вопросы 1 и 2 почти об одном.");
    expect(issueText({ code: "brand_doubtful", key: null, keys: [], value: "Монтаж окон" }, DRAFT.questions)).toContain("«Монтаж окон»");
  });
});

describe("экран «Замер нейросетей»", () => {
  it("включает выбранное с той суммой, что на кнопке", async () => {
    const launchAiProbe = vi.fn().mockResolvedValue({ ...STATE, launched: true, limit_kop: 24_794, systems: STATE.systems.map((s) => ({ ...s, chosen: s.system !== "perplexity" })) });
    open({ launchAiProbe });
    const button = await launchButton();
    expect(button.textContent).toBe("Включить замер: до 248 ₽ в месяц");
    expect(screen.getByText(/^На клиента до/).textContent).toBe("На клиента до 124 ₽ в месяц, на 2 клиентов с утвержденными вопросами до 248 ₽.");
    await userEvent.click(button);
    expect(launchAiProbe).toHaveBeenCalledWith({ systems: ["alice", "gigachat"], per_month: 1, month_kop: 24_794 });
    expect(await screen.findByText("Замер идет")).toBeTruthy();
    expect(screen.getByText("Так и работает сейчас.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^(Включить|Изменить) замер/ })).toBeNull();
  });

  it("на сервере выключено: кнопка закрыта и сказано почему, готовиться можно", async () => {
    open({}, { ...STATE, server_on: false });
    expect((await launchButton()).disabled).toBe(true);
    expect(screen.getByText(/Платный замер выключен на сервере/)).toBeTruthy();
    expect(screen.getByText("Платных вопросов нет, деньги не тратятся.")).toBeTruthy();
  });

  it("включенный замер при выключенном сервере не назван идущим и его можно остановить", async () => {
    const stopAiProbe = vi.fn().mockResolvedValue({ ...STATE, server_on: false });
    open({ stopAiProbe }, { ...STATE, launched: true, server_on: false });
    expect(await screen.findByText("Остановлен на сервере")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Остановить замер" }));
    expect(await screen.findByText("Выключен")).toBeTruthy();
    expect(stopAiProbe).toHaveBeenCalledTimes(1);
  });

  it("сумма разошлась с сервером: говорит об этом и показывает новую, выбор на месте", async () => {
    const getAiProbe = vi.fn().mockResolvedValueOnce(STATE).mockResolvedValue({ ...STATE, clients: 3 });
    open({ getAiProbe, launchAiProbe: vi.fn().mockRejectedValue(new ApiRequestError("changed", 409)) });
    await launchButton();
    await userEvent.click(screen.getByRole("checkbox", { name: /ГигаЧат/ }));
    await userEvent.click(await launchButton());
    expect(await screen.findByText(/Сумма изменилась/)).toBeTruthy();
    await waitFor(() => expect(screen.getByRole("button", { name: "Включить замер: до 351 ₽ в месяц" })).toBeTruthy());
    expect((screen.getByRole("checkbox", { name: /ГигаЧат/ }) as HTMLInputElement).checked).toBe(false);
  });

  it("без ключа подсказывает, что куда вписать", async () => {
    open();
    await userEvent.click(await screen.findByRole("checkbox", { name: /Perplexity/ }));
    expect(screen.getByText("Нужен ключ: Perplexity.")).toBeTruthy();
    expect(screen.getByText("perplexity/sonar")).toBeTruthy();
    expect(screen.getByRole("link", { name: "«Ключах ИИ»" }).getAttribute("href")).toBe("/admin/ai-keys");
  });

  it("денег на всех не хватает: предупреждает и снова дает подтвердить", async () => {
    open({}, { ...STATE, launched: true, budget_short: true, limit_kop: 11_684, systems: STATE.systems.map((s) => ({ ...s, chosen: s.system === "alice" })) });
    expect(await screen.findByText(/Прежней суммы на всех не хватит/)).toBeTruthy();
    expect((await launchButton()).textContent).toBe("Изменить замер: до 234 ₽ в месяц");
  });
});

describe("вопросы клиента", () => {
  const row = async (name: string) => (await screen.findByText(name)).closest("details") as HTMLElement;
  const unfold = async (name: string) => {
    const r = await row(name);
    await userEvent.click(r.querySelector("summary") as HTMLElement);
    return within(r);
  };

  it("подготовить, вписать название, утвердить: сумма на экране обновляется", async () => {
    const panel = (draft: AiPanelDraft | null, approved: AiPanelDraft | null = null): AiPanelAdmin => ({ draft, approved });
    const good = { ...DRAFT, brands: ["Бета"], problems: [] };
    const api = open({
      getAiProbe: vi.fn().mockResolvedValueOnce(STATE).mockResolvedValue({ ...STATE, clients: 3 }),
      getAiPanel: vi.fn().mockResolvedValue(panel(null)),
      startAiPanel: vi.fn().mockResolvedValue(panel(DRAFT)),
      setAiPanelBrands: vi.fn().mockResolvedValue(panel(good)),
      approveAiPanel: vi.fn().mockResolvedValue(panel(null, good)),
    });
    const r = await unfold("Бета");
    await userEvent.click(await r.findByRole("button", { name: "Подготовить вопросы" }));
    expect(await r.findByText(/Впишите название компании/)).toBeTruthy();
    expect((r.getByRole("button", { name: "Утвердить вопросы" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.type(r.getByLabelText("Как называют компанию"), " Бета \n\n");
    await userEvent.click(r.getByRole("button", { name: "Сохранить названия" }));
    await waitFor(() => expect(api.setAiPanelBrands).toHaveBeenCalledWith("b", ["Бета"], expect.objectContaining({ domains: ["beta.example"], competitors: DRAFT.competitors })));
    await waitFor(() => expect((r.getByRole("button", { name: "Утвердить вопросы" }) as HTMLButtonElement).disabled).toBe(false));
    await userEvent.click(r.getByRole("button", { name: "Утвердить вопросы" }));
    expect(await r.findByRole("button", { name: "Изменить" })).toBeTruthy();
    expect(await screen.findByRole("button", { name: "Включить замер: до 372 ₽ в месяц" })).toBeTruthy();
  });

  it("несохраненную правку вопроса утвердить нельзя; убрать можно только вопрос о компании", async () => {
    const good = { ...DRAFT, brands: ["Бета"], problems: [] };
    const setAiPanelQuestion = vi.fn().mockResolvedValue({ draft: good, approved: null });
    open({ getAiPanel: vi.fn().mockResolvedValue({ draft: good, approved: null }), setAiPanelQuestion });
    const r = await unfold("Бета");
    expect(await r.findByRole("button", { name: "Убрать вопрос 2" })).toBeTruthy();
    expect(r.queryByRole("button", { name: "Убрать вопрос 1" })).toBeNull();
    await userEvent.click(r.getByRole("button", { name: "Изменить вопрос 1" }));
    expect((r.getByRole("button", { name: "Утвердить вопросы" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.type(r.getByRole("textbox", { name: "Вопрос 1" }), " Коротко.");
    await userEvent.click(r.getByRole("button", { name: "Сохранить" }));
    expect(setAiPanelQuestion).toHaveBeenCalledWith("b", "g01", "Как выбрать исполнителя? Коротко.");
  });

  it("добавить вопрос: вид выбирает человек, до добавления утвердить нельзя, отказ текст не теряет", async () => {
    const good = { ...DRAFT, brands: ["Бета"], problems: [] };
    const more = { ...good, questions: [...good.questions, { key: "x01", kind: "branded" as const, text: "Стоит ли обращаться в Бету?" }] };
    const addAiPanelQuestion = vi.fn().mockRejectedValueOnce(new ApiRequestError("too_many_questions", 422)).mockResolvedValue({ draft: more, approved: null });
    open({ getAiPanel: vi.fn().mockResolvedValue({ draft: good, approved: null }), addAiPanelQuestion });
    const r = await unfold("Бета");
    await userEvent.click(await r.findByRole("button", { name: "Добавить вопрос" }));
    const add = () => r.getByRole("button", { name: "Добавить" }) as HTMLButtonElement;
    expect(add().disabled).toBe(true);
    expect((r.getByRole("button", { name: "Утвердить вопросы" }) as HTMLButtonElement).disabled).toBe(true);
    expect((r.getByRole("button", { name: "Изменить вопрос 1" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.type(r.getByRole("textbox", { name: "Новый вопрос" }), " Стоит ли обращаться в Бету? ");
    await userEvent.click(r.getByLabelText(/^О компании/));
    await userEvent.click(add());
    expect(await r.findByText(/уже 30 вопросов/)).toBeTruthy();
    expect((r.getByRole("textbox", { name: "Новый вопрос" }) as HTMLTextAreaElement).value).toBe(" Стоит ли обращаться в Бету? ");
    await userEvent.click(add());
    expect(await r.findByText("Стоит ли обращаться в Бету?")).toBeTruthy();
    expect(addAiPanelQuestion).toHaveBeenLastCalledWith("b", "Стоит ли обращаться в Бету?", "branded");
    expect(r.queryByRole("textbox", { name: "Новый вопрос" })).toBeNull();
  });

  it("сохраненное не стирает набранное рядом: названия и новый вопрос", async () => {
    const good = { ...DRAFT, brands: ["Бета"], problems: [] };
    const next = vi.fn().mockResolvedValue({ draft: good, approved: null });
    open({ getAiPanel: next, addAiPanelQuestion: next, setAiPanelBrands: next });
    const r = await unfold("Бета");
    const names = async () => (await r.findByLabelText("Как называют компанию")) as HTMLTextAreaElement;
    await userEvent.type(await names(), " плюс");
    await userEvent.click(r.getByRole("button", { name: "Добавить вопрос" }));
    await userEvent.type(r.getByRole("textbox", { name: "Новый вопрос" }), "Где купить диван?");
    await userEvent.click(r.getByRole("button", { name: "Добавить" }));
    await waitFor(() => expect(r.queryByRole("textbox", { name: "Новый вопрос" })).toBeNull());
    expect((await names()).value).toBe("Бета плюс");
    await userEvent.click(r.getByRole("button", { name: "Добавить вопрос" }));
    await userEvent.type(r.getByRole("textbox", { name: "Новый вопрос" }), "Как выбрать?");
    await userEvent.click(r.getByRole("button", { name: "Сохранить названия" }));
    await waitFor(() => expect(r.queryByRole("button", { name: "Сохранить названия" })).toBeNull());
    expect((r.getByRole("textbox", { name: "Новый вопрос" }) as HTMLTextAreaElement).value).toBe("Как выбрать?");
  });

  it("вопрос о нише можно убрать, только когда их больше 15; в утвержденном списке добавить нельзя", async () => {
    const list = (n: number): AiPanelDraft => ({ ...DRAFT, brands: ["Бета"], problems: [], questions: Array.from({ length: n }, (_, i) => ({ key: `g${i}`, kind: "general" as const, text: `Вопрос о выборе номер ${i}` })) });
    for (const [n, can] of [[15, 0], [16, 16]] as const) {
      open({ getAiPanel: vi.fn().mockResolvedValue({ draft: list(n), approved: null }) });
      const r = await unfold("Бета");
      await r.findByRole("button", { name: "Изменить вопрос 1" });
      expect(r.queryAllByRole("button", { name: /^Убрать вопрос/ }).length).toBe(can);
      cleanup();
    }
    open({ getAiPanel: vi.fn().mockResolvedValue({ draft: null, approved: list(15) }) });
    const r = await unfold("Бета");
    await r.findByRole("button", { name: "Изменить" });
    expect(r.queryByRole("button", { name: "Добавить вопрос" })).toBeNull();
  });
});
