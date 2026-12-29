import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { normalizeAdminStrategyTopics, normalizeAdminWebmasterQueries, normalizeGenerationInput, normalizeTopicsInput } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AdminStrategyStep, type AdminStrategyTopics, type Api, type GenerationInputPreview } from "../api/types";
import * as ledger from "./ledgerModel";
import StrategyTopicsPanel, { generationErrorText, strategyTopicsErrorText, topicsInputErrorText } from "./StrategyTopics";

const preview = (over: Partial<GenerationInputPreview> = {}): GenerationInputPreview => ({
  slug: "shop-ru",
  blocked: null,
  topics: [
    { key: "k1", slug: "kuhonnyy-ugolok", primary_query: "кухонный уголок", decision: "новая", closest: "нет", demand: "нет данных" },
    { key: "k2", slug: "ugolok", primary_query: "уголок для кухни", decision: "обновление ugolok", closest: "ugolok", demand: "нет данных" },
  ],
  skipped: [{ key: "k3", query: "диваны", reason: "обновление страницы сайта: правка страницы клиента" }],
  plan_sha: "f".repeat(64),
  ymyl_values: ["нет", "медицина", "право", "финансы", "безопасность"],
  brief: { ready: true, approved: true },
  pages: 3,
  ...over,
});

const view = (over: Partial<AdminStrategyTopics> = {}): AdminStrategyTopics => ({
  site: "https://shop.ru",
  topic_set: null,
  month_articles: null,
  month_articles_source: "none",
  month_tariff: null,
  month_override: null,
  brief_sha: "a".repeat(64),
  review: { version: null, stale: [], topics: [], pages: null },
  steps: [],
  current: null,
  plan_topics: [],
  ...over,
});

const step = (key: string, state: AdminStrategyStep["state"], over: Partial<AdminStrategyStep> = {}): AdminStrategyStep => ({
  key,
  title: `шаг ${key}`,
  done: state === "done",
  state,
  who: state === "done" ? null : "admin",
  text: `текст ${key}`,
  action: null,
  at: null,
  ...over,
});

function open(over: Record<string, unknown> = {}) {
  const api: Record<string, ReturnType<typeof vi.fn>> = {
    getClientStrategyTopics: vi.fn().mockResolvedValue(view()),
    getClientWebmasterQueries: vi.fn().mockResolvedValue(normalizeAdminWebmasterQueries({ status: "no_data", reason: "disabled" })),
    importClientStrategyTopics: vi.fn().mockResolvedValue(view({ topic_set: { source: "manual", generator: null, count: 2, imported_at: "2026-12-15T10:00:00Z", brief_sha: "a".repeat(64) } })),
    setClientStrategyMonth: vi.fn().mockResolvedValue(view({ month_articles: 4 })),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <StrategyTopicsPanel clientId="c1" name="Магазин" onClose={() => {}} />
    </ApiProvider>,
  );
  return api;
}

