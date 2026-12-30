import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizePublisherGuard } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type PublisherGuard } from "../api/types";
import { CHANGED, CONFIRM_GAP, CONFIRM_RESTORED, NOT_READY, NOTE_SHORT, reasonText, visibleLength } from "./holdModel";
import SendingHold from "./SendingHold";

afterEach(cleanup);

const T = "2026-12-30T01:00:00+00:00";
const held: PublisherGuard = {
  held: true, hold_since: T, hold_reason: "run_gap", window_from: "2026-12-29T17:00:00+00:00",
  imports: { release: { started_at: T, missing: 0 }, ext: { started_at: T, missing: 0 } }, missing_imports: [], restore_check: 3, unknown_needs_human: 0,
};
const free: PublisherGuard = { ...held, held: false, hold_since: null, hold_reason: "" };
const NOTE = "сервер перезагружали, копию не восстанавливали";

function draw(get: ReturnType<typeof vi.fn>, release = vi.fn().mockResolvedValue(free), more = {}) {
  const onReleased = vi.fn();
  const api = { getPublisherGuard: get, releasePublisherGuard: release, ...more } as unknown as Api;
  const at = (version: number) => <ApiProvider api={api}><MemoryRouter><SendingHold version={version} onReleased={onReleased} /></MemoryRouter></ApiProvider>;
  const view = render(at(0));
  return { release, onReleased, refresh: () => view.rerender(at(1)) };
}
const button = () => screen.findByRole("button", { name: "Снять запрет" }) as Promise<HTMLButtonElement>;
const fill = async (confirm = CONFIRM_GAP) => {
  await userEvent.type(screen.getByLabelText("Что проверено"), NOTE);
  await userEvent.click(screen.getByLabelText(confirm));
};

