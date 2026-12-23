import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type AuditReportDetail, type AuditReportSummary, type Me } from "../api/types";
import { PENDING_KEY } from "../auditKey";
import { SessionProvider, useSession } from "../auth/session";
import { ToastHost } from "../ui/kit";
import Audit, { AuditPendingClaim, AuditReport } from "./Audit";

const KEY = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-AbCdE";
const owner: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const member: Me = { ...owner, membership_role: "member" };
const summary: AuditReportSummary = {
  id: "r1", domain: "example.ru", domain_display: "example.ru", status: "done", site_status: "ok",
  created_at: "2026-12-10T09:00:00Z", checked_at: "2026-12-10T09:00:20Z", claimed_at: "2026-12-11T09:00:00Z",
  totals: { checks: 3, ok: 1, problems: 1, no_data: 1 },
};
const detail: AuditReportDetail = {
  ...summary, error: null, totals: undefined, locked: false, preview: null, lead: { open: true },
  full: {
    checks: [
      { id: "robots", group: "site", title: "robots.txt", status: "problem", summary: "Сайт закрыт", detail: "Disallow: /", fix: "Уберите Disallow" },
      { id: "https", group: "site", title: "https", status: "ok", summary: "https работает", detail: "d", fix: "f" },
      { id: "metrika", group: "site", title: "Метрика", status: "no_data", summary: "Счетчик не найден", detail: "в тег-менеджере", fix: "f" },
    ],
    pending: [{ id: "ai_mentions", title: "Упоминают ли ваш сайт нейросети" }],
    totals: { checks: 3, ok: 1, problems: 1, no_data: 1 },
  },
} as unknown as AuditReportDetail;

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

async function show(path: string, me: Me, over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    authMethods: vi.fn().mockResolvedValue({ yandex: true, email: true }),
    listAuditReports: vi.fn().mockResolvedValue([summary]),
    getAuditReport: vi.fn().mockResolvedValue(detail),
    checkAuditClaim: vi.fn().mockResolvedValue({ already: false, report: { domain: "example.ru", domain_display: "example.ru", status: "done", created_at: summary.created_at, checked_at: summary.checked_at } }),
    claimAuditReport: vi.fn().mockResolvedValue({ claimed: true, report: summary }),
    getAuditPdf: vi.fn(),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready>
            <AuditPendingClaim />
            <Routes>
              <Route path="/audit" element={<Audit />} />
              <Route path="/audit/:id" element={<AuditReport />} />
            </Routes>
          </Ready>
        </MemoryRouter>
      </SessionProvider>
      <ToastHost />
    </ApiProvider>,
  );
  return api;
}

