import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { normalizeSiteReport } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type SiteReport as Report, type SiteReportChat } from "../api/types";
import * as files from "../saveBlob";
import { SiteReport } from "./SiteReport";

const chat = (over: Partial<SiteReportChat> = {}): SiteReportChat => ({ id: "c1", type: "group", title: "Кухни", weekly: false, state: "active", sent: null, ...over });
const report = (over: Partial<Report> = {}): Report => ({
  week_start: "2026-12-14", week_end: "2026-12-20", waiting: null, bot: true,
  lines: ["Echo AI: отчет за неделю", "Сайт: example.ru", "Визиты без роботов (Метрика): 1 240, было 1 103, +12,4 %"], chats: [chat()], ...over,
});

function mount(api: Partial<Api>, owner = true) {
  const onSetup = vi.fn(), onClose = vi.fn();
  render(<ApiProvider api={api as Api}><SiteReport projectId="p2" host="example.ru" owner={owner} onSetup={onSetup} onClose={onClose} /></ApiProvider>);
  return { onSetup, onClose };
}

describe("отчет сайта в списке", () => {
  it("показывает неделю, скачивает файл и отправляет в чат этого сайта", async () => {
    const save = vi.spyOn(files, "saveBlob").mockImplementation(() => {});
    const siteReport = vi.fn().mockResolvedValueOnce(report()).mockResolvedValue(report({ chats: [chat({ weekly: true, sent: "pending" })] }));
    const pdf = new Blob(["x"]);
    const api = { siteReport, siteReportPdf: vi.fn(async (_id: string, _week: string) => pdf), sendSiteReport: vi.fn(async () => ({ now: true })) };
    mount(api);
    const box = screen.getByRole("region", { name: "Отчет example.ru" });
    expect(await within(box).findByText(/1 240, было 1 103/)).toBeTruthy();
    expect(within(box).getByText("Неделя 14.12.2026 - 20.12.2026")).toBeTruthy();
    expect(within(box).queryByText(/прежнего адреса/)).toBeNull();
    expect(within(box).getByText(/после отправки отчет будет приходить сам/)).toBeTruthy();
    await userEvent.click(within(box).getByRole("button", { name: "Скачать PDF" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith(pdf, "example.ru 2026-12-14.pdf"));
    await userEvent.click(within(box).getByRole("button", { name: "Отправить в Telegram" }));
    expect(api.sendSiteReport).toHaveBeenCalledWith("p2", "c1", "2026-12-14");
    expect(api.siteReportPdf).toHaveBeenCalledWith("p2", "2026-12-14");
    expect(await within(box).findByText(/поставлен в очередь/)).toBeTruthy();
    expect(await within(box).findByText("В очереди")).toBeTruthy();
    expect(within(box).queryByRole("button", { name: "Отправить в Telegram" })).toBeNull();
  });

  it("ночью честно говорит, что отчет придет утром", async () => {
    mount({ siteReport: vi.fn(async () => report()), sendSiteReport: vi.fn(async () => ({ now: false })) });
    await userEvent.click(await screen.findByRole("button", { name: "Отправить в Telegram" }));
    expect(await screen.findByText(/в ближайшие 10:00/)).toBeTruthy();
  });

  it("отказ сервера называет словами, отчет остается на экране", async () => {
    mount({ siteReport: vi.fn(async () => report()), sendSiteReport: vi.fn(async () => { throw new ApiRequestError("already_sent", 409); }) });
    await userEvent.click(await screen.findByRole("button", { name: "Отправить в Telegram" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Отчет за эту неделю в этот чат уже уходил.");
    expect(screen.getByText(/1 240/)).toBeTruthy();
  });

  it("собралась новая неделя: показывает ее и просит повторить, старую не отправляет", async () => {
    const siteReport = vi.fn().mockResolvedValueOnce(report()).mockResolvedValue(report({ week_start: "2026-12-21", week_end: "2026-12-27" }));
    mount({ siteReport, sendSiteReport: vi.fn(async () => { throw new ApiRequestError("report_changed", 409); }) });
    await userEvent.click(await screen.findByRole("button", { name: "Отправить в Telegram" }));
    expect(await screen.findByText("Неделя 21.12.2026 - 27.12.2026")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("Посмотрите его и повторите");
  });

  it("неудачную отправку называет и дает повторить, без бота объясняет неактивную кнопку", async () => {
    mount({ siteReport: vi.fn(async () => report({ bot: false, chats: [chat({ sent: "failed" })] })) });
    const button = await screen.findByRole<HTMLButtonElement>("button", { name: "Отправить в Telegram" });
    expect(button.disabled).toBe(true);
    expect(screen.getByText(/Прошлая отправка не удалась/)).toBeTruthy();
    expect(screen.getByText("Telegram-бот еще не подключен.")).toBeTruthy();
  });

  it("отмененную отправку сбоем не называет", async () => {
    mount({ siteReport: vi.fn(async () => report({ chats: [chat({ sent: "cancelled" })] })) });
    expect(await screen.findByText(/Прошлая отправка отменена/)).toBeTruthy();
    expect(screen.queryByText(/не удалась/)).toBeNull();
  });

  it("после смены адреса называет прежний и в тексте, и в имени файла", async () => {
    const save = vi.spyOn(files, "saveBlob").mockImplementation(() => {});
    const lines = ["Echo AI: отчет за неделю", "Сайт: www.old.example", "Визиты без роботов (Метрика): 5"];
    mount({ siteReport: vi.fn(async () => report({ lines })), siteReportPdf: vi.fn(async () => new Blob(["x"])) });
    expect(await screen.findByText("Числа прежнего адреса: old.example")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Скачать PDF" }));
    await waitFor(() => expect(save).toHaveBeenLastCalledWith(expect.anything(), "old.example 2026-12-14.pdf"));
  });

  it("без чатов ведет подключить, на паузе и без права не предлагает отправку", async () => {
    const { onSetup } = mount({ siteReport: vi.fn(async () => report({ chats: [] })) });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить чат Telegram" }));
    expect(onSetup).toHaveBeenCalled();
  });

  it("чат на паузе и заблокированный только названы", async () => {
    mount({ siteReport: vi.fn(async () => report({ chats: [chat({ state: "paused" }), chat({ id: "c2", type: "private", title: null, state: "blocked" })] })) }, false);
    expect(await screen.findByText("На паузе")).toBeTruthy();
    expect(screen.getByText("Бот не может писать")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Telegram|Чаты/ })).toBeNull();
  });

  it("нет собранной недели: причина вместо пустого отчета и файла", async () => {
    mount({ siteReport: vi.fn(async () => report({ week_start: null, week_end: null, lines: [], waiting: "waiting", chats: [chat()] })) });
    expect(await screen.findByText(/еще собирается/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /PDF|Отправить/ })).toBeNull();
  });

  it("незнакомое состояние чата не дает кнопки отправки", () => {
    const got = normalizeSiteReport({ week_start: "2026-12-14", week_end: "2026-12-20", lines: ["a", 5], chats: [{ id: "x", type: "robot", state: "new" }] });
    expect(got.chats[0]).toMatchObject({ type: "private", state: "blocked", weekly: false, sent: null });
    expect(got.lines).toEqual(["a"]);
    expect(normalizeSiteReport({ week_start: null, lines: ["a"] })).toMatchObject({ week_start: null, lines: [], chats: [] });
  });
});
