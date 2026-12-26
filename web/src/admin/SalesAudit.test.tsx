import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeSiteAudits } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type SiteAudit } from "../api/types";
import { saveBlob } from "./ledgerModel";
import SalesAudit, { salesAuditErrorText } from "./SalesAudit";

vi.mock("./ledgerModel", () => ({ saveBlob: vi.fn() }));
vi.mock("./SiteBot", () => ({ default: () => null })); // свой тест: SiteBot.test.tsx

const row = (over: Partial<SiteAudit> = {}): SiteAudit => ({
  id: "r1", domain: "company.example", status: "done", site_status: "ok", by: "Дарина", created_at: "2026-12-24T15:00:00Z",
  checked_at: "2026-12-24T15:01:00Z", pages_checked: null, pages_total: null, error: null, pdf: true, ...over,
});

const STARTED = { id: "r1", domain: "company.example", saved_at: null };

function open(api: Partial<Api>, leads = false) {
  return render(<ApiProvider api={api as Api}><MemoryRouter><SalesAudit leads={leads} /></MemoryRouter></ApiProvider>);
}

afterEach(() => { vi.useRealTimers(); vi.mocked(saveBlob).mockClear(); });

describe("Аудит для продаж", () => {
  it("запускает проверку, показывает ход и перестает опрашивать, когда готово", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const listSiteAudits = vi.fn()
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([row({ status: "running", site_status: null, pdf: false, pages_checked: 5, pages_total: 40 })])
      .mockRejectedValueOnce(new ApiRequestError("network", 0))
      .mockResolvedValue([row()]);
    const startSiteAudit = vi.fn().mockResolvedValue(STARTED);
    open({ listSiteAudits, startSiteAudit });
    await screen.findByText("Проверок пока нет");
    const button = screen.getByRole("button", { name: "Проверить сайт" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Сайт"), { target: { value: " company.example " } });
    fireEvent.click(button);
    await screen.findByText("Страниц: 5 из 40");
    expect(startSiteAudit).toHaveBeenCalledWith("company.example", false);
    expect((screen.getByLabelText("Сайт") as HTMLInputElement).value).toBe("");
    expect(screen.queryByRole("button", { name: /Скачать PDF/ })).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(3000));
    screen.getByText(/Список не обновился/);
    await act(() => vi.advanceTimersByTimeAsync(3000));
    screen.getByRole("button", { name: "Скачать PDF: company.example" });
    expect(screen.queryByText(/Список не обновился/)).toBeNull();
    const calls = listSiteAudits.mock.calls.length;
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(listSiteAudits.mock.calls.length).toBe(calls);
  });

  it("«В заявки» есть у готового отчета и только у того, кому открыты заявки", async () => {
    const listSiteAudits = vi.fn().mockResolvedValue([row(), row({ id: "r2", domain: "closed.example", pdf: false, site_status: "bad_response" })]);
    const { unmount } = open({ listSiteAudits }, true);
    const link = await screen.findByRole("link", { name: "В заявки: company.example" });
    expect(link.getAttribute("href")).toBe("/admin/leads?add=company.example");
    expect(screen.queryByRole("link", { name: "В заявки: closed.example" })).toBeNull();
    unmount();
    open({ listSiteAudits });
    await screen.findByRole("button", { name: "Скачать PDF: company.example" });
    expect(screen.queryByRole("link", { name: /В заявки/ })).toBeNull();
  });

  it("сохраняет PDF под именем сайта, ошибку показывает словами", async () => {
    const file = new Blob(["%PDF-"]);
    const getSiteAuditPdf = vi.fn().mockResolvedValueOnce(file).mockRejectedValueOnce(new ApiRequestError("rate_limited", 429));
    open({ listSiteAudits: vi.fn().mockResolvedValue([row()]), getSiteAuditPdf });
    const button = await screen.findByRole("button", { name: "Скачать PDF: company.example" });
    fireEvent.click(button);
    await waitFor(() => expect(saveBlob).toHaveBeenCalledWith(file, "audit-company.example.pdf"));
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await screen.findByText("Слишком много скачиваний подряд. Повторите позже.");
    expect(saveBlob).toHaveBeenCalledTimes(1);
  });

  it("правки сайта это отдельный файл", async () => {
    const getSiteAuditPdf = vi.fn().mockResolvedValue(new Blob(["%PDF-"]));
    open({ listSiteAudits: vi.fn().mockResolvedValue([row()]), getSiteAuditPdf });
    fireEvent.click(await screen.findByRole("button", { name: "Правки сайта: company.example" }));
    await waitFor(() => expect(saveBlob).toHaveBeenCalledWith(expect.anything(), "pravki-company.example.pdf"));
    expect(getSiteAuditPdf).toHaveBeenCalledWith("r1", true);
  });

  it("список не загрузился после запуска: опрос повторяется сам, «проверок нет» не пишет", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const listSiteAudits = vi.fn().mockResolvedValueOnce([]).mockRejectedValueOnce(new ApiRequestError("network", 0))
      .mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue([row()]);
    open({ listSiteAudits, startSiteAudit: vi.fn().mockResolvedValue(STARTED) });
    await screen.findByText("Проверок пока нет");
    fireEvent.change(screen.getByLabelText("Сайт"), { target: { value: "company.example" } });
    fireEvent.click(screen.getByRole("button", { name: "Проверить сайт" }));
    await screen.findByText(/Список не обновился/);
    expect(screen.queryByText("Проверок пока нет")).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(3000));
    await act(() => vi.advanceTimersByTimeAsync(3000));
    screen.getByText("company.example");
  });

  it("поздний ответ старого опроса не стирает новую проверку", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const old = row({ id: "old", domain: "old.example", status: "running", site_status: null, pdf: false });
    let late: (v: SiteAudit[]) => void = () => undefined;
    const listSiteAudits = vi.fn().mockResolvedValueOnce([old])
      .mockImplementationOnce(() => new Promise<SiteAudit[]>((done) => { late = done; }))
      .mockResolvedValue([row({ id: "new", domain: "new.example", status: "queued", pdf: false }), old]);
    open({ listSiteAudits, startSiteAudit: vi.fn().mockResolvedValue(STARTED) });
    await screen.findByText("old.example");
    await act(() => vi.advanceTimersByTimeAsync(3000));
    fireEvent.change(screen.getByLabelText("Сайт"), { target: { value: "new.example" } });
    fireEvent.click(screen.getByRole("button", { name: "Проверить сайт" }));
    await screen.findByText("new.example");
    await act(async () => late([old]));
    screen.getByText("new.example");
  });

  it("раздел закрыли во время проверки: опрос прекращается", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const listSiteAudits = vi.fn().mockResolvedValueOnce([row({ status: "running", pdf: false })])
      .mockRejectedValue(new ApiRequestError("section_closed", 403));
    open({ listSiteAudits });
    await screen.findByText("Проверяем");
    await act(() => vi.advanceTimersByTimeAsync(3000));
    screen.getByText("Раздел закрыт");
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(listSiteAudits).toHaveBeenCalledTimes(2);
  });

  it("при отказе в запуске адрес остается в поле", async () => {
    open({ listSiteAudits: vi.fn().mockResolvedValue([]), startSiteAudit: vi.fn().mockRejectedValue(new ApiRequestError("bad_url", 422)) });
    const input = await screen.findByLabelText("Сайт") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "localhost" } });
    fireEvent.submit(input.form!);
    await screen.findByText(/Нужен адрес сайта/);
    expect(input.value).toBe("localhost");
  });

  it.each([
    [{ status: "queued" }, "В очереди"], [{ status: "failed", error: "timeout" }, "Сайт не уложился во время. Проверьте его еще раз."],
    [{ status: "failed", error: "internal" }, "Сбой на нашей стороне. Проверьте сайт еще раз."],
    [{ site_status: "unavailable" }, "Сайт не открылся."], [{ site_status: "bad_response" }, "Сайт ответил ошибкой."],
    [{ site_status: "bot_check" }, "Сайт показал проверку «вы не робот»."],
  ] as [Partial<SiteAudit>, string][])("без отчета объясняет причину: %j", async (over, text) => {
    open({ listSiteAudits: vi.fn().mockResolvedValue([row({ pdf: false, ...over })]) });
    await screen.findByText(text);
    expect(screen.queryByRole("button", { name: /Скачать PDF/ })).toBeNull();
  });

  it("готовый отчет предлагает сразу, новую проверку только по кнопке", async () => {
    const startSiteAudit = vi.fn().mockResolvedValueOnce({ id: "r7", domain: "company.example", saved_at: "2026-12-24T09:00:00Z" })
      .mockResolvedValueOnce(STARTED).mockResolvedValue({ id: "r8", domain: "company.example", saved_at: "2026-12-25T09:00:00Z" });
    const getSiteAuditPdf = vi.fn().mockResolvedValue(new Blob(["%PDF-"]));
    open({ listSiteAudits: vi.fn().mockResolvedValue([]), startSiteAudit, getSiteAuditPdf });
    const check = async () => {
      fireEvent.change(await screen.findByLabelText("Сайт"), { target: { value: "http://company.example" } });
      fireEvent.click(screen.getByRole("button", { name: "Проверить сайт" }));
    };
    await check();
    await screen.findByText(/company\.example уже проверяли 24\.12\.2026/);
    fireEvent.click(screen.getByRole("button", { name: "Скачать готовый PDF" }));
    await waitFor(() => expect(getSiteAuditPdf).toHaveBeenCalledWith("r7"));
    const again = screen.getByRole("button", { name: "Проверить заново" }) as HTMLButtonElement;
    await waitFor(() => expect(again.disabled).toBe(false));
    fireEvent.click(again);
    await waitFor(() => expect(screen.queryByText(/уже проверяли/)).toBeNull());
    expect(startSiteAudit).toHaveBeenLastCalledWith("http://company.example", true);
    await waitFor(() => expect((screen.getByLabelText("Сайт") as HTMLInputElement).value).toBe(""));
    await check();
    fireEvent.click(await screen.findByRole("button", { name: "Проверить заново" }));
    await screen.findByText(/проверяли меньше 15 минут назад/);
    expect(screen.queryByRole("button", { name: "Проверить заново" })).toBeNull();
  });

  it("закрытый раздел и сбой загрузки", async () => {
    open({ listSiteAudits: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    await screen.findByText("Раздел закрыт");
    const listSiteAudits = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue([row()]);
    open({ listSiteAudits });
    await screen.findByText("Не удалось загрузить проверки");
    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await screen.findByText("company.example");
  });
});

