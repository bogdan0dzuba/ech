import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeIndexGate } from "../../api/client";
import { ApiProvider } from "../../api/context";
import { ApiRequestError, type Api, type IndexGate } from "../../api/types";
import { ClientIndexGate, threshold } from "./ClientIndexGate";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

/** Ответ app/echo_api/index_gate.view. */
const RAW = {
  enabled: true, min_share: 60, min_pages: 20, custom: { min_share: null, min_pages: null }, defaults: { min_share: 60, min_pages: 20 },
  limits: { min_share: [1, 100], min_pages: [5, 100] }, min_age_days: 14, fresh_days: 7, reopen_margin: 10, source: "Яндекс Вебмастер",
  state: "closed", reason: null, sample: 20, in_search: 8, no_data: 0, share: 40, evaluated_at: "2027-01-01T20:00:00+00:00",
  closed_since: "2026-12-30T20:00:00+00:00", alert_pending: false, publishing_paused: false, pause_reason: "Выпуск приостановлен.",
};
const gate = (over: Record<string, unknown> = {}): IndexGate => normalizeIndexGate({ ...RAW, ...over });

async function draw(first: IndexGate, more: Record<string, unknown> = {}) {
  const api = { getIndexGate: vi.fn().mockResolvedValue(first), setIndexGate: vi.fn(), pauseClientPublishing: vi.fn().mockResolvedValue(undefined), ...more };
  const onPaused = vi.fn();
  const view = render(<ApiProvider api={api as unknown as Api}><ClientIndexGate id="7" onPaused={onPaused} onClose={vi.fn()} /></ApiProvider>);
  await screen.findByRole("button", { name: "Закрыть" });
  await waitFor(() => expect(screen.queryByText("Загружаем…")).toBeNull());
  return { api, onPaused, text: () => view.container.textContent ?? "" };
}
const share = () => screen.getByLabelText(/если в поиске меньше/) as HTMLInputElement;
const pages = () => screen.getByLabelText(/Сколько последних/) as HTMLInputElement;
const type = (el: HTMLInputElement, value: string) => fireEvent.change(el, { target: { value } });
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

