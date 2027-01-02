import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizePublisherGuard } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type PublisherGuard } from "../api/types";
import { CHANGED, CONFIRM_GAP, CONFIRM_RESTORED, HOLD_CONFIRM, HOLD_NOT_CONFIRMED, NOT_READY, NOTE_SHORT, reasonText, visibleLength, windowStart } from "./holdModel";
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
  const onChanged = vi.fn();
  const api = { getPublisherGuard: get, releasePublisherGuard: release, ...more } as unknown as Api;
  const at = (version: number) => <ApiProvider api={api}><MemoryRouter><SendingHold version={version} onChanged={onChanged} /></MemoryRouter></ApiProvider>;
  const view = render(at(0));
  return { release, onChanged, refresh: () => view.rerender(at(1)) };
}
const button = () => screen.findByRole("button", { name: "Снять запрет" }) as Promise<HTMLButtonElement>;
const block = () => screen.queryByRole("region", { name: "Отправка остановлена" });
const fill = async (confirm = CONFIRM_GAP) => {
  await userEvent.type(screen.getByLabelText("Что проверено"), NOTE);
  await userEvent.click(screen.getByLabelText(confirm));
};

describe("«Отправка остановлена» (Issue #2126)", () => {
  it("запрета нет: блока нет", async () => {
    const get = vi.fn().mockResolvedValue(free);
    draw(get);
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(await screen.findByRole("button", { name: "Включить запрет" })).toBeTruthy();
    expect(block()).toBeNull();
    expect(screen.queryByText(/Не удалось/)).toBeNull();
  });

  it("сбой чтения виден: это не «запрета нет»", async () => {
    draw(vi.fn().mockRejectedValueOnce(new ApiRequestError("bad_response", 502)).mockResolvedValue(held));
    await screen.findByText(/Не удалось узнать, стоит ли отправка/);
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await button()).toBeTruthy();
  });

  it("без записи и без отметки запрос не уходит, с ними уходит и блок исчезает", async () => {
    const { release, onChanged } = draw(vi.fn().mockResolvedValue(held));
    await userEvent.click(await button());
    expect(screen.getByText(NOTE_SHORT)).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Что проверено"), NOTE);
    await userEvent.click(await button());
    expect(screen.getByText(/Поставьте отметку/)).toBeTruthy();
    expect(release).not.toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText(CONFIRM_GAP));
    await userEvent.click(await button());
    await waitFor(() => expect(block()).toBeNull());
    expect(release).toHaveBeenCalledWith({ note: NOTE, confirmed: true, without_ext: false });
    expect(onChanged).toHaveBeenCalledTimes(1);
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
    expect(block()).toBeNull();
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
    expect(block()).toBeNull();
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
    const { release, onChanged } = draw(vi.fn().mockResolvedValueOnce(held).mockResolvedValue(free));
    await button();
    await fill();
    await userEvent.click(await button());
    await waitFor(() => expect(block()).toBeNull());
    expect(release).not.toHaveBeenCalled();
    expect(onChanged).toHaveBeenCalledTimes(1);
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
    await waitFor(() => expect(block()).toBeNull());
    expect(release).toHaveBeenCalledTimes(2);
  });

  it("записи публикатора в базе нет: снимать нечего, кнопки нет", async () => {
    draw(vi.fn().mockResolvedValue({ ...held, hold_since: null, hold_reason: "guard_missing" }));
    expect(await screen.findByText(NOT_READY)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Снять запрет" })).toBeNull();
  });

  it("«Обновить» страницы перечитывает блок", async () => {
    const { refresh, onChanged } = draw(vi.fn().mockResolvedValueOnce(held).mockResolvedValue(free));
    await button();
    refresh();
    await waitFor(() => expect(block()).toBeNull());
    expect(onChanged).toHaveBeenCalledTimes(1);
  });
});