describe("Набор тем стратегии (админка)", () => {
  it("показывает текущий brief_sha и что набора нет (в техническом разделе)", async () => {
    open();
    expect((await screen.findByTestId("brief-sha")).textContent).toBe("a".repeat(64));
    expect(screen.getByTestId("strategy-tech").textContent).toContain("Набор тем: не загружен");
  });

  it("число тем со склонением в техническом разделе: «4 темы», «1 тема», «5 тем», «21 тема» (Issue #696)", async () => {
    for (const [count, text] of [[4, "4 темы"], [1, "1 тема"], [5, "5 тем"], [21, "21 тема"]] as const) {
      open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ topic_set: { source: "manual", generator: null, count, imported_at: "2026-12-15T10:00:00Z", brief_sha: "a".repeat(64) } })) });
      await screen.findByTestId("brief-sha");
      expect(screen.getByTestId("strategy-tech").textContent).toContain(`Набор тем: ${text}, ручной`);
      cleanup();
    }
  });

  it("загрузка: JSON уходит как есть, неверный JSON не отправляется", async () => {
    const api = open();
    const area = await screen.findByLabelText(/Набор тем в JSON/);
    fireEvent.change(area, { target: { value: "{не json" } });
    fireEvent.click(screen.getByRole("button", { name: "Загрузить набор" }));
    expect(await screen.findByText("Текст не разбирается как JSON.")).toBeTruthy();
    expect(api.importClientStrategyTopics).not.toHaveBeenCalled();
    fireEvent.change(area, { target: { value: '{"source":"manual","topics":[]}' } });
    fireEvent.click(screen.getByRole("button", { name: "Загрузить набор" }));
    expect(await screen.findByText(/Клиент увидит темы после пересборки/)).toBeTruthy();
    expect(api.importClientStrategyTopics).toHaveBeenCalledWith("c1", { source: "manual", topics: [] });
  });

  it("отказ сервера называет тему и поле", async () => {
    open({ importClientStrategyTopics: vi.fn().mockRejectedValue(new ApiRequestError("demand_from_model", 422, { index: 0, field: "demand" })) });
    fireEvent.change(await screen.findByLabelText(/Набор тем в JSON/), { target: { value: "{}" } });
    fireEvent.click(screen.getByRole("button", { name: "Загрузить набор" }));
    expect(await screen.findByText(/спрос не принимается.*тема 1, поле demand/)).toBeTruthy();
  });

  it("потолок из тарифа показан с источником, исключение рядом с тарифом", async () => {
    const tariff = { title: "Старт", articles_per_month: 12, started_on: "2026-12-01", started: true };
    open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ month_articles: 12, month_articles_source: "package", month_tariff: tariff })) });
    expect((await screen.findByTestId("month-cap")).textContent).toMatch(/12, из тарифа «Старт»/);
    cleanup();
    open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ month_articles: 5, month_articles_source: "override", month_tariff: tariff, month_override: { articles: 5, reason: "по просьбе клиента", set_at: null, legacy: false, superseded: false } })) });
    expect((await screen.findByTestId("month-cap")).textContent).toMatch(/5, исключение из тарифа \(по тарифу 12\)/);
    expect(((await screen.findByLabelText(/Причина исключения/)) as HTMLInputElement).value).toBe("по просьбе клиента");
    cleanup();
    open();
    expect((await screen.findByTestId("month-cap")).textContent).toMatch(/нет данных, нет тарифа/);
  });

  it("исключение: целое 1-60 и обязательная причина", async () => {
    const api = open();
    const input = await screen.findByLabelText(/Исключение из тарифа: статей в месяц/);
    fireEvent.change(input, { target: { value: "99" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить исключение" }));
    expect(await screen.findByText(/от 1 до 60/)).toBeTruthy();
    fireEvent.change(input, { target: { value: "4" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить исключение" }));
    expect(await screen.findByText(/требует причину/)).toBeTruthy();
    expect(api.setClientStrategyMonth).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText(/Причина исключения/), { target: { value: " договор " } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить исключение" }));
    expect(await screen.findByText("Исключение сохранено.")).toBeTruthy();
    expect(api.setClientStrategyMonth).toHaveBeenCalledWith("c1", 4, "договор");
  });

  it("перенесенное число: подсказка до тарифа и после его начала", async () => {
    const ov = { articles: 5, reason: "задано вручную до тарифов", set_at: null, legacy: true, superseded: false };
    open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ month_articles: 5, month_articles_source: "override", month_override: ov })) });
    expect((await screen.findByTestId("month-legacy")).textContent).toMatch(/когда начнется тариф, оно перестанет действовать/);
    cleanup();
    open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ month_articles: 12, month_articles_source: "package", month_override: { ...ov, superseded: true } })) });
    expect((await screen.findByTestId("month-legacy")).textContent).toMatch(/не действует: тариф начался/);
  });

  it("снять исключение: потолок снова из тарифа", async () => {
    const api = open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ month_articles: 5, month_articles_source: "override", month_override: { articles: 5, reason: "x", set_at: null, legacy: false, superseded: false } })) });
    fireEvent.click(await screen.findByRole("button", { name: "Снять исключение" }));
    expect(await screen.findByText(/Исключение снято/)).toBeTruthy();
    expect(api.setClientStrategyMonth).toHaveBeenCalledWith("c1", null);
  });

  it("нормализация: тариф и исключение без мусора", () => {
    const n = normalizeAdminStrategyTopics({ month_articles: 5, month_articles_source: "manual", month_tariff: { title: "Старт", articles_per_month: 0 }, month_override: "x", brief_sha: "x" });
    expect([n.month_articles_source, n.month_tariff, n.month_override]).toEqual(["none", null, null]);
    const ok = normalizeAdminStrategyTopics({ month_articles: 5, month_articles_source: "override", month_tariff: { title: "Старт", articles_per_month: 12, started_on: "2026-12-01", started: true }, month_override: { articles: 5, reason: "r", set_at: "2026-12-17T10:00:00Z", legacy: true, superseded: true } });
    expect(ok.month_tariff).toEqual({ title: "Старт", articles_per_month: 12, started_on: "2026-12-01", started: true });
    expect(ok.month_override).toEqual({ articles: 5, reason: "r", set_at: "2026-12-17T10:00:00Z", legacy: true, superseded: true });
  });

  describe("шаги и ymyl плана (PR #833)", () => {
    const steps = [
      step("tariff", "done", { text: "12 статей в месяц по тарифу «Старт»." }),
      step("brief", "current", { action: "open_brief", text: "В облачном брифе найдены персональные данные: исправьте бриф." }),
      step("site", "pending", { who: "system" }),
    ];

    it("шаги по порядку, текущий выделен, у текущего одно действие; служебное свернуто", async () => {
      const openBrief = vi.fn();
      render(
        <ApiProvider api={{ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ steps, current: "brief" })), getClientWebmasterQueries: vi.fn().mockResolvedValue(normalizeAdminWebmasterQueries({ status: "no_data", reason: "disabled" })) } as unknown as Api}>
          <StrategyTopicsPanel clientId="c1" name="Магазин" onClose={() => {}} onOpenBrief={openBrief} />
        </ApiProvider>,
      );
      const list = await screen.findByTestId("strategy-steps");
      expect([...list.querySelectorAll("li")].map((li) => [li.getAttribute("data-step"), li.getAttribute("data-state")])).toEqual([
        ["tariff", "done"],
        ["brief", "current"],
        ["site", "pending"],
      ]);
      expect(list.querySelector('[aria-current="step"]')?.getAttribute("data-step")).toBe("brief");
      expect(screen.getByText("Сейчас: шаг brief")).toBeTruthy();
      expect(list.textContent).toContain("Кто делает: команда Echo AI.");
      expect(list.querySelectorAll("button")).toHaveLength(1);
      fireEvent.click(screen.getByRole("button", { name: "Открыть бриф клиента" }));
      expect(openBrief).toHaveBeenCalled();
      // brief_sha, JSON набора и выгрузки только в свернутом техническом разделе
      const tech = screen.getByTestId("strategy-tech") as HTMLDetailsElement;
      expect(tech.tagName).toBe("DETAILS");
      expect(tech.open).toBe(false);
      for (const el of [screen.getByTestId("brief-sha"), screen.getByLabelText(/Набор тем в JSON/), screen.getByRole("button", { name: "Выгрузить для генерации" })]) {
        expect(tech.contains(el)).toBe(true);
      }
      expect(tech.contains(list)).toBe(false);
      expect(list.textContent).not.toMatch(/brief_sha|c-[0-9a-f]{8}/);
      // форма исключения тоже свернута, но в блоке тарифа
      expect((screen.getByTestId("month-override-form") as HTMLDetailsElement).open).toBe(false);
    });

    it("Тематика плана: выбор сохраняется на сервере, пустой снимает", async () => {
      const plan = [
        { key: "k1", query: "кухонный уголок", ymyl: null },
        { key: "k2", query: "кредит на мебель", ymyl: "финансы" },
      ];
      const api = open({
        getClientStrategyTopics: vi.fn().mockResolvedValue(view({ plan_topics: plan, steps: [step("ymyl", "current", { action: "ymyl" })], current: "ymyl" })),
        setClientStrategyYmyl: vi.fn().mockResolvedValue(view({ plan_topics: [{ ...plan[0], ymyl: "нет" }, plan[1]], steps: [step("ymyl", "done")] })),
      });
      expect(((await screen.findByLabelText("Тематика плана: кредит на мебель")) as HTMLSelectElement).value).toBe("финансы");
      expect((screen.getByTestId("strategy-ymyl") as HTMLDetailsElement).open).toBe(false);
      fireEvent.change(screen.getByLabelText("Тематика плана: кухонный уголок"), { target: { value: "нет" } });
      await waitFor(() => expect(api.setClientStrategyYmyl).toHaveBeenCalledWith("c1", "k1", "нет"));
      expect(await screen.findByText("Отметка сохранена.")).toBeTruthy();
      expect(screen.getByText("Все шаги пройдены")).toBeTruthy();
      fireEvent.change(screen.getByLabelText("Тематика плана: кредит на мебель"), { target: { value: "" } });
      await waitFor(() => expect(api.setClientStrategyYmyl).toHaveBeenCalledWith("c1", "k2", null));
    });

    it("комментарий клиента к теме виден команде рядом с темой плана", async () => {
      open({
        getClientStrategyTopics: vi.fn().mockResolvedValue(view({ plan_topics: [{ key: "k1", query: "кухонный уголок", ymyl: null, client_note: "Упомяните рассрочку" }, { key: "k2", query: "стол", ymyl: null }] })),
      });
      expect((await screen.findByTestId("client-note")).textContent).toContain("Комментарий клиента: Упомяните рассрочку");
      expect(screen.getAllByTestId("client-note")).toHaveLength(1);
    });

    it("прежняя отметка не применяется автоматически", async () => {
      open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ plan_topics: [{ key: "k1", query: "кухонный уголок", ymyl: "нет", ymyl_source: "default", ymyl_prev: "медицина" }] })) });
      const select = await screen.findByLabelText("Тематика плана: кухонный уголок") as HTMLSelectElement;
      expect(select.value).toBe("");
      expect(screen.queryByTestId("ymyl-prev")).toBeNull();
    });

    it("сохраненная тематика используется без повторного выбора", async () => {
      open({ getClientGenerationInput: vi.fn().mockResolvedValue(preview({ topics: preview().topics.map((x) => ({ ...x, ymyl: "право", ymyl_source: "explicit" })) })) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить для генерации" }));
      const select = await screen.findByLabelText("кухонный уголок", { selector: "select" });
      expect(select.querySelector("option")?.textContent).toBe("По плану: право");
      expect((screen.getByRole("button", { name: "Скачать архив" }) as HTMLButtonElement).disabled).toBe(false);
    });

    it("нормализация шагов: незнакомые состояние, кто и действие отбрасываются", () => {
      const n = normalizeAdminStrategyTopics({
        steps: [{ key: "x", title: "T", done: "да", state: "weird", who: "boss", text: "t", action: "rm -rf", at: 5 }, 7],
        current: 5,
        plan_topics: [{ key: "k", query: "q", ymyl: 3 }, null],
      });
      expect(n.steps).toEqual([{ key: "x", title: "T", done: false, state: "pending", who: null, text: "t", action: null, at: null }]);
      expect([n.current, n.plan_topics]).toEqual([null, [{ key: "k", query: "q", ymyl: null, ymyl_prev: null, client_note: null }]]);
      expect(strategyTopicsErrorText(new ApiRequestError("bad_ymyl", 422))).toContain("ymyl");
    });
  });

  it("нормализация: потолок вне 1-60 = не задан", () => {
    expect(normalizeAdminStrategyTopics({ month_articles: 0, brief_sha: "x" }).month_articles).toBeNull();
    expect(normalizeAdminStrategyTopics({ month_articles: 5 }).month_articles).toBe(5);
    expect(strategyTopicsErrorText(new ApiRequestError("brief_mismatch", 409))).toContain("brief_sha не совпал");
  });

  describe("Выгрузить вход для набора тем (Issue #516)", () => {
    beforeEach(() => vi.restoreAllMocks());
    const input = { slug: "shop-ru", blocked: null, brief: { ready: true, approved: true, full_sha: "b".repeat(64), deletion_pending: false }, pages: 3 };

    it("кнопка показывает состав архива, архив уходит с brief_sha просмотра", async () => {
      const save = vi.spyOn(ledger, "saveBlob").mockImplementation(() => {});
      const blob = new Blob(["zip"]);
      const api = open({ getClientTopicsInput: vi.fn().mockResolvedValue(input), exportClientTopicsInput: vi.fn().mockResolvedValue(blob) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить вход для набора тем" }));
      expect(await screen.findByText(/site-pages.tsv \(3 страниц/)).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Скачать вход" }));
      await waitFor(() => expect(save).toHaveBeenCalledWith(blob, "topics-input-shop-ru.zip"));
      expect(api.exportClientTopicsInput).toHaveBeenCalledWith("c1", "b".repeat(64));
      expect(screen.getByText(/Передайте его треду набора тем/)).toBeTruthy();
    });

    it("отказ закрывает скачивание; нет страниц: предупреждение", async () => {
      open({ getClientTopicsInput: vi.fn().mockResolvedValue({ ...input, pages: 0, blocked: { code: "not_approved_brief", message: "Нет одобренного облачного брифа" } }) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить вход для набора тем" }));
      expect(await screen.findByText("Нет одобренного облачного брифа")).toBeTruthy();
      expect(screen.getByText(/списка страниц нет/)).toBeTruthy();
      expect((screen.getByRole("button", { name: "Скачать вход" }) as HTMLButtonElement).disabled).toBe(true);
    });

    it("бриф сменился после просмотра: текст и повторный просмотр", async () => {
      vi.spyOn(ledger, "saveBlob").mockImplementation(() => {});
      const get = vi.fn().mockResolvedValue(input);
      open({ getClientTopicsInput: get, exportClientTopicsInput: vi.fn().mockRejectedValue(new ApiRequestError("brief_stale", 409)) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить вход для набора тем" }));
      fireEvent.click(await screen.findByRole("button", { name: "Скачать вход" }));
      expect(await screen.findByText(/откройте выгрузку заново/)).toBeTruthy();
      await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    });

    it("тексты отказов и нормализация ответа", () => {
      expect(topicsInputErrorText(new ApiRequestError("slug_random", 409))).toContain("переименуйте");
      expect(topicsInputErrorText(new ApiRequestError("public_client", 409))).toContain("#440");
      expect(topicsInputErrorText(new ApiRequestError("not_approved_brief", 409))).toContain("одобренного облачного брифа");
      expect(topicsInputErrorText(new ApiRequestError("super_admin_only", 403))).toContain("владелец");
      const n = normalizeTopicsInput({ slug: "a", blocked: { code: "x", message: "m" }, brief: { ready: true, approved: "да", full_sha: 5 }, pages: 1.5 });
      expect(n).toEqual({ slug: "a", blocked: { code: "x", message: "m" }, brief: { ready: true, approved: false, full_sha: "", deletion_pending: false }, pages: 0 });
    });
  });

  describe("Выгрузить для генерации (Issue #514)", () => {
    beforeEach(() => vi.restoreAllMocks());

    it("архив скачивается без отметок, исключения передаются по ключам", async () => {
      const save = vi.spyOn(ledger, "saveBlob").mockImplementation(() => {});
      const blob = new Blob(["zip"]);
      const api = open({ getClientGenerationInput: vi.fn().mockResolvedValue(preview()), exportClientGenerationInput: vi.fn().mockResolvedValue(blob) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить для генерации" }));
      expect(await screen.findByText("kuhonnyy-ugolok")).toBeTruthy();
      expect(screen.getByText(/Не выгружается: «диваны»/)).toBeTruthy();
      const download = screen.getByRole("button", { name: "Скачать архив" }) as HTMLButtonElement;
      expect(download.disabled).toBe(false);
      fireEvent.change(screen.getByLabelText("уголок для кухни", { selector: "select" }), { target: { value: "финансы" } });
      fireEvent.click(download);
      await waitFor(() => expect(save).toHaveBeenCalledWith(blob, "content-shop-ru.zip"));
      expect(api.exportClientGenerationInput).toHaveBeenCalledWith("c1", { k2: "финансы" }, "f".repeat(64));
      expect(screen.getByText(/Архив скачан/)).toBeTruthy();
    });

    it("отказ выгрузки показан текстом сервера, скачивание закрыто", async () => {
      open({ getClientGenerationInput: vi.fn().mockResolvedValue(preview({ topics: [], blocked: { code: "not_approved", message: "Нет согласованного плана: клиент еще не согласовал план месяца в кабинете." } })) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить для генерации" }));
      expect(await screen.findByText(/Нет согласованного плана/)).toBeTruthy();
      expect((screen.getByRole("button", { name: "Скачать архив" }) as HTMLButtonElement).disabled).toBe(true);
    });

    it("ошибка сервера при выгрузке называет причину и номер темы", async () => {
      vi.spyOn(ledger, "saveBlob").mockImplementation(() => {});
      open({ getClientGenerationInput: vi.fn().mockResolvedValue(preview()), exportClientGenerationInput: vi.fn().mockRejectedValue(new ApiRequestError("brief_changed", 409)) });
      fireEvent.click(await screen.findByRole("button", { name: "Выгрузить для генерации" }));
      await screen.findByText("ugolok", { selector: "code" });
      fireEvent.click(screen.getByRole("button", { name: "Скачать архив" }));
      expect(await screen.findByText(/изменился облачный бриф/)).toBeTruthy();
    });

    it("план сменился между просмотром и выгрузкой: понятный текст", () => {
      expect(generationErrorText(new ApiRequestError("stale", 409))).toContain("План изменился");
      expect(generationErrorText(new ApiRequestError("brief_stale", 409))).toContain("Облачный бриф изменился");
    });

    it("тексты отказов и нормализация ответа", () => {
      expect(generationErrorText(new ApiRequestError("slug_random", 409))).toContain("переименуйте");
      expect(generationErrorText(new ApiRequestError("ymyl_missing", 422, { index: 1, field: "ymyl" }))).toContain("(тема 2)");
      expect(generationErrorText(new ApiRequestError("not_approved_brief", 409))).toContain("одобренного облачного брифа");
      expect(generationErrorText(new ApiRequestError("not_approved", 409))).toContain("согласованного плана");
      const n = normalizeGenerationInput({ slug: "a", blocked: { code: "x", message: "m" }, topics: [{ key: "k", slug: "s", primary_query: "q", decision: "новая", closest: "нет", demand: "нет данных", extra: 1 }, 5], pages: -1 });
      expect(n.blocked).toEqual({ code: "x", message: "m" });
      expect(n.topics[0]).toEqual({ key: "k", slug: "s", primary_query: "q", decision: "новая", closest: "нет", demand: "нет данных", ymyl: null });
      expect(n.pages).toBe(0);
    });
  });

  describe("решение человека по «нужна проверка» (Issue #624)", () => {
    const review = {
      version: 3,
      stale: [],
      pages: { complete: false, total: 431, read: 100, unreadable: 2, pending: 329, sitemap_state: "complete", running: false },
      topics: [
        { key: "k1", query: "ремонт котла", cluster: "Ремонт", decision: "check" as const, rule_decision: "check" as const, decision_reason: "список неполный", nearest: null, review: null },
        { key: "k2", query: "чистка дымохода", cluster: "Ремонт", decision: "refuse" as const, rule_decision: "update" as const, decision_reason: "решение Echo AI: отказ", nearest: { url: "https://shop.ru/p", title: "Чистка" }, review: { decision: "refuse" as const, reason: "нет услуги", at: null } },
      ],
    };

    it("почти полный список: новые темы разрешены, пробел назван", async () => {
      const pages = { complete: false, near: true, total: 13, read: 13, unreadable: 0, pending: 0, lost: 1, sitemap_state: "complete", running: false };
      open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ review: { ...review, pages } })) });
      expect(await screen.findByText(/список почти полный, новые темы разрешены: прочитано 13 из 13, на прочитанных страницах видны не все ссылки/)).toBeTruthy();
    });

    it("на телефоне строки темы складываются в карточки с подписями, кнопки не уезжают за край (Issue #836)", async () => {
      open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ review })) });
      await screen.findByText("чистка дымохода");
      const row = document.querySelector('[data-review-topic="k1"]')!;
      expect(row.closest(".table-wrap.cards-sm table.t.t-cards")).toBeTruthy();
      expect([...row.querySelectorAll("td")].map((td) => td.getAttribute("data-label"))).toEqual(["Тема", "Почему система не решила", "Решение"]);
    });

    it("показывает полноту списка страниц и ставит «новая» только теме «нужна проверка»", async () => {
      const api = open({
        getClientStrategyTopics: vi.fn().mockResolvedValue(view({ review })),
        reviewClientStrategyTopic: vi.fn().mockResolvedValue(view({ review })),
        unreviewClientStrategyTopic: vi.fn().mockResolvedValue(view({ review })),
      });
      expect(await screen.findByText(/прочитано 100 из 431, не ответили 2, ждут чтения 329/)).toBeTruthy();
      const buttons = screen.getAllByRole("button", { name: "Новая статья" });
      expect(buttons).toHaveLength(1); // у темы с решением правила «обновление» кнопки нет
      fireEvent.click(buttons[0]);
      await waitFor(() => expect(api.reviewClientStrategyTopic).toHaveBeenCalledWith("c1", "k1", "new", ""));
      fireEvent.click(screen.getByRole("button", { name: "Снять решение" }));
      await waitFor(() => expect(api.unreviewClientStrategyTopic).toHaveBeenCalledWith("c1", "k2"));
    });

    it("отказ без причины не отправляется", async () => {
      const api = open({ getClientStrategyTopics: vi.fn().mockResolvedValue(view({ review })), reviewClientStrategyTopic: vi.fn().mockResolvedValue(view({ review })) });
      const refuse = await screen.findByRole("button", { name: "Отказ" });
      expect((refuse as HTMLButtonElement).disabled).toBe(true);
      fireEvent.change(screen.getByLabelText("Причина: ремонт котла"), { target: { value: "не наша услуга" } });
      fireEvent.click(refuse);
      await waitFor(() => expect(api.reviewClientStrategyTopic).toHaveBeenCalledWith("c1", "k1", "refuse", "не наша услуга"));
    });

    it("отказ сервера not_check словами", () => {
      expect(strategyTopicsErrorText(new ApiRequestError("not_check", 409))).toMatch(/свою страницу или статью/);
    });

    it("нормализация: незнакомое решение не показывается, индекс страниц читается", () => {
      const n = normalizeAdminStrategyTopics({ review: { version: 1, topics: [{ key: "k", decision: "check", rule_decision: "check", review: { decision: "maybe" } }], pages: { complete: true, total: 5, read: 5 } } });
      expect(n.review.topics[0].review).toBeNull();
      expect(n.review.pages?.complete).toBe(true);
      expect(normalizeAdminStrategyTopics({}).review).toEqual({ version: null, stale: [], pages: null, topics: [] });
    });
  });
});