describe("разбор ответа сервера", () => {
  it("поля доходят до экрана, неполный ответ это ошибка, а не пустой список", () => {
    expect(normalizeSiteAudits({ items: [row({ status: "running", pages_checked: 5, pages_total: 40 })] }))
      .toEqual([row({ status: "running", pages_checked: 5, pages_total: 40 })]);
    expect(normalizeSiteAudits({ items: [{ id: "x", domain: "a.example", status: "новое", pdf: "да" }] })[0])
      .toMatchObject({ status: "failed", pdf: false, by: null, pages_checked: null });
    expect(() => normalizeSiteAudits({})).toThrow();
  });

  it("запуск проверки: ответ настоящего клиента", async () => {
    const send = vi.fn(async () => new Response(JSON.stringify({ id: "r1", domain: "a.example", saved_at: "2026-12-24T09:00:00+00:00" }), { status: 200, headers: { "content-type": "application/json" } }));
    const api = createHttpApi("https://api.example", send as unknown as typeof fetch);
    expect(await api.startSiteAudit("a.example", true)).toEqual({ id: "r1", domain: "a.example", saved_at: "2026-12-24T09:00:00+00:00" });
    expect(JSON.parse(String((send.mock.calls as unknown as [string, RequestInit][])[0][1].body))).toEqual({ url: "a.example", again: true });
  });

  it("правки просит отдельным признаком", async () => {
    const fetcher = vi.fn().mockImplementation(async () => new Response("%PDF-", { headers: { "content-type": "application/pdf" } }));
    vi.stubGlobal("fetch", fetcher);
    const api = createHttpApi();
    await api.getSiteAuditPdf("r1", true);
    await api.getSiteAuditPdf("r1");
    expect(fetcher.mock.calls.map((c) => String(c[0]).split("site-audits/")[1])).toEqual(["r1/pdf?fixes=true", "r1/pdf"]);
    vi.unstubAllGlobals();
  });

  it("вместо PDF пришло другое: файл не сохраняется", async () => {
    const send = vi.fn(async () => new Response("{}", { status: 200, headers: { "content-type": "application/json" } }));
    const api = createHttpApi("https://api.example", send as unknown as typeof fetch);
    await expect(api.getSiteAuditPdf("r/1")).rejects.toMatchObject({ code: "not_ready" });
    expect(String((send.mock.calls as unknown[][])[0][0])).toContain("/api/admin/site-audits/r%2F1/pdf");
    expect(salesAuditErrorText(new ApiRequestError("site_unavailable", 409))).toContain("не открылся");
  });
});