describe("«Страницы в поиске» (Issue #2128)", () => {
  it.each<[Record<string, unknown>, RegExp]>([
    [{}, /Яндекс не берет новые статьи В поиске 8 из 20 последних статей, это 40%\. Тревога с 30\.12\.2026, снимется при 70%\./],
    [{ state: "open", closed_since: null, in_search: 15, share: 75 }, /В порядке В поиске 15 из 20/],
    [{ state: "insufficient", reason: "few_pages", closed_since: null, sample: 3, in_search: 3, share: 100 }, /Мало данных Ждем 20 статей старше 14 дней/],
    [{ state: "insufficient", reason: "no_data", closed_since: null, no_data: 2 }, /О 2 статьях Яндекс за 7 дней ничего не сказал/],
    [{ state: "insufficient", reason: "no_yandex", closed_since: null }, /Яндекс у клиента не подключен/],
    [{ state: "insufficient", reason: "few_pages" }, /Яндекс не берет новые статьи Ждем 20 статей.*Тревога с 30\.12\.2026/],
    [{ min_share: 95 }, /снимется при 100%\./],
    [{ state: "insufficient", reason: "новая", closed_since: null }, /неизвестна/],
    [{ state: null, closed_since: null }, /Еще не считали/],
    [{ enabled: false, state: null, closed_since: null }, /Не следим/],
  ])("итог словами %#", async (over, words) => {
    const { text } = await draw(gate(over));
    expect(text()).toMatch(words);
    if (over.state === "insufficient") expect(text()).not.toMatch(/В поиске \d/);
  });

  it("пороги: пусто это обычные, свои уходят числами, итог на экране новый", async () => {
    const setIndexGate = vi.fn().mockResolvedValue(gate({ min_share: 30, custom: { min_share: 30, min_pages: null }, state: "open", closed_since: null }));
    const { text } = await draw(gate(), { setIndexGate });
    expect([share().value, share().placeholder, pages().value, pages().placeholder]).toEqual(["", "60", "", "20"]);
    type(share(), " 30 ");
    press("Сохранить");
    await screen.findByText("Пороги сохранены.");
    expect(setIndexGate).toHaveBeenCalledExactlyOnceWith("7", { enabled: true, min_share: 30, min_pages: null });
    expect(share().value).toBe("30");
    expect(text()).toMatch(/В порядке/);
  });

  it("вне пределов запрос не уходит; отказ сервера оставляет набранное", async () => {
    const setIndexGate = vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403));
    await draw(gate(), { setIndexGate });
    type(pages(), "4");
    press("Сохранить");
    expect(screen.getByRole("alert").textContent).toBe("Статей: целое число от 5 до 100 или пусто.");
    type(pages(), "30");
    type(share(), "101");
    press("Сохранить");
    expect(screen.getByRole("alert").textContent).toMatch(/^Доля/);
    expect(setIndexGate).not.toHaveBeenCalled();
    type(share(), "");
    press("Сохранить");
    await waitFor(() => expect(setIndexGate).toHaveBeenCalledTimes(1));
    await waitFor(() => expect((screen.getByRole("button", { name: "Сохранить" }) as HTMLButtonElement).disabled).toBe(false));
    expect(pages().value).toBe("30");
    expect(screen.getByRole("alert")).toBeTruthy();
  });

  it("выключить и включить: свои пороги остаются", async () => {
    const own = { custom: { min_share: 50, min_pages: 10 }, min_share: 50, min_pages: 10 };
    const setIndexGate = vi.fn().mockResolvedValueOnce(gate({ ...own, enabled: false, state: null, closed_since: null })).mockResolvedValue(gate(own));
    await draw(gate(own), { setIndexGate });
    press("Не следить");
    await screen.findByText("Больше не следим.");
    expect(screen.queryByRole("button", { name: "Сохранить" })).toBeNull();
    press("Следить");
    await screen.findByText("Следим, итог пересчитан.");
    expect(setIndexGate.mock.calls).toEqual([["7", { enabled: false, min_share: 50, min_pages: 10 }], ["7", { enabled: true, min_share: 50, min_pages: 10 }]]);
  });

  it("паузу поставил прошлый запрос, ответ которого потерялся: экран показывает паузу, другой отказ виден", async () => {
    const pauseClientPublishing = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockRejectedValue(new ApiRequestError("already_paused", 409));
    const { onPaused } = await draw(gate(), { pauseClientPublishing });
    press("Поставить выпуск на паузу");
    await screen.findByRole("alert");
    expect(onPaused).not.toHaveBeenCalled();
    press("Поставить выпуск на паузу");
    await screen.findByText("Выпуск уже на паузе.");
    expect(onPaused).toHaveBeenCalledTimes(1);
  });

  it("тестовый или архивный проект: сказано, что расчета и сообщений нет", async () => {
    const words = /Ночного расчета и сообщений по этому проекту нет/;
    expect((await draw(gate({ silent: true }))).text()).toMatch(words);
    cleanup();
    expect((await draw(gate())).text()).not.toMatch(words);
  });

  it("отправка формы выключенную проверку не включает", async () => {
    const off = gate({ enabled: false, state: null, closed_since: null });
    const { api } = await draw(off, { setIndexGate: vi.fn().mockResolvedValue(off) });
    fireEvent.submit(share().form!);
    await screen.findByText("Пороги сохранены.");
    expect(api.setIndexGate).toHaveBeenCalledExactlyOnceWith("7", { enabled: false, min_share: null, min_pages: null });
  });

  it("пауза: только при тревоге, клиенту уходит показанная причина, второй раз не предлагается", async () => {
    const { api, onPaused } = await draw(gate());
    expect(screen.getByText(/клиент увидит: «Выпуск приостановлен\.»/)).toBeTruthy();
    press("Поставить выпуск на паузу");
    await screen.findByText("Выпуск уже на паузе.");
    expect(api.pauseClientPublishing).toHaveBeenCalledExactlyOnceWith("7", "Выпуск приостановлен.");
    expect(onPaused).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: /на паузу/ })).toBeNull();
    cleanup();
    await draw(gate({ state: "open", closed_since: null }));
    expect(screen.queryByRole("button", { name: /на паузу/ })).toBeNull();
    cleanup();
    await draw(gate({ state: "insufficient", reason: "few_pages" })); // данных мало, но тревога не снята
    expect(screen.getByRole("button", { name: /на паузу/ })).toBeTruthy();
  });

  it("не загрузилось: не «все хорошо», а повтор", async () => {
    const getIndexGate = vi.fn().mockRejectedValueOnce(new ApiRequestError("bad_response", 502)).mockResolvedValue(gate());
    await draw(gate(), { getIndexGate });
    expect(await screen.findByText("Проверка не загрузилась.")).toBeTruthy();
    press("Повторить");
    expect(await screen.findByText(/В поиске 8 из 20/)).toBeTruthy();
  });

  it("порог из поля", () => {
    expect(["", "  ", "5", "100", "4", "101", "5.5", "-6", "1e2", "пять"].map((x) => threshold(x, [5, 100]))).toEqual([null, null, 5, 100, undefined, undefined, undefined, undefined, undefined, undefined]);
  });

  it("неполный ответ это сбой; адрес, метод и тело запроса", async () => {
    for (const bad of [{}, { ...RAW, enabled: "да" }, { ...RAW, limits: {} }, { ...RAW, defaults: { min_share: 60 } }]) expect(() => normalizeIndexGate(bad)).toThrow("bad_response");
    const fetch = vi.fn().mockImplementation(async () => new Response(JSON.stringify(RAW), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetch);
    const api = createHttpApi();
    await api.getIndexGate("a/b");
    await api.setIndexGate("a/b", { enabled: true, min_share: 30, min_pages: null });
    expect(fetch.mock.calls.map(([url, init]) => [new URL(String(url)).pathname, init?.method ?? "GET"])).toEqual([["/api/admin/clients/a%2Fb/index-gate", "GET"], ["/api/admin/clients/a%2Fb/index-gate", "PUT"]]);
    expect(JSON.parse(fetch.mock.calls[1]![1].body)).toEqual({ enabled: true, min_share: 30, min_pages: null });
  });
});
