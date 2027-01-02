import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Link, MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { demoPageEdit, demoPageLift, demoPageImprove } from "../../api/mockPageEdit";
import { demoPageWatch } from "../../api/mockPageWatch";
import type { Api, Me, PageEditItem, PageTaskDone, PageWatch } from "../../api/types";
import { SessionProvider, useSession } from "../../auth/session";
import { PAGE_EDIT_VERSION } from "../../pageEdit";
import Analytics from "../Analytics";
import { pageWorks as works3 } from "./PagesOutcome";

const SITE = "https://example.ru";
const task = (path: string, over: Partial<PageTaskDone> = {}): PageTaskDone => ({ url: SITE + path, kind: "title", status: "done", target_url: null, base_visits: 4, base_to: "2026-12-01", visits: 9, ...over });
const edit = (over: Partial<PageEditItem>): PageEditItem => ({ ...demoPageEdit().edits[0], ...over });

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
function Ready() {
  return useSession().state.status === "ready" ? <Analytics /> : null;
}
function show(watch: PageWatch, who: Partial<Me> = {}, over: Partial<Api> = {}, path = "/analytics?tab=pages") {
  const base = createMockApi(memoryStorage(), "?mock=connected&mock_login=1");
  const api: Api = {
    ...base, me: async () => ({ ...(await base.me())!, ...who }), getPageWatch: vi.fn(async () => watch),
    getPageLift: vi.fn(async () => demoPageLift({ pages: [], items: [] })), getPageEdit: vi.fn(async () => demoPageEdit({ edits: [] })), savePageWatch: vi.fn(async (i) => demoPageWatch(true, { ...i, decided: [] })), ...over,
  };
  render(<MemoryRouter initialEntries={[path]}><ApiProvider api={api}><SessionProvider><Ready /></SessionProvider><Link to="/analytics?tab=pages#team-tools">проверка якоря</Link></ApiProvider></MemoryRouter>);
  return api;
}
const on = (hold_new = false) => demoPageWatch(true, { enabled: true, hold_new, decided: [] });
const outcome = () => screen.findByRole("region", { name: "Сайт в поиске" });
const SERVICE = /Переписать заголовок|Переделать текст|Поставить ссылки|Слить с похожей|Исправить адрес|Правка страниц|Не выпускать статьи|Что делать дальше|Инструменты команды/;