describe("«Отправка остановлена» (Issue #2126)", () => {
  it("запрета нет: блока нет", async () => {
    const get = vi.fn().mockResolvedValue(free);
    draw(get);
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(screen.queryByRole("region")).toBeNull();
    expect(screen.queryByText(/Не удалось/)).toBeNull();
  });

  it("сбой чтения виден: это не «запрета нет»", async () => {
    draw(vi.fn().mockRejectedValueOnce(new ApiRequestError("bad_response", 502)).mockResolvedValue(held));
    await screen.findByText(/Не удалось узнать, стоит ли отправка/);
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await button()).toBeTruthy();
  });

  it("без записи и без отметки запрос не уходит, с ними уходит и блок исчезает", async () => {
    const { release, onReleased } = draw(vi.fn().mockResolvedValue(held));
    await userEvent.click(await button());
    expect(screen.getByText(NOTE_SHORT)).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Что проверено"), NOTE);
    await userEvent.click(await button());
    expect(screen.getByText(/Поставьте отметку/)).toBeTruthy();
    expect(release).not.toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText(CONFIRM_GAP));
    await userEvent.click(await button());
    await waitFor(() => expect(screen.queryByRole("region")).toBeNull());
    expect(release).toHaveBeenCalledWith({ note: NOTE, confirmed: true, without_ext: false });
    expect(onReleased).toHaveBeenCalledTimes(1);
  });

  it("не хватает загрузки статей: названа, со ссылкой, кнопка закрыта до «Проверить снова»", async () => {
    draw(vi.fn().mockResolvedValueOnce({ ...held, missing_imports: ["release", "ext"] }).mockResolvedValue(held));
    expect((await button()).disabled).toBe(true);
    expect(screen.getByRole("link", { name: "«Запуск API»" }).getAttribute("href")).toMatch(/launch-api\.yml$/);
    expect(screen.getByRole("link", { name: /Доставка статей/ }).getAttribute("href")).toMatch(/content-deliver\.yml$/);
    expect(screen.queryByLabelText(/не настроена/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Проверить снова" }));
    await waitFor(async () => expect((await button()).disabled).toBe(false));
  });

  it("доставка статей клиентов не настроена: только явной отметкой", async () => {
    const none: PublisherGuard = { ...held, imports: { ...held.imports, ext: null }, missing_imports: ["ext"] };
    const { release } = draw(vi.fn().mockResolvedValue(none));
    expect((await button()).disabled).toBe(true);
    await userEvent.click(screen.getByLabelText(/не настроена/));
    await fill();
    await userEvent.click(await button());
    expect(release).toHaveBeenCalledWith({ note: NOTE, confirmed: true, without_ext: true });
  });

  it("запрет включили заново, пока страница открыта: прежняя отметка не засчитана", async () => {
    const restored: PublisherGuard = { ...held, hold_reason: "manual", hold_since: "2026-12-30T01:30:00+00:00" };
    const { release } = draw(vi.fn().mockResolvedValueOnce(held).mockResolvedValue(restored));
    await button();
    await fill();
    await userEvent.click(await button());
    expect(await screen.findByText(CHANGED)).toBeTruthy();
    expect(release).not.toHaveBeenCalled();
    expect((screen.getByLabelText(CONFIRM_RESTORED) as HTMLInputElement).checked).toBe(false);
  });

  it("два чтения подряд: отметка, поставленная после первого ответа, ко второму запрету не относится", async () => {
    const restored: PublisherGuard = { ...held, hold_reason: "manual", hold_since: "2026-12-30T01:30:00+00:00" };
    const answers: ((g: PublisherGuard) => void)[] = [];
    const { refresh } = draw(vi.fn(() => new Promise<PublisherGuard>((ok) => { answers.push(ok); })));
    refresh();
    await waitFor(() => expect(answers.length).toBe(2));
    await act(async () => answers[0]!(held));
    expect(screen.queryByRole("region")).toBeNull();
    await act(async () => answers[1]!(restored));
    expect((await screen.findByLabelText(CONFIRM_RESTORED) as HTMLInputElement).checked).toBe(false);
  });

  it("новый запрет показало «Обновить» уже после нажатия: прежняя отметка на него не переходит", async () => {
    const restored: PublisherGuard = { ...held, hold_reason: "manual", hold_since: "2026-12-30T01:30:00+00:00" };
    let slow: (g: PublisherGuard) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(held).mockImplementationOnce(() => new Promise((ok) => { slow = ok; })).mockResolvedValue(restored);
    const { release, refresh } = draw(get);
    await button();
    await fill();
    await userEvent.click(await button());
    refresh();
    await screen.findByLabelText(CONFIRM_RESTORED);
    await act(async () => slow(restored));
    expect(release).not.toHaveBeenCalled();
    expect(screen.getByText(CHANGED)).toBeTruthy();
  });

  it("чтение, начатое до снятия, прежний запрет не возвращает", async () => {
    let late: (g: PublisherGuard) => void = () => {};
    let done: (g: PublisherGuard) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(held).mockResolvedValueOnce(held)
      .mockImplementationOnce(() => new Promise((ok) => { late = ok; }));
    const { release, refresh } = draw(get, vi.fn(() => new Promise((ok) => { done = ok; })) as never);
    await button();
    await fill();
    await userEvent.click(await button());
    await waitFor(() => expect(release).toHaveBeenCalled());
    refresh();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
    await act(async () => done(free));
    await act(async () => late(held));
    expect(screen.queryByRole("region")).toBeNull();
  });

  it("клиентов из статей нет в базе: сказано до снятия", async () => {
    draw(vi.fn().mockResolvedValue({ ...held, imports: { ...held.imports, ext: { started_at: T, missing: 2 } } }));
    expect(await screen.findByText("Нет в базе клиентов: 2.")).toBeTruthy();
  });

  it("«Проверить снова» убирает прежний отказ", async () => {
    draw(vi.fn().mockResolvedValue(held), vi.fn().mockRejectedValue(new ApiRequestError("bad_request", 400, { detail: "import_needed" })));
    await button();
    await fill();
    await userEvent.click(await button());
    await screen.findByText(/Сначала повторите загрузку статей/);
    await userEvent.click(await screen.findByRole("button", { name: "Проверить снова" }));
    await waitFor(() => expect(screen.queryByText(/Сначала повторите загрузку статей/)).toBeNull());
  });

  it("другой сотрудник уже снял: второго запроса нет", async () => {
    const { release, onReleased } = draw(vi.fn().mockResolvedValueOnce(held).mockResolvedValue(free));
    await button();
    await fill();
    await userEvent.click(await button());
    await waitFor(() => expect(screen.queryByRole("region")).toBeNull());
    expect(release).not.toHaveBeenCalled();
    expect(onReleased).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["import_needed", /Сначала повторите загрузку статей/],
    ["base_changed", /Базу восстановили или перенесли уже после/],
    ["note_short", /не меньше 10 знаков/],
  ])("отказ сервера %s понятным текстом, запись цела", async (code, text) => {
    draw(vi.fn().mockResolvedValue(held), vi.fn().mockRejectedValue(new ApiRequestError("bad_request", 400, { detail: code })));
    await button();
    await fill();
    await userEvent.click(await button());
    expect(await screen.findByText(text)).toBeTruthy();
    expect((screen.getByLabelText("Что проверено") as HTMLTextAreaElement).value).toBe(NOTE);
  });

  it("сервер просит код: ввод кода сам запрет не снимает, кнопку нажимают еще раз", async () => {
    const release = vi.fn().mockRejectedValueOnce(new ApiRequestError("reauth_required", 403)).mockResolvedValue(free);
    const totpVerify = vi.fn().mockResolvedValue({});
    draw(vi.fn().mockResolvedValue(held), release, { totpVerify });
    await button();
    await fill();
    await userEvent.click(await button());
    await userEvent.type(await screen.findByLabelText("Код из приложения"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(screen.queryByLabelText("Код из приложения")).toBeNull());
    expect(totpVerify).toHaveBeenCalledWith("123456");
    expect(release).toHaveBeenCalledTimes(1);
    await userEvent.click(await button());
    await waitFor(() => expect(screen.queryByRole("region")).toBeNull());
    expect(release).toHaveBeenCalledTimes(2);
  });

  it("записи публикатора в базе нет: снимать нечего, кнопки нет", async () => {
    draw(vi.fn().mockResolvedValue({ ...held, hold_since: null, hold_reason: "guard_missing" }));
    expect(await screen.findByText(NOT_READY)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Снять запрет" })).toBeNull();
  });

  it("«Обновить» страницы перечитывает блок", async () => {
    const { refresh, onReleased } = draw(vi.fn().mockResolvedValueOnce(held).mockResolvedValue(free));
    await button();
    refresh();
    await waitFor(() => expect(screen.queryByRole("region")).toBeNull());
    expect(onReleased).toHaveBeenCalledTimes(1);
  });
});

describe("разбор ответа и слова", () => {
  it("ответ сервера", () => {
    expect(normalizePublisherGuard({
      held: true, hold_since: T, hold_reason: "run_gap", window_from: null, imports: { release: { started_at: T, sha: "a", missing: 2 }, ext: null },
      missing_imports: ["ext", "новый"], restore_check: { pending: 2, failed: 1 }, unknown_needs_human: 4,
    })).toEqual({
      held: true, hold_since: T, hold_reason: "run_gap", window_from: null, imports: { release: { started_at: T, missing: 2 }, ext: null },
      missing_imports: ["ext"], restore_check: 3, unknown_needs_human: 4,
    });
    expect(() => normalizePublisherGuard({})).toThrow("bad_response");
    expect(() => normalizePublisherGuard({ held: true, imports: {}, restore_check: {}, missing_imports: null })).toThrow("bad_response");
    expect(() => normalizePublisherGuard({ held: true })).toThrow("bad_response");
  });

  it("невидимые знаки и пробелы не считаются, незнакомая причина не выдумывается", () => {
    expect(visibleLength("а б\u200b\n\u0000в")).toBe(3);
    expect(reasonText("новая")).toMatch(/неизвестна/);
  });
});