describe("включение запрета человеком (Issue #2176)", () => {
  const manual: PublisherGuard = { ...held, hold_reason: "manual", hold_since: "2026-12-30T02:00:00+00:00", missing_imports: ["release", "ext"] };
  const open = async (name: string) => { await userEvent.click(await screen.findByRole("button", { name })); };
  // три дня назад от настоящих часов: экран не берет время старше года
  const copied = Math.floor(Date.now() / 60_000) * 60_000 - 3 * 86_400_000;
  const when = (value = new Date(copied + 3 * 3_600_000).toISOString().slice(0, 16)) => fireEvent.change(screen.getByLabelText("Время копии или снимка, по Москве"), { target: { value } });

  it("запрета нет: без времени и отметки запрос не уходит, с ними уходит время по Москве и виден блок", async () => {
    const hold = vi.fn().mockResolvedValue(manual);
    const { onChanged } = draw(vi.fn().mockResolvedValue(free), undefined, { holdPublisherGuard: hold });
    await open("Включить запрет");
    await open("Включить запрет");
    expect(screen.getByText(/Укажите дату и время/)).toBeTruthy();
    when();
    await open("Включить запрет");
    expect(screen.getByText(HOLD_NOT_CONFIRMED)).toBeTruthy();
    expect(hold).not.toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText(HOLD_CONFIRM));
    await open("Включить запрет");
    await waitFor(() => expect(block()).toBeTruthy());
    expect(hold).toHaveBeenCalledTimes(1);
    expect(hold).toHaveBeenCalledWith({ window_from: new Date(copied).toISOString() });
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("запрет уже действует: включается заново, отметки снятия сброшены, форма закрыта", async () => {
    const none: PublisherGuard = { ...held, imports: { ...held.imports, ext: null }, missing_imports: ["ext"] };
    const hold = vi.fn().mockResolvedValue({ ...none, hold_reason: "manual", hold_since: manual.hold_since });
    const { release } = draw(vi.fn().mockResolvedValue(none), undefined, { holdPublisherGuard: hold });
    await button();
    await fill();
    await userEvent.click(screen.getByLabelText(/не настроена/));
    expect((await button()).disabled).toBe(false);
    await open("Включить запрет заново");
    when();
    await userEvent.click(screen.getByLabelText(HOLD_CONFIRM));
    await open("Включить запрет заново");
    await waitFor(() => expect(screen.queryByLabelText(HOLD_CONFIRM)).toBeNull());
    expect((screen.getByLabelText(CONFIRM_RESTORED) as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText(/не настроена/) as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText("Что проверено") as HTMLTextAreaElement).value).toBe("");
    expect((await button()).disabled).toBe(true);
    expect(release).not.toHaveBeenCalled();
  });

  it("запрет сменился сам: отметка «Доставка статей клиентов не настроена» сброшена", async () => {
    const none: PublisherGuard = { ...held, imports: { ...held.imports, ext: null }, missing_imports: ["ext"] };
    draw(vi.fn().mockResolvedValueOnce(none).mockResolvedValue({ ...none, hold_since: manual.hold_since }));
    await userEvent.click(await screen.findByLabelText(/не настроена/));
    await userEvent.click(screen.getByRole("button", { name: "Проверить снова" }));
    await waitFor(() => expect((screen.getByLabelText(/не настроена/) as HTMLInputElement).checked).toBe(false));
  });

  it("записи публикатора нет: включить можно и тут", async () => {
    draw(vi.fn().mockResolvedValue({ ...held, hold_since: null, hold_reason: "guard_missing" }), undefined, { holdPublisherGuard: vi.fn().mockResolvedValue(manual) });
    await open("Включить запрет");
    expect(screen.queryByText(/прежняя не засчитается/)).toBeNull();
    when();
    await userEvent.click(screen.getByLabelText(HOLD_CONFIRM));
    await open("Включить запрет");
    expect(await button()).toBeTruthy();
  });

  it("отказ сервера понятен, набранное цело; чтение, начатое до включения, «запрета нет» не возвращает", async () => {
    let late: (g: PublisherGuard) => void = () => {};
    let done: (g: PublisherGuard) => void = () => {};
    const get = vi.fn().mockResolvedValueOnce(free).mockResolvedValueOnce(free).mockImplementationOnce(() => new Promise((ok) => { late = ok; }));
    const hold = vi.fn().mockRejectedValueOnce(new ApiRequestError("bad_request", 400, { detail: "bad_window" })).mockImplementationOnce(() => new Promise((ok) => { done = ok; }));
    const { refresh } = draw(get, undefined, { holdPublisherGuard: hold });
    await open("Включить запрет");
    when();
    await userEvent.click(screen.getByLabelText(HOLD_CONFIRM));
    await open("Включить запрет");
    expect(await screen.findByText(/позже текущего/)).toBeTruthy();
    expect((screen.getByLabelText(HOLD_CONFIRM) as HTMLInputElement).checked).toBe(true);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    await open("Включить запрет");
    await waitFor(() => expect(hold).toHaveBeenCalledTimes(2));
    refresh();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
    await act(async () => done(manual));
    await act(async () => late(free));
    expect(block()).toBeTruthy();
  });

  it.each([["network", 0], ["http_error", 502]])("ответа нет (%s %i): форма и отказ остаются, сказано, что запрет мог включиться", async (code, status) => {
    const lost = new ApiRequestError(code, status);
    draw(vi.fn().mockResolvedValueOnce(free).mockRejectedValue(lost), undefined, { holdPublisherGuard: vi.fn().mockRejectedValue(lost) });
    await open("Включить запрет");
    when();
    await userEvent.click(screen.getByLabelText(HOLD_CONFIRM));
    await open("Включить запрет");
    expect(await screen.findByText(/Не удалось узнать, стоит ли отправка/)).toBeTruthy();
    expect(screen.getByText(/Запрет мог включиться/)).toBeTruthy();
    expect((screen.getByLabelText(HOLD_CONFIRM) as HTMLInputElement).checked).toBe(true);
  });

  it("включение идет: кнопка снятия закрыта и не говорит «Снимаем»", async () => {
    draw(vi.fn().mockResolvedValue(held), undefined, { holdPublisherGuard: vi.fn(() => new Promise(() => {})) });
    await open("Включить запрет заново");
    when();
    await userEvent.click(screen.getByLabelText(HOLD_CONFIRM));
    await open("Включить запрет заново");
    expect((await button()).disabled).toBe(true);
  });

  it("ответ потерян, а запрет включился: блок виден после перечитывания, итоги ниже обновлены", async () => {
    const { onChanged } = draw(vi.fn().mockResolvedValueOnce(free).mockResolvedValue(manual), undefined, { holdPublisherGuard: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    await open("Включить запрет");
    when();
    await userEvent.click(screen.getByLabelText(HOLD_CONFIRM));
    await open("Включить запрет");
    await waitFor(() => expect(block()).toBeTruthy());
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("сервер просит код: ввод кода сам запрет не включает", async () => {
    const hold = vi.fn().mockRejectedValueOnce(new ApiRequestError("reauth_required", 403)).mockResolvedValue(manual);
    draw(vi.fn().mockResolvedValue(free), undefined, { holdPublisherGuard: hold, totpVerify: vi.fn().mockResolvedValue({}) });
    await open("Включить запрет");
    when();
    await userEvent.click(screen.getByLabelText(HOLD_CONFIRM));
    await open("Включить запрет");
    await userEvent.type(await screen.findByLabelText("Код из приложения"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(screen.queryByLabelText("Код из приложения")).toBeNull());
    expect(hold).toHaveBeenCalledTimes(1);
    await open("Включить запрет");
    await waitFor(() => expect(block()).toBeTruthy());
  });

  it("время поля московское, будущее и старше года не принимаются", () => {
    const now = Date.parse("2027-01-02T10:00:00Z");
    expect(windowStart("2027-01-02T13:00", now)).toEqual({ iso: "2027-01-02T10:00:00.000Z" });
    expect(windowStart("2027-01-02T13:01", now).error).toMatch(/позже текущего/);
    expect(windowStart("2026-01-01T13:00", now).iso).toBeTruthy();
    expect(windowStart("2025-12-31T13:00", now).error).toMatch(/год/);
    for (const bad of ["", "2027-01-02", "02.01.2027 05:00", "0002-01-02T05:00", "2027-13-02T05:00"]) expect(windowStart(bad, now).iso).toBeUndefined();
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