describe("Страницы и статьи: клиент и команда", () => {
  it.each(["owner", "member"] as const)("клиент (%s) видит итог без служебных списков, кнопок и правки страниц", async (membership_role) => {
    const w = on();
    show({ ...w, decided: [task("/ceny/"), task("/uhod/", { status: "in_work" })] }, { membership_role });
    const box = await outcome();
    expect(within(box).getByText("45%")).toBeTruthy();
    expect(box.textContent).toContain("Улучшили страниц: 1. Визиты из поиска за 28 дней: было 4, сейчас 9.");
    expect(box.textContent).toContain("Сейчас улучшаем страниц: 1.");
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"]')).toBeTruthy());
    expect(document.body.textContent).not.toMatch(SERVICE);
    expect(document.querySelector('[data-role="search-updates"]')).toBeNull();
  });

  it("якорь на уже открытой вкладке раскрывает инструменты", async () => {
    show(on(), { platform_role: "admin" }, {}, "/analytics?tab=pages");
    await outcome();
    fireEvent.click(screen.getByText("проверка якоря"));
    expect(await screen.findByText("Переписать заголовок")).toBeTruthy();
  });

  it.each([
    { name: "проверка стоит", over: { not_ready: "not_connected" }, said: /Проверка страниц стоит/ },
    { name: "проверки еще не было", over: { indexed: null, checked: null, total: null, history: [], run: { at: null, status: null, error: null } }, said: /покажем после первой проверки/ },
  ])("сайт отключен, $name: просьб и сроков нет, сделанное и числа на месте (№1206, замечание 46)", async ({ over, said }) => {
    const watch = { ...on(true), ...over, decided: [task("/ceny/", { visits: null }), task("/uhod/", { status: "in_work" })] } as PageWatch;
    const asks = [said, /Возобновить выпуск/, /Выпускаем, когда/, /Разрешите нам улучшать/, /покажем, когда накопятся/, /Сейчас улучшаем/];
    const edits = { getPageEdit: vi.fn(async () => demoPageEdit({ available: true, enabled: false, edits: [] })) };
    show(watch, { membership_role: "owner" }, edits);
    const works = (await outcome()).textContent!;
    for (const x of asks) expect(works).toMatch(x);
    cleanup();
    const me = (await createMockApi(memoryStorage(), "?mock=connected&mock_login=1").me())!;
    show(watch, { membership_role: "owner", client: { ...me.client, site_off: { at: "2026-12-17T10:00:00Z" } } }, edits);
    const box = await outcome();
    for (const x of asks) expect(box.textContent).not.toMatch(x);
    expect(box.querySelectorAll("a[href^='/connect']")).toHaveLength(0);
    expect(box.textContent).toContain("Улучшили страниц: 1.");
  });

  it("сайт отключен, показать нечего: раздела нет, а не один заголовок", async () => {
    const me = (await createMockApi(memoryStorage(), "?mock=connected&mock_login=1").me())!;
    show({ ...on(), not_ready: "not_connected", indexed: null, checked: null, total: null, yandex_in_search: null, history: [] } as PageWatch, { membership_role: "member", client: { ...me.client, site_off: { at: "2026-12-17T10:00:00Z" } } });
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"]')).toBeTruthy());
    expect(screen.queryByRole("region", { name: "Сайт в поиске" })).toBeNull();
  });

  it("сайт отключен, показать нечего, но разрешения даны: владелец по-прежнему может их отозвать", async () => {
    const me = (await createMockApi(memoryStorage(), "?mock=connected&mock_login=1").me())!;
    show({ ...on(), not_ready: "not_connected", indexed: null, checked: null, total: null, yandex_in_search: null, history: [] } as PageWatch,
      { membership_role: "owner", client: { ...me.client, site_off: { at: "2026-12-17T10:00:00Z" } } }, { getPageEdit: vi.fn(async () => demoPageEdit({ enabled: true, edits: [] })) });
    const box = await outcome();
    expect(within(box).getByRole("button", { name: "Выключить проверку", hidden: true })).toBeTruthy();
    expect(within(box).getByRole("button", { name: "Выключить правку страниц", hidden: true })).toBeTruthy();
  });

  it("проверка не включена: клиенту не предлагаем ее включать", async () => {
    show({ ...demoPageWatch(true, undefined), problems: [] }, {}, { getPageEdit: vi.fn(async () => demoPageEdit({ available: false, reason: "no_access", enabled: false, edits: [] })) });
    await waitFor(() => expect(document.querySelector('[data-role="site-pages"]')).toBeTruthy());
    expect(screen.queryByRole("region", { name: "Сайт в поиске" })).toBeNull();
    expect(document.body.textContent).not.toMatch(/Включить проверку/);
  });

  it("клиент видит причины, по которым страниц нет в поиске; у команды они только в инструментах", async () => {
    const first = show(on());
    expect((await outcome()).textContent).toContain("Google: Google еще не прочитал страницу, страниц: 41");
    expect(first.getPageWatch).toHaveBeenCalledTimes(1);
    cleanup();
    show(on(), { platform_role: "admin" });
    expect((await outcome()).textContent).not.toContain("Что мешает страницам попасть в поиск");
  });

  it.each(["admin", "super_admin"] as const)("команда (%s): тот же итог, а списки в свернутых инструментах", async (platform_role) => {
    show(on(), { platform_role });
    await outcome();
    expect(document.querySelector("[data-kind]")).toBeNull();
    const tools = document.querySelector("#team-tools") as HTMLDetailsElement;
    expect(tools.open).toBe(false);
    expect(tools.textContent).toContain("Клиент этого не видит");
    tools.open = true;
    fireEvent(tools, new Event("toggle"));
    expect(await within(tools).findByText("Переписать заголовок")).toBeTruthy();
    expect(within(tools).getByRole("heading", { name: "Правка страниц" })).toBeTruthy();
  });

  it("ссылка с якорем открывает инструменты сразу, но не клиенту", async () => {
    show(on(), { platform_role: "admin" }, {}, "/analytics?tab=pages#team-tools");
    expect(await screen.findByText("Переписать заголовок")).toBeTruthy();
    document.body.innerHTML = "";
    show(on(), {}, {}, "/analytics?tab=pages#team-tools");
    await outcome();
    expect(document.body.textContent).not.toMatch(SERVICE);
  });

  it("запрет новых статей: клиент видит паузу словами, а владелец может ее снять", async () => {
    const api = show(on(true));
    const box = await outcome();
    expect(box.textContent).toContain("Новые статьи на паузе. Выпускаем, когда в Google есть не меньше 60% страниц сайта, по последней проверке меньше.");
    fireEvent.click(within(box).getByRole("button", { name: "Возобновить выпуск" }));
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ hold_new: false }));
    await waitFor(() => expect(screen.queryByText(/на паузе/)).toBeNull());
  });

  it("выпуск стоит по последним статьям: клиент видит эту причину, а не долю страниц", async () => {
    const w = on(true);
    show({ ...w, gate: { ...w.gate, auto: "held", by: ["recent"], stuck: 7, place: "site" } });
    const box = await outcome();
    expect(box.textContent).toContain("Google пока не берет больше половины последних статей, поэтому сначала улучшаем их. Продолжим, когда Google их возьмет.");
    expect(box.textContent).not.toContain("не меньше 60%");
    document.body.innerHTML = "";
    show({ ...w, gate: { ...w.gate, auto: "held", by: ["share", "recent"], stuck: 7 } });
    expect((await outcome()).textContent).toContain("не меньше 60% страниц сайта и последние статьи он берет.");
  });

  it.each([
    ["blog", "Google пока не берет многие из последних статей блога. Продолжим, когда Google их возьмет.", false],
    ["both", "Google пока не берет больше половины последних статей сайта и блога. Те, что на самом сайте, сначала улучшаем. Продолжим", true],
    [null, "Google пока не берет больше половины последних статей. Продолжим, когда Google их возьмет.", false],
  ] as const)("улучшать обещаем только статьи самого сайта: %s", async (place, said, improves) => {
    const w = on(true);
    show({ ...w, gate: { ...w.gate, auto: "held", by: ["recent"], stuck: 7, place } });
    const paused = (await outcome()).querySelector('[data-role="paused"]')!;
    expect(paused.textContent).toContain(said);
    expect(/улучш/.test(paused.textContent!)).toBe(improves);
  });

  it("карту сайта не прочитали: говорим это, а не «после первой проверки»", async () => {
    const w = { ...on(), total: null, checked: null, indexed: null, history: [] };
    show({ ...w, run: { at: "2026-12-31T00:40:00Z", status: "error", error: "sitemap_not_found" } });
    const box = await outcome();
    expect(box.textContent).toContain("карту сайта прочитать не удалось");
    expect(box.textContent).not.toContain("после первой проверки");
    document.body.innerHTML = "";
    show({ ...w, run: { at: null, status: null, error: null } });
    expect((await outcome()).textContent).toContain("покажем после первой проверки");
  });

  it("запрет при выключенной проверке тоже снимается; участнику кнопки нет", async () => {
    const w = demoPageWatch(true, { enabled: false, hold_new: true, decided: [] });
    show(w, { membership_role: "member" });
    expect(within(await outcome()).queryByRole("button", { name: "Возобновить выпуск" })).toBeNull();
    document.body.innerHTML = "";
    const api = show(w);
    fireEvent.click(await screen.findByRole("button", { name: "Возобновить выпуск" }));
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ hold_new: false }));
  });

  it("причина паузы словами: проверка выключена или еще не закончена", async () => {
    show(demoPageWatch(true, { enabled: false, hold_new: true, decided: [] }));
    expect((await outcome()).textContent).toContain("проверка страниц выключена, поэтому сама пауза не снимется");
    document.body.innerHTML = "";
    show({ ...demoPageWatch(true, { enabled: false, hold_new: true, decided: [] }), starts_itself: true, not_ready: null });
    expect((await outcome()).textContent).toMatch(/включится сама в ближайшие сутки/);
    document.body.innerHTML = "";
    show({ ...demoPageWatch(true, { enabled: false, hold_new: true, decided: [] }), starts_itself: true, not_ready: "not_connected" });
    expect((await outcome()).textContent).toMatch(/сама пауза не снимется/);
    document.body.innerHTML = "";
    const w = on(true);
    show({ ...w, indexed: 110, gate: { ...w.gate, reason: "unchecked" } });
    expect((await outcome()).textContent).toMatch(/91%.*свежей проверки по всем страницам пока нет/);
    document.body.innerHTML = "";
    show({ ...w, indexed: 110, not_ready: "action_required", gate: { ...w.gate, reason: null } });
    expect((await outcome()).textContent).toMatch(/91%.*а свежей проверки нет\./);
    expect((await outcome()).textContent).not.toContain("проверки еще не было");
    document.body.innerHTML = "";
    show({ ...w, indexed: null, checked: 0, gate: { ...w.gate, reason: "no_data" } });
    expect((await outcome()).textContent).toContain("а проверки еще не было.");
  });

  it("проверка стоит из-за Google: причина и ссылка, первую проверку не обещаем", async () => {
    const w = on(true);
    show({ ...w, not_ready: "no_site", total: null, checked: null, indexed: null, yandex_in_search: null, history: [], gate: { ...w.gate, reason: "no_data" } });
    let box = await outcome();
    expect(box.textContent).toContain("Проверка страниц стоит. Сайт Search Console не выбран.");
    expect(within(box).getByRole("link", { name: "Открыть «Подключения»" }).getAttribute("href")).toBe("/connect");
    expect(box.textContent).not.toContain("после первой проверки");
    expect(box.textContent).toContain("Новые статьи на паузе");
    document.body.innerHTML = "";
    show({ ...w, not_ready: "action_required" });
    box = await outcome();
    expect(box.textContent).toContain("Проверка страниц стоит, числа прежние. Google просит подключить доступ заново.");
  });

  it("правки не загрузились при выключенной проверке: владелец видит сбой, а не пустоту", async () => {
    show(demoPageWatch(true, undefined), {}, { getPageEdit: vi.fn(async () => { throw new Error("x"); }) });
    expect((await outcome()).textContent).toContain("разрешении на них не загрузились");
  });

  it("страница без «было» в сумму визитов нулем не входит; выключение проверки запрет выпуска не снимает", async () => {
    const w = on(true);
    const api = show({ ...w, decided: [task("/a/"), task("/b/", { base_visits: null, visits: 50 })] });
    expect((await outcome()).textContent).toContain("(по 1 из них есть данные): было 4, сейчас 9.");
    fireEvent.click(screen.getByRole("button", { name: "Выключить проверку" }));
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ enabled: false, hold_new: true }));
  });

  it("проверены не все страницы: сказано сколько, рост с неполной проверки не показываем", async () => {
    const w = on();
    show({ ...w, checked: 60 });
    expect((await outcome()).textContent).toContain("54 из 120, проверено пока 60");
    expect((await outcome()).textContent).not.toContain("было 49");
    document.body.innerHTML = "";
    show({ ...w, history: [{ ...w.history[0], checked: 10 }, w.history[1]] });
    expect((await outcome()).textContent).not.toMatch(/было 49|проверено пока/);
    document.body.innerHTML = "";
    show(w);
    expect((await outcome()).textContent).toContain("было 49 из 120");
  });

  it("владелец-клиент отзывает разрешения сам; участник и команда этих кнопок здесь не видят", async () => {
    const api = show(on(), {}, { setPageEditPermission: vi.fn(async () => demoPageEdit({ enabled: false, edits: [] })) });
    fireEvent.click(within(await outcome()).getByRole("button", { name: "Выключить правку страниц" }));
    await waitFor(() => expect(api.setPageEditPermission).toHaveBeenCalledWith(false));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Выключить правку страниц" })).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Выключить проверку" }));
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ enabled: false, hold_new: false }));
    for (const who of [{ membership_role: "member" }, { platform_role: "admin" }] as Partial<Me>[]) {
      document.body.innerHTML = "";
      show(on(), who);
      await outcome();
      expect(screen.queryByText("Ваши разрешения")).toBeNull();
    }
  });

  it("проверка выключена, а правка страниц разрешена: блок остается ради отзыва", async () => {
    show(demoPageWatch(true, undefined));
    const box = await outcome();
    expect(within(box).getByRole("button", { name: "Выключить правку страниц" })).toBeTruthy();
    expect(within(box).queryByRole("button", { name: "Выключить проверку" })).toBeNull();
  });

  it.each([
    [{ staff: true, auto: false }, "Сейчас каждую правку согласует сотрудник Echo AI."],
    [{ staff: false, auto: false }, "Сейчас без согласия владельца на каждую правку мы ничего не меняем."],
  ])("прежнее разрешение действует, но улучшать сами просим разрешить: %j", async (over, said) => {
    show(on(), {}, { getPageEdit: vi.fn(async () => demoPageEdit({ edits: [], ...over })) });
    const offer = await waitFor(() => { const el = document.querySelector('[data-role="page-edit-offer"]'); if (!el) throw new Error("нет"); return el; });
    expect(offer.textContent).toContain(said);
    expect(offer.textContent).toContain("заголовки слабых страниц мы будем улучшать сами");
  });

  it("клиент видит, что мы улучшили сами и что это дало; поддержка этого не запрашивает", async () => {
    const api = show(on(), {}, { getPageImprove: vi.fn(async () => demoPageImprove()) });
    await waitFor(() => expect(document.querySelector('[data-role="improved"]')?.textContent).toContain("Заголовки улучшили сами: 3 страницы"));
    expect(api.getPageImprove).toHaveBeenCalledTimes(1);
    expect(document.querySelector('[data-role="permissions"]')?.textContent).toContain("заголовки слабых страниц меняем сами");
  });

  it("клиента один раз просим разрешить правку страниц; участника и команду не просим", async () => {
    const off = () => ({ getPageEdit: vi.fn(async () => demoPageEdit({ enabled: false, edits: [] })), setPageEditPermission: vi.fn(async () => demoPageEdit({ edits: [] })) });
    const api = show(demoPageWatch(true, undefined), {}, off());
    const box = await outcome();
    expect(box.textContent).toContain("Разрешите нам улучшать страницы сайта.");
    const allow = within(box).getByRole("button", { name: "Разрешить правку страниц", hidden: true }) as HTMLButtonElement;
    expect(allow.disabled).toBe(true);
    fireEvent.click(within(box).getByRole("checkbox", { hidden: true }));
    fireEvent.click(allow);
    await waitFor(() => expect(api.setPageEditPermission).toHaveBeenCalledWith(true, { version: PAGE_EDIT_VERSION, repo: "example/site", site_url: "https://example.ru" }));
    await waitFor(() => expect(document.querySelector('[data-role="page-edit-offer"]')).toBeNull());
    expect(screen.getByRole("button", { name: "Выключить правку страниц" })).toBeTruthy();
    for (const who of [{ membership_role: "member" }, { platform_role: "admin" }] as Partial<Me>[]) {
      document.body.innerHTML = "";
      show(on(), who, off());
      await outcome();
      expect(document.querySelector('[data-role="page-edit-offer"]')).toBeNull();
    }
  });

  it("сайт не в репозитории: разрешить правку страниц не просим", async () => {
    show(on(), {}, { getPageEdit: vi.fn(async () => demoPageEdit({ available: false, reason: "no_access", enabled: false, edits: [] })) });
    await outcome();
    expect(document.querySelector('[data-role="page-edit-offer"]')).toBeNull();
  });

  it("прежнее разрешение: просим новое, но и прежнее можно выключить", async () => {
    show(on(), {}, { getPageEdit: vi.fn(async () => demoPageEdit({ staff: false, edits: [] })) });
    const box = await outcome();
    expect(box.textContent).toContain("Сейчас без согласия владельца на каждую правку мы ничего не меняем.");
    expect(within(box).getByRole("button", { name: "Выключить правку страниц" })).toBeTruthy();
  });

  it("«Что изменилось» в «Обзоре»: клиенту наших проверок и «Что делать» не показываем", async () => {
    const insights = { getInsights: vi.fn(async () => ({
      period: "28" as const, caption: "", status: "ok" as const, changes: [], not_compared: [], context: null, google_hidden: false, nothing_to_do: false,
      actions: [{ code: "drop_check", kind: "check" as const, system: "yandex" as const, text: "Проверьте страницы.", link: null, link_text: null }],
    })) } as unknown as Partial<Api>;
    show(on(), {}, insights, "/analytics");
    expect(await screen.findByRole("heading", { name: "Что изменилось", level: 3 })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /Нужно от вас|Что делать/ })).toBeNull();
    expect(screen.queryByText("Проверьте страницы.")).toBeNull();
    document.body.innerHTML = "";
    show(on(), { platform_role: "admin" }, insights, "/analytics");
    expect(await screen.findByRole("heading", { name: "Что делать" })).toBeTruthy();
    expect(screen.getByText("Проверьте страницы.")).toBeTruthy();
  });

  it("список правок полон (30): число улучшенных страниц «не меньше»", async () => {
    const many = (n: number) => ({ getPageEdit: vi.fn(async () => demoPageEdit({ edits: Array.from({ length: n }, (_, i) => edit({ id: `e${i}`, url: `${SITE}/p${i}/`, status: "verified", link: null, kind: "edit" })) })) });
    show(on(), {}, many(30));
    expect((await outcome()).textContent).toContain("Улучшили страниц: не меньше 30.");
    document.body.innerHTML = "";
    show(on(), {}, many(29));
    expect((await outcome()).textContent).toContain("Улучшили страниц: 29.");
  });

  it("вкладка «Индексация» только у команды, прямой адрес клиенту открывает «Обзор»", async () => {
    show(on(), {}, {}, "/analytics?tab=indexing");
    expect(await screen.findByRole("tab", { name: "Обзор", selected: true })).toBeTruthy();
    expect(screen.queryByRole("tab", { name: "Индексация" })).toBeNull();
    document.body.innerHTML = "";
    show(on(), { platform_role: "admin" }, {}, "/analytics?tab=indexing");
    expect(await screen.findByRole("tab", { name: "Индексация", selected: true })).toBeTruthy();
  });

  it("режим поддержки: числа Google не запрашиваем, правка страниц стоит без пустых инструментов", async () => {
    const api = show(on(), { platform_role: "admin", support: { expires_at: "2027-01-01T00:00:00Z" } });
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Правка страниц" })).toBeTruthy());
    expect(document.querySelector("#team-tools")).toBeNull();
    expect(api.getPageWatch).not.toHaveBeenCalled();
  });
});

