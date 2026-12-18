import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ApiProvider } from "../api/context";
import { normalizeAdminBaseline, normalizeClientBaseline } from "../api/client";
import { ApiRequestError, type AdminBaseline, type Api } from "../api/types";
import BaselinePanel, { baselineBadge, listState } from "./Baseline";
import Clients from "./Clients";

const REASONS = { not_connected: "Поставщик не подключен", provider_no_history: "Поставщик не отдает прошлые данные" };
const CONTROL = { no_suitable_page: "Нет подходящей страницы", single_page_site: "На сайте одна страница" };
const hint = (title: string, origin: string, suggest: string | null = null) => ({ title, origin, origin_title: origin, subject: suggest ? null : "x", record_subject: "https://a.ru", suggest, metrics: { pages_in_search: "Страниц сайта в поиске" } });
const HINTS = {
  indexing: hint("Индексация статей", "yandex_webmaster"),
  search: hint("Показы и клики в Яндексе", "yandex_webmaster"),
  goals: hint("Цели и визиты", "yandex_metrika", "not_connected"),
  speed: hint("Скорость главной страницы", "pagespeed"),
};
const okItem = { id: "i1", source: "indexing" as const, origin: "yandex_webmaster", status: "ok" as const, reason: null, subject: "x", region: null, query: null, device: null, method: "projection", target_version: null, data: { pages_in_search: 30 }, period_from: null, period_to: null, captured_at: "2026-12-16T10:00:00Z", recorded_at: "2026-12-16T10:00:00Z" };
const view = (over: Partial<AdminBaseline> = {}): AdminBaseline => ({
  state: "none",
  site_url_now: "https://a.ru",
  changed: false,
  gate: "baseline_missing",
  missing: ["indexing", "search", "goals", "speed"],
  all_unavailable: false,
  late: false,
  sealed_at: null,
  created_at: null,
  control: { url: null, reason: null },
  other_site_baselines: 0,
  waiting: 1,
  items: [],
  hints: HINTS,
  reasons: REASONS,
  control_reasons: CONTROL,
  ...over,
});
const panel = (api: Partial<Api>, onChanged = vi.fn()) =>
  render(
    <ApiProvider api={api as unknown as Api}>
      <BaselinePanel clientId="7" name="Лида" onClose={() => {}} onChanged={onChanged} />
    </ApiProvider>,
  );

