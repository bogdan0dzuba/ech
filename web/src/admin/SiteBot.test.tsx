import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizeSiteBot, normalizeSiteBotCode } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api } from "../api/types";
import SiteBot from "./SiteBot";

const OFF = { linked: false, code_pending: false, bot: "echo_bot" };
const ON = { linked: true, code_pending: false, bot: "echo_bot" };
const code = (minutes: number) => ({ link: "https://t.me/echo_bot?start=site-AbCdEfGhIjKlMnOpQrStUv", expires_at: new Date(Date.now() + minutes * 60_000).toISOString() });

const open = (api: Partial<Api>) => render(<ApiProvider api={api as Api}><SiteBot /></ApiProvider>);

afterEach(() => vi.useRealTimers());

describe("диагностика в Telegram", () => {
  it("дает ссылку и сама замечает, что чат подключен", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSiteBot = vi.fn().mockResolvedValueOnce(OFF).mockResolvedValueOnce({ ...OFF, code_pending: true }).mockResolvedValue(ON);
    open({ getSiteBot, issueSiteBotCode: vi.fn().mockResolvedValue(code(30)) });
    fireEvent.click(await screen.findByRole("button", { name: "Подключить бота" }));
    expect((await screen.findByRole("link", { name: "Открыть бота" })).getAttribute("href")).toContain("?start=site-");
    await act(() => vi.advanceTimersByTimeAsync(3000));
    screen.getByRole("link", { name: "Открыть бота" });
    await act(() => vi.advanceTimersByTimeAsync(3000));
    screen.getByText("Подключена");
    expect(screen.queryByRole("link", { name: "Открыть бота" })).toBeNull();
    const calls = getSiteBot.mock.calls.length;
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(getSiteBot.mock.calls.length).toBe(calls);
  });

  it("перенос в другой чат ждет новую привязку, а не прежнюю", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSiteBot = vi.fn().mockResolvedValueOnce(ON).mockResolvedValue({ ...ON, code_pending: true });
    open({ getSiteBot, issueSiteBotCode: vi.fn().mockResolvedValue(code(30)) });
    fireEvent.click(await screen.findByRole("button", { name: "Подключить другой чат" }));
    await screen.findByRole("link", { name: "Открыть бота" });
    await act(() => vi.advanceTimersByTimeAsync(3000));
    screen.getByRole("link", { name: "Открыть бота" });
  });

  it("называет бота, зовет каждого админа, а подключенному дает команду для группы", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    const { unmount } = open({ getSiteBot: vi.fn().mockResolvedValue(OFF) });
    expect((await screen.findByRole("link", { name: "@echo_bot" })).getAttribute("href")).toBe("https://t.me/echo_bot");
    screen.getByText(/Каждый админ подключает свой Telegram сам/);
    expect(screen.queryByText(/diagnostika/)).toBeNull(); // до подключения бот в группе промолчит
    unmount();
    open({ getSiteBot: vi.fn().mockResolvedValue(ON) });
    fireEvent.click(await screen.findByRole("button", { name: "Копировать команду для группы" }));
    expect(writeText).toHaveBeenCalledWith("/diagnostika@echo_bot "); // без адреса: чужой сайт по ошибке не проверят
    screen.getByText(/отчет увидят все участники/);
    vi.unstubAllGlobals();
  });

  it("имени бота нет: ни пустой ссылки, ни команды", async () => {
    open({ getSiteBot: vi.fn().mockResolvedValue({ ...ON, bot: null }) });
    await screen.findByText("Подключена");
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(/diagnostika/)).toBeNull();
  });

  it("сбой связи: повтор есть, а удачный ответ убирает ошибку", async () => {
    const getSiteBot = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(OFF);
    open({ getSiteBot });
    fireEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    await screen.findByRole("button", { name: "Подключить бота" });
    expect(screen.queryByText(/Нет связи/)).toBeNull();
  });

  it("просроченную ссылку убирает и говорит об этом", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    open({ getSiteBot: vi.fn().mockResolvedValue(OFF), issueSiteBotCode: vi.fn().mockResolvedValue(code(0)) });
    fireEvent.click(await screen.findByRole("button", { name: "Подключить бота" }));
    await screen.findByRole("link", { name: "Открыть бота" });
    await act(() => vi.advanceTimersByTimeAsync(3000));
    screen.getByText("Время ссылки вышло. Получите новую.");
    screen.getByRole("button", { name: "Подключить бота" });
  });

  it("бот не настроен и отключение", async () => {
    const unlinkSiteBot = vi.fn().mockResolvedValue(OFF);
    open({ getSiteBot: vi.fn().mockResolvedValue(ON), unlinkSiteBot, issueSiteBotCode: vi.fn().mockRejectedValue(new ApiRequestError("not_configured", 409)) });
    fireEvent.click(await screen.findByRole("button", { name: "Подключить другой чат" }));
    await screen.findByText(/Бот Echo AI еще не настроен/);
    fireEvent.click(screen.getByRole("button", { name: "Отключить бота" }));
    await screen.findByText("Не подключена");
    expect(unlinkSiteBot).toHaveBeenCalledTimes(1);
  });

  it("чужая ссылка и неполный ответ это ошибка", () => {
    expect(normalizeSiteBotCode(code(30)).link).toContain("site-");
    for (const link of ["https://evil.example/?start=site-a", "https://t.me/echo_bot?start=bank-a", "https://t.me/echo_bot?start=a", null])
      expect(() => normalizeSiteBotCode({ link, expires_at: "2026-12-24T10:00:00Z" })).toThrow();
    expect(() => normalizeSiteBot({})).toThrow();
    expect(normalizeSiteBot({ linked: true, bot: "echo_bot" })).toEqual(ON);
    for (const bot of [undefined, null, 5, "a/b", "https://evil.example"]) expect(normalizeSiteBot({ linked: true, bot }).bot).toBeNull();
  });
});