describe("Что сделано со страницами", () => {
  const pageWorks = (d: PageTaskDone[], e: PageEditItem[], to: string | null = "2026-12-20") => works3(d, e, to);

  it("одна страница с двумя работами считается один раз, «было» до первой из них", () => {
    const works = pageWorks([task("/a/", { kind: "links", base_visits: 7, base_to: "2026-12-10" }), task("/a", { base_visits: 2, base_to: "2026-12-01" })], []);
    expect(works).toEqual([{ url: `${SITE}/a/`, done: ["поставили ссылки с других страниц сайта", "обновили заголовок и описание"], before: 2, now: 9 }]);
  });

  it("правка вне очереди засчитана, только если проверена на сайте; ссылка относится к странице, куда ведет", () => {
    const link = { mode: "wrap" as const, text: "", before: "", after: "", url: `${SITE}/uslugi/`, title: "Услуги" };
    const works = pageWorks([], [
      edit({ url: `${SITE}/a/`, status: "verified", link: null }), edit({ url: `${SITE}/b/`, status: "merged", link: null }),
      edit({ url: `${SITE}/c/`, status: "verified", link }), edit({ url: `${SITE}/d/`, status: "verified", kind: "rollback", link: null }),
    ]);
    expect(works.map((x) => [x.url, x.before])).toEqual([[`${SITE}/a/`, null], [`${SITE}/uslugi/`, null]]);
  });

  it("возвращенную правку не засчитываем, а сделанную заново засчитываем", () => {
    const back = edit({ url: `${SITE}/a/`, status: "rolled_back", link: null });
    expect(pageWorks([task("/a/")], [back])).toEqual([]);
    expect(pageWorks([task("/a/")], [back, edit({ url: `${SITE}/a/`, status: "verified", link: null })])).toMatchObject([{ before: 4, now: 9 }]);
  });

  it("слияние показывает страницу, с которой слили; ненужное и незаконченное не считается, нет данных не ноль", () => {
    const works = pageWorks([
      task("/old/", { kind: "merge", target_url: `${SITE}/main/` }), task("/x/", { status: "dismissed" }), task("/y/", { status: "in_work" }), task("/z/", { base_visits: null }),
    ], []);
    expect(works.map((x) => [x.url, x.before, x.now])).toEqual([[`${SITE}/main/`, 4, 9], [`${SITE}/z/`, null, null]]);
  });

  it("после решения новых дней в числах нет: «было» и «сейчас» не сравниваем", () => {
    const t = task("/a/", { base_visits: 120, base_to: "2026-12-20", visits: 120 });
    expect(pageWorks([t], [], "2026-12-20")).toMatchObject([{ before: null, now: null }]);
    expect(pageWorks([t], [], null)).toMatchObject([{ before: null, now: null }]);
    expect(pageWorks([t], [], "2026-12-21")).toMatchObject([{ before: 120, now: 120 }]);
  });
});