describe("Исходный срез (админка, Issue #625)", () => {
  it("ярлык строки списка: сколько статей ждут и не нужен после изменений сайта", () => {
    expect(baselineBadge({ state: "none", waiting: 2 })).toEqual({ label: "Не снят, ждут статей: 2", tone: "crit" });
    expect(baselineBadge({ state: "draft", waiting: 0 })).toEqual({ label: "Не запечатан", tone: "warn" });
    expect(baselineBadge({ state: "sealed", waiting: 0 }).tone).toBe("ok");
    expect(baselineBadge({ state: "late", waiting: 0 }).label).toBe("Поздно: сайт уже менялся");
    expect(baselineBadge({ state: "no_site", waiting: 1 })).toEqual({ label: "Нет сайта, ждут статей: 1", tone: "crit" });
    expect(baselineBadge({ state: "unknown", waiting: 0 }).label).toBe("Нет данных");
    expect(baselineBadge({ state: "unknown", waiting: 2 })).toEqual({ label: "Нет данных, ждут статей: 2", tone: "crit" });
    expect(normalizeClientBaseline(undefined)).toEqual({ state: "unknown", waiting: 0 }); // нет данных не значит «не нужен»
    expect(normalizeClientBaseline({ state: "draft", waiting: -3 })).toEqual({ state: "draft", waiting: 0 });
  });

  it("ответ сервера разбирается строго: неизвестное состояние и источник отбрасываются", () => {
    expect(() => normalizeAdminBaseline({ state: "odd" })).toThrow();
    const v = normalizeAdminBaseline({ state: "draft", items: [okItem, { ...okItem, source: "google" }], missing: ["goals", "x"], hints: HINTS, reasons: REASONS, site_url_now: "https://a.ru" });
    expect(v.items.map((i) => i.source)).toEqual(["indexing"]);
    expect(v.missing).toEqual(["goals"]);
    expect(v.hints.goals?.suggest).toBe("not_connected");
    expect(listState({ ...v, changed: true })).toEqual({ state: "late", waiting: 0 });
    expect(listState({ ...v, state: "sealed", changed: true })).toEqual({ state: "sealed", waiting: 0 }); // печать раньше изменения
    expect(listState({ ...v, site_url_now: null, waiting: 2 })).toEqual({ state: "no_site", waiting: 2 });
  });

  it("«Начать срез и взять числа»: два шага сервера, итог по источникам словами", async () => {
    const startClientBaseline = vi.fn().mockResolvedValue(view({ state: "draft", gate: "baseline_unsealed" }));
    const captureClientBaseline = vi.fn().mockResolvedValue(view({ state: "draft", items: [okItem], missing: ["search", "goals", "speed"], result: { indexing: "added", search: "stale", goals: "target_version_required", speed: "no_data" } }));
    const onChanged = vi.fn();
    panel({ getClientBaseline: vi.fn().mockResolvedValue(view()), startClientBaseline, captureClientBaseline }, onChanged);
    expect(await screen.findByText(/ждут выхода только из-за среза: 1/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Начать срез и взять числа" }));
    expect(await screen.findByText(/Индексация статей: числа взяты/)).toBeTruthy();
    expect(screen.getByText("Страниц сайта в поиске: 30")).toBeTruthy();
    expect(screen.getByText(/Показы и клики в Яндексе: числа устарели/)).toBeTruthy();
    expect(screen.getByText(/Цели и визиты: нужна версия целей/)).toBeTruthy();
    expect(startClientBaseline).toHaveBeenCalledWith("7");
    expect(captureClientBaseline).toHaveBeenCalledWith("7");
    expect(onChanged).toHaveBeenLastCalledWith({ state: "draft", waiting: 1 });
  });

  it("«нет данных»: причину выбирает человек, предложенная подставлена; печать в два нажатия", async () => {
    const draft = view({ state: "draft", gate: "baseline_unsealed", items: [okItem], missing: ["search", "goals", "speed"] });
    const addClientBaselineNoData = vi.fn().mockResolvedValue(view({ state: "draft", items: [okItem], missing: [] }));
    const setClientBaselineControl = vi.fn().mockResolvedValue(view({ state: "draft", items: [okItem], missing: [], control: { url: null, reason: "single_page_site" } }));
    const sealClientBaseline = vi.fn().mockResolvedValue(view({ state: "sealed", gate: null, waiting: 0, items: [okItem], missing: [], sealed_at: "2026-12-16T11:00:00Z", control: { url: null, reason: "single_page_site" } }));
    const onChanged = vi.fn();
    panel({ getClientBaseline: vi.fn().mockResolvedValue(draft), addClientBaselineNoData, setClientBaselineControl, sealClientBaseline }, onChanged);
    const record = (await screen.findByRole("button", { name: "Записать «нет данных» по незаполненным" })) as HTMLButtonElement;
    expect(record.disabled).toBe(true); // у показов и скорости причина не выбрана
    expect((screen.getByLabelText("Причина: Цели и визиты") as HTMLSelectElement).value).toBe("not_connected");
    expect((screen.getByRole("button", { name: "Запечатать срез" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Причина: Показы и клики в Яндексе"), { target: { value: "provider_no_history" } });
    fireEvent.change(screen.getByLabelText("Причина: Скорость главной страницы"), { target: { value: "provider_no_history" } });
    expect(record.disabled).toBe(false);
    fireEvent.click(record);
    await screen.findByText("Записано «нет данных» с выбранными причинами.");
    expect(addClientBaselineNoData.mock.calls).toEqual([
      ["7", "search", "yandex_webmaster", "https://a.ru", "provider_no_history"],
      ["7", "goals", "yandex_metrika", "https://a.ru", "not_connected"],
      ["7", "speed", "pagespeed", "https://a.ru", "provider_no_history"],
    ]);
    fireEvent.change(screen.getByLabelText("или причина"), { target: { value: "single_page_site" } });
    fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await screen.findByText("Контрольная страница сохранена.");
    expect(setClientBaselineControl).toHaveBeenCalledWith("7", { control_reason: "single_page_site" });
    fireEvent.click(screen.getByRole("button", { name: "Запечатать срез" }));
    expect(sealClientBaseline).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Да, запечатать" }));
    expect(await screen.findByText("Срез запечатан. Первая статья на сайт может выходить.")).toBeTruthy();
    expect(screen.getByText(/Публикации на сайт открыты/)).toBeTruthy();
    expect(onChanged).toHaveBeenLastCalledWith({ state: "sealed", waiting: 0 });
  });

  it("все показатели без данных: предупреждение о подтверждении владельцем; отказ сервера словами", async () => {
    const no = (source: "indexing" | "search" | "goals" | "speed") => ({ ...okItem, id: source, source, status: "unavailable" as const, reason: "not_connected", data: null });
    const draft = view({ state: "draft", items: [no("indexing"), no("search"), no("goals"), no("speed")], missing: [], control: { url: "https://a.ru/o-nas", reason: null } });
    panel({ getClientBaseline: vi.fn().mockResolvedValue(draft), sealClientBaseline: vi.fn().mockRejectedValue(new ApiRequestError("already_changed", 409)) });
    expect(await screen.findByText(/границы пилота и критерий сравнения подтверждает владелец/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Запечатать срез" }));
    fireEvent.click(screen.getByRole("button", { name: "Да, запечатать" }));
    expect(await screen.findByText(/срез «до» снять поздно/)).toBeTruthy();
  });

  it("сайт уже менялся: кнопки начала нет", async () => {
    panel({ getClientBaseline: vi.fn().mockResolvedValue(view({ changed: true, gate: null, waiting: 0 })) });
    expect(await screen.findByText(/срез «до» снять поздно/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Начать срез и взять числа" })).toBeNull();
  });

  it("список клиентов: кто ждет среза; кнопка «Срез» в карточке открывает панель", async () => {
    const base = { slug_locked: null, created_at: "2026-12-01T00:00:00Z", last_login_at: null, yandex: null, publishing_paused: null, owner: null, last_activity_at: null, plan: null, stage: "site_added", sources: { metrika: "off", webmaster: "off", gsc: "off", ga4: "off" }, publish: null, problem: false };
    const items = [
      { ...base, id: "1", name: "Лида", slug: "lida", site_url: "https://a.ru", baseline: { state: "none", waiting: 1 } },
      { ...base, id: "2", name: "Без сайта", slug: "c-00000002", site_url: null, baseline: { state: "no_site", waiting: 0 } },
    ];
    const card = { id: "1", name: "Лида", slug: "lida", created_at: "2026-12-01T00:00:00Z", site: { url: "https://a.ru", engine: "other", blog_place: null }, owner: null, plan: null, stage: "site_added", sources: [], publish: null, problems: [], next_action: { code: "none", who: "none" }, next_publish: { code: "none", who: "none" }, row: items[0], can_rename_slug: false };
    const api = {
      listDeletionRequests: vi.fn().mockResolvedValue({ counts: { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0 }, response_working_days: 10, can_decide: false, items: [] }),
      listClients: vi.fn().mockResolvedValue({ total: 2, with_site: 1, yandex_connected: 0, matched: 2, counts: { registered: 0, site_added: 2, connecting: 0, analytics_connected: 0, problem: 0, no_email: 2 }, items }),
      getClientOverview: vi.fn().mockResolvedValue(card),
      getClientBaseline: vi.fn().mockResolvedValue(view()),
    };
    render(
      <ApiProvider api={api as unknown as Api}>
        <MemoryRouter initialEntries={["/admin/clients"]}>
          <Routes>
            <Route path="/admin/clients/*" element={<Clients />} />
          </Routes>
        </MemoryRouter>
      </ApiProvider>,
    );
    expect(await screen.findByText(/Ждут исходного среза \(на этой странице\): 1/)).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Лида" }));
    expect(await screen.findByText("Не снят, ждут статей: 1")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Срез" }));
    expect(await screen.findByText("Исходный срез: Лида")).toBeTruthy();
    expect(api.getClientBaseline).toHaveBeenCalledWith("1");
  });
});

describe("Исходный срез: устаревший вид и сбой второго шага (приемка PR 702)", () => {
  it("«нет данных» не пишется, если незаполненные показатели успели измениться", async () => {
    const before = view({ state: "draft", items: [okItem], missing: ["search", "goals", "speed"] });
    const after = view({ state: "draft", items: [okItem, { ...okItem, id: "i2", source: "search" }], missing: ["goals", "speed"] });
    const getClientBaseline = vi.fn().mockResolvedValueOnce(before).mockResolvedValue(after);
    const addClientBaselineNoData = vi.fn();
    panel({ getClientBaseline, addClientBaselineNoData });
    fireEvent.change(await screen.findByLabelText("Причина: Показы и клики в Яндексе"), { target: { value: "provider_no_history" } });
    fireEvent.change(screen.getByLabelText("Причина: Скорость главной страницы"), { target: { value: "provider_no_history" } });
    fireEvent.click(screen.getByRole("button", { name: "Записать «нет данных» по незаполненным" }));
    expect(await screen.findByText(/Срез успел измениться/)).toBeTruthy();
    expect(addClientBaselineNoData).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("Причина: Показы и клики в Яндексе")).toBeNull(); // показан нынешний вид
  });

  it("срез уже начат: «Начать» берет числа в него; сбой второго шага показывает то, что на сервере", async () => {
    const startClientBaseline = vi.fn().mockRejectedValue(new ApiRequestError("exists", 409));
    const captureClientBaseline = vi.fn().mockResolvedValueOnce(view({ state: "draft", result: { indexing: "no_data" } })).mockRejectedValue(new ApiRequestError("network", 0));
    const getClientBaseline = vi.fn().mockResolvedValueOnce(view()).mockResolvedValue(view({ state: "draft" }));
    panel({ getClientBaseline, startClientBaseline, captureClientBaseline });
    fireEvent.click(await screen.findByRole("button", { name: "Начать срез и взять числа" }));
    expect(await screen.findByText(/Индексация статей: в «Здоровье сайта» чисел нет/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Взять свежие числа еще раз" }));
    await vi.waitFor(() => expect(getClientBaseline).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("button", { name: "Обновить" })).toBeTruthy();
    expect(screen.getByText("Черновик")).toBeTruthy();
  });
});