describe("Аудит сайта в кабинете", () => {
  beforeEach(() => sessionStorage.clear());

  it("список: проблемы и итоги без выдуманных нулей", async () => {
    await show("/audit", owner, { listAuditReports: vi.fn().mockResolvedValue([summary, { ...summary, id: "r2", domain_display: "slow.ru", status: "running", checked_at: null, totals: null }]) });
    expect(await screen.findByText("example.ru")).toBeTruthy();
    expect(screen.getByText(/1 проблема, в порядке: 1, нет данных: 1/)).toBeTruthy();
    expect(screen.getByText("Нет данных: проверка не закончена.")).toBeTruthy();
  });

  it("пустой список и форма привязки: ссылка превращается в ключ", async () => {
    const api = await show("/audit", owner, { listAuditReports: vi.fn().mockResolvedValue([]) });
    expect(await screen.findByText("Отчетов пока нет")).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Ссылка или ключ отчета"), `https://app.echo-ai.tech/login#audit=${KEY}`);
    await userEvent.click(screen.getByRole("button", { name: "Привязать отчет" }));
    await waitFor(() => expect(api.claimAuditReport).toHaveBeenCalledWith(KEY));
  });

  it("неверный ввод не уходит на сервер, чужой отчет объяснен без раскрытия причины", async () => {
    const api = await show("/audit", owner, { claimAuditReport: vi.fn().mockRejectedValue(new ApiRequestError("not_found", 404)) });
    await screen.findByText("example.ru");
    await userEvent.type(screen.getByLabelText("Ссылка или ключ отчета"), "привет");
    await userEvent.click(screen.getByRole("button", { name: "Привязать отчет" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Это не похоже на ключ отчета");
    expect(api.claimAuditReport).not.toHaveBeenCalled();
    await userEvent.clear(screen.getByLabelText("Ссылка или ключ отчета"));
    await userEvent.type(screen.getByLabelText("Ссылка или ключ отчета"), KEY);
    await userEvent.click(screen.getByRole("button", { name: "Привязать отчет" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Отчет не найден или ссылка устарела");
  });

  it("участник не привязывает отчеты", async () => {
    await show("/audit", member);
    await screen.findByText("example.ru");
    expect((screen.getByLabelText("Ссылка или ключ отчета") as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Привязать отчет" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("отчет: проблемы с советом, остальное, нет данных не выдан за «в порядке»", async () => {
    await show("/audit/r1", owner);
    expect(await screen.findByRole("heading", { name: "example.ru" })).toBeTruthy();
    expect(screen.getByText("Что исправить")).toBeTruthy();
    expect(screen.getByText(/Уберите Disallow/)).toBeTruthy();
    expect(screen.getByText("Нет данных")).toBeTruthy();
    expect(screen.getByText(/Проверок: 3\. Проблем: 1/)).toBeTruthy();
    expect(screen.getByText(/Дописывается позже: Упоминают ли ваш сайт нейросети/)).toBeTruthy();
  });

  it("при закрытии полного отчета обновляет карточку и запрашивает только открытую часть", async () => {
    const locked = { ...detail, locked: true, full: null, preview: { checks: [], totals: summary.totals } };
    const getAuditReport = vi.fn().mockResolvedValueOnce(detail).mockResolvedValue(locked);
    const getAuditPdf = vi.fn().mockRejectedValueOnce(new ApiRequestError("report_locked", 409))
      .mockRejectedValueOnce(new ApiRequestError("not_found", 404));
    await show("/audit/r1", owner, { getAuditReport, getAuditPdf });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Скачать полный PDF" }));
    expect(getAuditPdf).toHaveBeenCalledWith("r1", "full");
    const button = await screen.findByRole("button", { name: "Скачать открытую часть в PDF" });
    expect(screen.queryByText(/Уберите Disallow/)).toBeNull();
    getAuditReport.mockRejectedValueOnce(new ApiRequestError("not_found", 404));
    await user.click(button);
    expect(getAuditPdf).toHaveBeenLastCalledWith("r1", "preview");
    expect(await screen.findByText("Отчет не найден")).toBeTruthy();
    expect(screen.queryByText("Самое заметное")).toBeNull();
  });

  it("до контакта только открытая треть и объяснение, советов нет", async () => {
    const locked = {
      ...detail, locked: true, full: null,
      preview: { checks: [{ id: "robots", group: "site", title: "robots.txt", status: "problem", summary: "Сайт закрыт" }], totals: { checks: 3, ok: 1, problems: 1, no_data: 1, shown: 1, hidden: 2 } },
    };
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue(locked) });
    expect(await screen.findByText("Самое заметное")).toBeTruthy();
    expect(screen.getByText(/Проверок: 3\. Проблем: 1/)).toBeTruthy();
    expect(screen.getByText(/откроется, когда вы оставите контакт/)).toBeTruthy();
    expect(screen.queryByText("Что исправить")).toBeNull();
    expect(screen.queryByText(/Что сделать/)).toBeNull();
  });

  it("сбор контактов выключен: так и сказано", async () => {
    const locked = { ...detail, locked: true, full: null, lead: { open: false }, preview: { checks: [], totals: { checks: 3, ok: 1, problems: 1, no_data: 1 } } };
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue(locked) });
    expect(await screen.findByText(/Прием контактов сейчас выключен/)).toBeTruthy();
  });

  it("чужой или несуществующий отчет: одно и то же сообщение", async () => {
    await show("/audit/zzz", owner, { getAuditReport: vi.fn().mockRejectedValue(new ApiRequestError("not_found", 404)) });
    expect(await screen.findByText("Отчет не найден")).toBeTruthy();
  });

  it("сайт не открылся: предупреждение вместо «проблем нет»", async () => {
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue({ ...detail, site_status: "unavailable" }) });
    expect(await screen.findByText(/Сайт не открылся/)).toBeTruthy();
  });

  it("ключ из ссылки лендинга сам ничего не привязывает: сначала карточка, привязка только по кнопке", async () => {
    sessionStorage.setItem(PENDING_KEY, KEY);
    const api = await show("/audit", owner);
    expect(await screen.findByText("Привязать отчет аудита к кабинету?")).toBeTruthy();
    expect(screen.getAllByText("example.ru").length).toBeGreaterThan(0);
    await new Promise((r) => setTimeout(r, 50));
    expect(api.checkAuditClaim).toHaveBeenCalledWith(KEY);
    expect(api.claimAuditReport).not.toHaveBeenCalled(); // чужая ссылка не занимает место в кабинете без действия человека
    expect(sessionStorage.getItem(PENDING_KEY)).toBe(KEY);
    await userEvent.click(screen.getAllByRole("button", { name: "Привязать отчет" })[0]);
    await waitFor(() => expect(api.claimAuditReport).toHaveBeenCalledTimes(1));
    expect(api.claimAuditReport).toHaveBeenCalledWith(KEY);
    await waitFor(() => expect(sessionStorage.getItem(PENDING_KEY)).toBeNull());
    expect(await screen.findByRole("heading", { name: "example.ru" })).toBeTruthy();
  });

  it("«Не привязывать» стирает ключ и ничего не отправляет", async () => {
    sessionStorage.setItem(PENDING_KEY, KEY);
    const api = await show("/audit", owner);
    await userEvent.click(await screen.findByRole("button", { name: "Не привязывать" }));
    expect(api.claimAuditReport).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(PENDING_KEY)).toBeNull();
    await waitFor(() => expect(screen.queryByText("Привязать отчет аудита к кабинету?")).toBeNull());
  });

  it("участнику ключ не отправляется и из хранилища удаляется", async () => {
    sessionStorage.setItem(PENDING_KEY, KEY);
    const api = await show("/audit", member);
    expect(await screen.findByText("Привязать отчет аудита может только владелец кабинета.")).toBeTruthy();
    expect(api.checkAuditClaim).not.toHaveBeenCalled();
    expect(api.claimAuditReport).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(PENDING_KEY)).toBeNull();
  });

  it("обрыв связи оставляет ключ для следующей попытки", async () => {
    sessionStorage.setItem(PENDING_KEY, KEY);
    await show("/audit", owner, { checkAuditClaim: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    await screen.findByText(/Нет связи с сервером/);
    expect(sessionStorage.getItem(PENDING_KEY)).toBe(KEY);
  });

  it("сбой сервера (500) оставляет ключ: при проверке и при привязке", async () => {
    sessionStorage.setItem(PENDING_KEY, KEY);
    await show("/audit", owner, { checkAuditClaim: vi.fn().mockRejectedValue(new ApiRequestError("internal_error", 500)) });
    await screen.findByText(/Сервер не смог выполнить запрос/);
    expect(sessionStorage.getItem(PENDING_KEY)).toBe(KEY);
    cleanup();
    const api = await show("/audit", owner, {
      checkAuditClaim: vi.fn().mockResolvedValue({ already: false, report: { domain: "example.ru", domain_display: "example.ru", status: "done", created_at: summary.created_at, checked_at: null } }),
      claimAuditReport: vi.fn().mockRejectedValue(new ApiRequestError("internal_error", 500)),
    });
    const card = await screen.findByRole("region", { name: "Привязать отчет аудита к кабинету?" });
    const bind = within(card).getByRole("button", { name: "Привязать отчет" });
    await userEvent.click(bind);
    await waitFor(() => expect(bind).toHaveProperty("disabled", false));
    expect(api.claimAuditReport).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem(PENDING_KEY)).toBe(KEY);
  });

  it("отказ сервера (чужой или неизвестный ключ) стирает ключ", async () => {
    sessionStorage.setItem(PENDING_KEY, KEY);
    const api = await show("/audit", owner, { checkAuditClaim: vi.fn().mockRejectedValue(new ApiRequestError("not_found", 404)) });
    await screen.findByText(/Отчет не найден или ссылка устарела/);
    expect(sessionStorage.getItem(PENDING_KEY)).toBeNull();
    expect(api.claimAuditReport).not.toHaveBeenCalled();
  });

  it("отчет уже в кабинете: без карточки", async () => {
    sessionStorage.setItem(PENDING_KEY, KEY);
    const api = await show("/audit", owner, { checkAuditClaim: vi.fn().mockResolvedValue({ already: true, report: { domain: "example.ru", domain_display: "example.ru", status: "done", created_at: summary.created_at, checked_at: null } }) });
    await screen.findByText("Этот отчет уже в вашем кабинете");
    expect(api.claimAuditReport).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(PENDING_KEY)).toBeNull();
  });
});

const score = (value: number | null) => ({ value, basis: value === null ? null : "site+pages", explain: ["Проверок сайта с данными: 3 из 4"] });
const v2 = {
  summary: { scores: { seo: score(72), geo: score(null) }, counts: { errors: 3, warnings: 2, info: 0 }, top_problems: [{ id: "robots", title: "robots.txt", severity: "error" }], note: "Оценка Echo AI, не оценка Google или Яндекса", final: true },
  pages: { status: "ok", reason: null, stop: null, scope: "first_10", checked: 10, total: 30, partial: false, issues: [{ id: "no_title", title: "Нет title", severity: "error", count: 1, of: 10 }] },
  progress: null,
};

describe("Аудит сайта: контракт v2", () => {
  beforeEach(() => sessionStorage.clear());

  it("оценки: число, «нет данных» вместо нуля, примечание о природе оценки", async () => {
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue({ ...detail, ...v2 }) });
    expect(await screen.findByText("72 из 100")).toBeTruthy();
    expect(screen.getByText("нет данных")).toBeTruthy(); // GEO без данных
    expect(screen.getByText(/Найдено: ошибок 3, предупреждений 2/)).toBeTruthy();
    expect(screen.getByText("Оценка Echo AI, не оценка Google или Яндекса")).toBeTruthy();
  });

  it("закрытая часть страниц: без адресов, с объяснением", async () => {
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue({ ...detail, locked: true, full: null, preview: { checks: [], totals: { checks: 3, ok: 1, problems: 1, no_data: 1 } }, ...v2 }) });
    expect(await screen.findByText(/Проверено страниц: 30. В открытой части первые 10 из 30 проверенных/)).toBeTruthy();
    expect(screen.getByText(/первых 10 страниц без адресов/)).toBeTruthy();
    expect(screen.queryByText(/Что сделать/)).toBeNull();
  });

  it("после контакта у вида проблемы страницы и совет", async () => {
    const pages = { ...v2.pages, scope: "all", checked: 30, issues: [{ id: "no_title", title: "Нет title", severity: "error", count: 3, of: 30, pages: ["/catalog/", "/about/"], fix: "Добавьте title" }] };
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue({ ...detail, ...v2, pages }) });
    expect(await screen.findByText("/catalog/, /about/")).toBeTruthy();
    expect(screen.getByText(/Добавьте title/)).toBeTruthy();
  });

  it("обход не удался: нет данных, причина названа, нули не рисуются", async () => {
    const pages = { status: "no_data", reason: "главная ответила ошибкой, страницы не проверялись", stop: null, scope: "first_10", checked: 0, total: 0, partial: false, issues: [] };
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue({ ...detail, ...v2, pages }) });
    expect(await screen.findByText(/Нет данных: главная ответила ошибкой/)).toBeTruthy();
  });

  it("обход остановлен: сказано, что часть страниц не проверена", async () => {
    const pages = { ...v2.pages, partial: true, stop: "limited" };
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue({ ...detail, ...v2, pages }) });
    expect(await screen.findByText(/Обход остановлен: сайт ограничил запросы/)).toBeTruthy();
  });

  it("идет проверка страниц: проверки сайта уже видны, ход обхода показан, оценка предварительная", async () => {
    const running = { ...detail, status: "running", locked: true, full: null, pages: null, poll_after_ms: 1500, progress: { stage: "pages", pages_checked: 5, pages_total: 30 }, preview: { checks: [], totals: { checks: 3, ok: 1, problems: 1, no_data: 1 } }, summary: { ...v2.summary, final: false } };
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue(running) });
    expect(await screen.findByText(/проверяем страницы: 5 из 30/)).toBeTruthy();
    expect(screen.getByText(/Оценка предварительная/)).toBeTruthy();
  });

  it("кириллический домен: рядом латинская запись", async () => {
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue({ ...detail, domain: "xn--e1afmkfd.xn--p1ai", domain_display: "пример.рф" }) });
    expect(await screen.findByText(/Адрес в латинской записи: xn--e1afmkfd\.xn--p1ai/)).toBeTruthy();
  });

  it("карточка привязки: у кириллического домена из ссылки видна латинская запись", async () => {
    sessionStorage.setItem(PENDING_KEY, KEY);
    await show("/audit", owner, { checkAuditClaim: vi.fn().mockResolvedValue({ already: false, report: { domain: "xn--e1afmkfd.xn--p1ai", domain_display: "пример.рф", status: "done", created_at: summary.created_at, checked_at: null } }) });
    expect(await screen.findByText("Привязать отчет аудита к кабинету?")).toBeTruthy();
    expect(screen.getByText(/в латинской записи: xn--e1afmkfd\.xn--p1ai/)).toBeTruthy();
  });

  it("ход обхода: неизвестное число страниц не выдается нулем", async () => {
    const running = { ...detail, status: "running", locked: true, full: null, pages: null, poll_after_ms: 1500, progress: { stage: "pages", pages_checked: null, pages_total: 30 }, preview: { checks: [], totals: { checks: 3, ok: 1, problems: 1, no_data: 1 } }, summary: { ...v2.summary, final: false } };
    await show("/audit/r1", owner, { getAuditReport: vi.fn().mockResolvedValue(running) });
    expect(await screen.findByText(/проверяем страницы\. Это может занять около двух минут/)).toBeTruthy();
  });

  it("список: оценки или «нет данных»", async () => {
    await show("/audit", owner, { listAuditReports: vi.fn().mockResolvedValue([{ ...summary, scores: { seo: score(72), geo: score(null) } }]) });
    expect(await screen.findByText(/SEO: 72 из 100, GEO: нет данных/)).toBeTruthy();
  });
});
