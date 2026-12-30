import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizePageEdit, normalizePageLinks } from "../api/client";
import { ApiProvider } from "../api/context";
import { demoEdit, demoLinks, demoPageEdit, demoPageImprove, demoPageLift, demoReadPage } from "../api/mockPageEdit";
import { demoPageMerge } from "../api/mockPageMerge";
import { demoPageWatch } from "../api/mockPageWatch";
import { ApiRequestError, type Api, type Me, type PageEditState, type SiteReach } from "../api/types";
import { SessionProvider } from "../auth/session";
import { PAGE_EDIT_LABEL, PAGE_EDIT_VERSION, pageEditReason } from "../pageEdit";
import { reachNotes } from "../siteReach";
import { Pages } from "./analytics/Pages";
import { PageEditPanel } from "./PageEdit";

const proposed = demoEdit({ id: "p1", status: "proposed", pr_url: null, can_approve: true, can_reject: true, can_rollback: false });
const URL = "https://example.ru/blog/fasady/";
const URL_SOURCE = "https://example.ru/blog/kak-vybrat-kuhnyu/";

function makeApi(first: PageEditState, role: string, over: Record<string, unknown>, platform = "client") {
  return {
    me: vi.fn(async () => ({ user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true }, client: { id: "p", name: "Сайт", slug: "site" }, membership_role: role, platform_role: platform, admin_sections: [], connections: [], site: null }) as unknown as Me),
    getPageEdit: vi.fn(async () => first),
    getPageMerge: vi.fn(async () => demoPageMerge({ available: false, items: [] })),
    getPageImprove: vi.fn(async () => demoPageImprove()),
    getPageLift: vi.fn(async () => demoPageLift({ total: 0, pages: [], items: [] })),
    setPageEditPermission: vi.fn(async (enabled: boolean) => demoPageEdit({ enabled })),
    readPageForEdit: vi.fn(async (url: string) => demoReadPage(url)),
    proposePageEdit: vi.fn(async () => demoPageEdit({ edits: [proposed] })),
    approvePageEdit: vi.fn(async () => demoPageEdit({ edits: [demoEdit({ id: "p1", status: "opening", can_rollback: false })] })),
    actPageEdit: vi.fn(async () => demoPageEdit()),
    ...over,
  };
}
function show(first: PageEditState, role = "owner", over: Record<string, unknown> = {}) {
  const api = makeApi(first, role, over);
  render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><PageEditPanel /></SessionProvider></ApiProvider></MemoryRouter>);
  return api;
}
afterEach(() => vi.useRealTimers());

const reach = (over: Partial<SiteReach> = {}): SiteReach => ({ edits: "ok", merges: "ok", match: "yes", pages: 10, missing: 0, checked_at: "2026-12-24T06:00:00+00:00", ...over });

describe("Правка страниц", () => {
  it("сайт не меняет страницы (Issue #1584): предложить и согласовать нельзя, причина названа, вернуть и отклонить можно", async () => {
    show(normalizePageEdit(demoPageEdit({ reach: reach({ edits: "stopped", match: "no", pages: 12, missing: 9 }), edits: [proposed, demoEdit()] })));
    const note = (await screen.findByText(/Правки остановлены/)).textContent;
    expect(note).toContain("9 из 12 страниц");
    expect(note).toContain("клиента ни о чем не просим");
    expect(note).toContain("Проверено 24");
    expect(screen.queryByRole("form", { name: "Новая правка" })).toBeNull();
    expect(screen.queryByText("Согласовать и внести на сайт")).toBeNull();
    expect(screen.getByText("Отклонить")).toBeTruthy();
    expect(screen.getByText("Вернуть прежний текст")).toBeTruthy();
  });

  it("страницам почти на первой странице ссылки подбирает одна кнопка (Issue #2054)", async () => {
    const base = demoPageLift().pages[0];
    const near = demoPageLift({ total: 11, pages: Array.from({ length: 11 }, (_, i) => ({ ...base, url: `${base.url}${i}/` })) }), autoPageLink = vi.fn(async () => demoPageEdit({ edits: [proposed] }));
    show(demoPageEdit({ edits: [] }), "owner", { getPageLift: vi.fn(async () => near), autoPageLink });
    const box = await waitFor(() => { const el = document.querySelector('[data-role="near-pages"]'); if (!el) throw new Error("нет"); return el as HTMLElement; });
    expect(box.textContent).toContain("До первой страницы поиска не хватает немного: 11 страниц.");
    fireEvent.click(within(box).getByRole("button", { name: "Подобрать ссылки (10)" }));
    await waitFor(() => expect(autoPageLink).toHaveBeenCalledWith(near.pages[0].url));
    expect((within(box).getByRole("button", { name: "Подбираем, список ниже" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("сотруднику не говорим, почему страница в списке; без правки страниц списка нет", async () => {
    const api = makeApi(demoPageEdit({ edits: [] }), "owner", { getPageLift: vi.fn(async () => demoPageLift({ total: 12 })) });
    const { unmount } = render(<MemoryRouter><ApiProvider api={api as unknown as Api}><PageEditPanel staff /></ApiProvider></MemoryRouter>);
    const box = await waitFor(() => { const el = document.querySelector('[data-role="near-pages"]'); if (!el) throw new Error("нет"); return el; });
    expect(box.textContent).toContain("Поможет ссылка: 12 страниц.");
    expect(box.textContent).toContain("Первые 2");
    expect(box.textContent).not.toContain("До первой страницы");
    unmount();
    const off = show(demoPageEdit({ enabled: false, staff: false, edits: [] }), "owner", { getPageLift: vi.fn(async () => demoPageLift()) });
    await screen.findByText("Правка страниц");
    await waitFor(() => expect(off.getPageEdit).toHaveBeenCalled());
    expect(document.querySelector('[data-role="near-pages"]')).toBeNull();
  });

  it("правка выключена: про очередь по одной не говорим", async () => {
    show(normalizePageEdit(demoPageEdit({ enabled: false, reach: reach({ edits: "one", pages: 4, missing: 1 }) })));
    const note = (await screen.findByText(/1 из 4 страниц/)).textContent;
    expect(note).not.toContain("Пока не доказано");
  });

  it("ответа проверки нет или все хорошо: лишнего не показываем; неизвестно: очередь по одной", () => {
    expect(reachNotes(null, "edits")).toEqual([]);
    expect(reachNotes(reach(), "edits")).toEqual([]);
    expect(reachNotes(reach({ edits: "one", checked_at: null, pages: null, missing: null, match: "unknown" }), "edits")).toHaveLength(1);
    expect(reachNotes(reach({ edits: "stopped" }), "merges")).toEqual([]);
    expect(normalizePageEdit({ ...demoPageEdit(), reach: { edits: "?", merges: "ok" } }).reach).toBeNull();
    expect(normalizePageEdit({ ...demoPageEdit(), reach: reach({ missing: 3 }) }).reach).toEqual(reach({ missing: 3 }));
  });

  it("выключено: включается только после галочки, с версией прочитанного текста", async () => {
    const api = show(demoPageEdit({ enabled: false, edits: [] }));
    const button = (await screen.findByRole("button", { name: "Разрешить правку страниц" })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.getByText(/сам сольет его в основную ветку, если в нем только эта правка/)).toBeTruthy();
    expect(screen.queryByRole("form", { name: "Новая правка" })).toBeNull();
    fireEvent.click(screen.getByLabelText(PAGE_EDIT_LABEL));
    fireEvent.click(button);
    await waitFor(() => expect(api.setPageEditPermission).toHaveBeenCalledWith(true, { version: PAGE_EDIT_VERSION, repo: "example/site", site_url: "https://example.ru" }));
    expect(await screen.findByRole("form", { name: "Новая правка" })).toBeTruthy();
  });

  it("согласие показывает сайт и репозиторий; сменились в другом окне: отказ виден, разрешения нет (Issue #1563)", async () => {
    show(demoPageEdit({ enabled: false, edits: [] }), "owner", { setPageEditPermission: vi.fn(async () => { throw new ApiRequestError("place_changed", 409); }) });
    fireEvent.click(await screen.findByLabelText(PAGE_EDIT_LABEL));
    expect(document.querySelector("[data-role=permission-place]")?.textContent).toBe("Разрешение для сайта example.ru и репозитория example/site.");
    fireEvent.click(screen.getByText("Разрешить правку страниц", { selector: "button" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Сайт или репозиторий с тех пор сменился");
  });

  it("репозиторий и сайт не теряются при разборе ответа", () => {
    expect(normalizePageEdit({ ...demoPageEdit(), repo: "a/b", site_url: "https://a.ru" })).toMatchObject({ repo: "a/b", site_url: "https://a.ru" });
  });

  it("страница, предпросмотр, согласие с меткой того, что видел владелец", async () => {
    const api = show(demoPageEdit({ edits: [] }));
    fireEvent.change(await screen.findByLabelText("Адрес страницы"), { target: { value: ` ${URL}` } });
    fireEvent.click(screen.getByRole("button", { name: "Открыть страницу" }));
    const title = (await screen.findByLabelText(/^Заголовок/)) as HTMLTextAreaElement;
    expect(title.value).toBe("Фасады");
    const send = screen.getByRole("button", { name: "Показать предпросмотр" }) as HTMLButtonElement;
    expect(send.disabled).toBe(true); // ничего не изменено
    fireEvent.change(title, { target: { value: "Фасады для кухни: 7 видов" } });
    fireEvent.click(send);
    await waitFor(() => expect(api.proposePageEdit).toHaveBeenCalledWith({ url: URL, title: "Фасады для кухни: 7 видов", description: null, file_sha: "b".repeat(40) }));
    fireEvent.click(await screen.findByRole("button", { name: "Согласовать и внести на сайт" }));
    await waitFor(() => expect(api.approvePageEdit).toHaveBeenCalledWith("p1", proposed.preview_sha));
    expect(await screen.findByText("Открываем запрос на слияние")).toBeTruthy();
  });

  it("описание не из файла: меняем только заголовок", async () => {
    const api = show(demoPageEdit({ edits: [] }), "owner", { readPageForEdit: vi.fn(async (u: string) => ({ ...demoReadPage(u), description_editable: false })) });
    fireEvent.change(await screen.findByLabelText("Адрес страницы"), { target: { value: URL } });
    fireEvent.click(screen.getByRole("button", { name: "Открыть страницу" }));
    fireEvent.change(await screen.findByLabelText(/^Заголовок/), { target: { value: "Новый" } });
    expect(screen.getByText(/Описание на странице берется не из файла/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Показать предпросмотр" }));
    await waitFor(() => expect(api.proposePageEdit).toHaveBeenCalledWith(expect.objectContaining({ description: null })));
  });

  it("заголовок для поиска задан отдельно: говорим, что заголовок статьи не изменится", async () => {
    show(demoPageEdit({ edits: [] }), "owner", { readPageForEdit: vi.fn(async (u: string) => ({ ...demoReadPage(u), search_title: true })) });
    fireEvent.change(await screen.findByLabelText("Адрес страницы"), { target: { value: URL } });
    expect(screen.queryByText(/Это заголовок для поиска/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Открыть страницу" }));
    expect(await screen.findByText(/Это заголовок для поиска/)).toBeTruthy();
  });

  it("карточка говорит, что меняется только заголовок для поиска", async () => {
    show(demoPageEdit({ edits: [{ ...proposed, search_title: true }] }), "owner");
    expect(await screen.findByText(/^Заголовок для поиска \(на самой странице прежний\)/)).toBeTruthy();
  });

  it("меняются оба заголовка с разным текстом: форма и карточка показывают и второй", async () => {
    show(demoPageEdit({ edits: [{ ...proposed, other_titles: [{ before: "Кухни: цены", after: "Новый" }] }] }), "owner", { readPageForEdit: vi.fn(async (u: string) => ({ ...demoReadPage(u), other_titles: ["Фасады: цены"] })) });
    expect((await screen.findByText("Заголовок для поиска, было")).parentElement?.textContent).toContain("Кухни: цены");
    fireEvent.change(screen.getByLabelText("Адрес страницы"), { target: { value: URL } });
    fireEvent.click(screen.getByRole("button", { name: "Открыть страницу" }));
    expect(await screen.findByText(/заменит и заголовок для поиска, сейчас он такой: Фасады: цены/)).toBeTruthy();
  });

  it("отказы сервера словами", async () => {
    show(demoPageEdit({ edits: [proposed] }), "owner", {
      readPageForEdit: vi.fn(async () => { throw new ApiRequestError("title_not_used", 409); }), approvePageEdit: vi.fn(async () => { throw new ApiRequestError("daily_limit", 429); }),
    });
    fireEvent.change(await screen.findByLabelText("Адрес страницы"), { target: { value: URL } });
    fireEvent.click(screen.getByRole("button", { name: "Открыть страницу" }));
    expect((await screen.findByRole("alert")).textContent).toContain("задает не этот файл");
    fireEvent.click(screen.getByRole("button", { name: "Согласовать и внести на сайт" }));
    expect(await screen.findByText(/больше правок за сутки мы не вносим/)).toBeTruthy();
  });

  it("причина зависит от состояния: слить нечего, если запроса нет; выключенное разрешение прежний запрос не возвращает", () => {
    expect(pageEditReason(demoEdit({ status: "failed", error: "forbidden" }))).toContain("нет права писать");
    expect(pageEditReason(demoEdit({ status: "open", error: "forbidden" }))).toContain("Слить запрос или закрыть");
    expect(pageEditReason(demoEdit({ status: "open", error: "permission_off" }))).toContain("сами мы этот запрос не сольем");
    expect(pageEditReason(demoEdit({ status: "failed", error: "token_invalid" }))).toContain("«Подключениях»");
    expect(pageEditReason(demoEdit({ status: "failed", error: "disconnected", pr_url: "https://github.com/a/b/pull/1" }))).toContain("Проверьте запрос на GitHub");
    expect(pageEditReason(demoEdit({ status: "failed", error: "disconnected", pr_url: null }))).not.toContain("GitHub");
    expect(pageEditReason(demoEdit({ status: "open", error: "pr_old" }))).toContain("нажмите «Проверить»");
  });

  it("запрос сливает владелец: причина и ссылка видны", async () => {
    show(demoPageEdit({ edits: [demoEdit({ status: "open", error: "protected", can_check: true, can_rollback: false })] }));
    expect(await screen.findByText(/Основная ветка защищена.*Слить запрос или закрыть/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Запрос на GitHub" }).getAttribute("href")).toBe("https://github.com/example/site/pull/12");
    expect(screen.getByRole("button", { name: "Проверить" })).toBeTruthy();
  });

  it("возврат прежнего текста доступен и после выключения", async () => {
    const api = show(demoPageEdit({ enabled: false }));
    fireEvent.click(await screen.findByRole("button", { name: "Вернуть прежний текст" }));
    await waitFor(() => expect(api.actPageEdit).toHaveBeenCalledWith("e1", "rollback"));
  });

  it("прежнее разрешение: владелец согласует сам и может передать это сотруднику", async () => {
    const api = show(demoPageEdit({ staff: false, edits: [proposed] }), "owner", { setPageEditPermission: vi.fn(async () => demoPageEdit({ edits: [proposed] })) });
    expect(await screen.findByRole("button", { name: "Согласовать и внести на сайт" })).toBeTruthy();
    fireEvent.click(screen.getByLabelText(PAGE_EDIT_LABEL));
    fireEvent.click(screen.getByRole("button", { name: "Разрешить правку страниц", hidden: true }));
    await waitFor(() => expect(api.setPageEditPermission).toHaveBeenCalledWith(true, { version: PAGE_EDIT_VERSION, repo: "example/site", site_url: "https://example.ru" }));
    await waitFor(() => expect(document.querySelector('[data-role="page-edit-offer"]')).toBeNull());
  });

  it("доступ сломан: причина есть, а разрешать пока нечего", async () => {
    show(demoPageEdit({ available: false, reason: "needs_action", staff: false }));
    expect(await screen.findByText(/Доступ к репозиторию перестал работать/)).toBeTruthy();
    expect(document.querySelector('[data-role="page-edit-offer"]')).toBeNull();
  });

  it("участник видит правки, но не меняет", async () => {
    show(demoPageEdit({ edits: [proposed] }), "member");
    const card = (await screen.findByText("Ждет согласия")).closest("li") as HTMLElement;
    expect(within(card).queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryByRole("form", { name: "Новая правка" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Выключить правку страниц" })).toBeNull();
  });

  it("сайт не в репозитории: раздела нет, а сломанный доступ объяснен", async () => {
    const none = show(demoPageEdit({ available: false, reason: "no_access", enabled: false, edits: [] }));
    await waitFor(() => expect(none.getPageEdit).toHaveBeenCalled());
    await waitFor(() => expect(document.querySelector('[data-role="page-edit"]')).toBeNull());
    show(demoPageEdit({ available: false, reason: "needs_action", enabled: false, edits: [] }));
    expect(await screen.findByText(/Доступ к репозиторию перестал работать/)).toBeTruthy();
  });

  it("пока идет работа, экран сам спрашивает сервер и останавливается", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getPageEdit = vi.fn(async () => demoPageEdit()).mockResolvedValueOnce(demoPageEdit({ edits: [demoEdit({ status: "opening", can_rollback: false })] }));
    show(demoPageEdit(), "owner", { getPageEdit });
    expect(await screen.findByText("Открываем запрос на слияние")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
    expect(await screen.findByText("На сайте, проверено")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(getPageEdit).toHaveBeenCalledTimes(2);
  });

  it("кнопка в очереди «Переписать заголовок» открывает страницу в форме", async () => {
    const watch = demoPageWatch(true, { enabled: true, hold_new: false, decided: [] });
    const read = vi.fn(async (url: string) => ({ ...demoReadPage(URL), url }));
    const api = makeApi(demoPageEdit({ edits: [] }), "owner", { getPageWatch: vi.fn(async () => watch), readPageForEdit: read, getSitePages: vi.fn(() => new Promise(() => {})), listPublishedResults: vi.fn(() => new Promise(() => {})), getPostResults: vi.fn(() => new Promise(() => {})), listPublished: vi.fn(() => new Promise(() => {})) }, "admin");
    render(<MemoryRouter initialEntries={["/analytics?tab=pages#team-tools"]}><ApiProvider api={api as unknown as Api}><SessionProvider><Pages period="28" support={false} /></SessionProvider></ApiProvider></MemoryRouter>);
    const button = await screen.findByRole("button", { name: "Предложить текст", hidden: true });
    fireEvent.click(button);
    await waitFor(() => expect(read).toHaveBeenCalledWith(watch.groups.find((g) => g.kind === "title")?.rows[0].url));
    expect(await screen.findByDisplayValue("Фасады")).toBeTruthy();
  });

  it("кнопка в очереди «Поставить ссылки» сразу подбирает место и не трогает форму заголовка", async () => {
    const row = { ...demoPageWatch(true, { enabled: true, hold_new: false, decided: [] }).groups.flatMap((g) => g.rows)[0], url: URL };
    const watch = { ...demoPageWatch(true, { enabled: true, hold_new: false, decided: [] }), groups: [{ kind: "links" as const, count: 1, rows: [row] }] };
    const find = vi.fn(async (u: string, s: string | null) => demoLinks(u, s));
    const api = makeApi(demoPageEdit({ edits: [] }), "owner", { getPageWatch: vi.fn(async () => watch), findPageLinks: find, getSitePages: vi.fn(() => new Promise(() => {})), listPublishedResults: vi.fn(() => new Promise(() => {})), getPostResults: vi.fn(() => new Promise(() => {})), listPublished: vi.fn(() => new Promise(() => {})) }, "admin");
    render(<MemoryRouter initialEntries={["/analytics?tab=pages#team-tools"]}><ApiProvider api={api as unknown as Api}><SessionProvider><Pages period="28" support={false} /></SessionProvider></ApiProvider></MemoryRouter>);
    await screen.findByRole("form", { name: "Новая ссылка" });
    // кнопка в очереди появляется на шаг позже формы: когда панель правки сообщит, что правка включена
    fireEvent.click(await within(document.querySelector("[data-kind=links]") as HTMLElement).findByRole("button", { name: "Подобрать место", hidden: true }));
    await waitFor(() => expect(find).toHaveBeenCalledWith(URL, null));
    expect(await screen.findByRole("button", { name: "Поставить здесь" })).toBeTruthy();
    expect(api.readPageForEdit).not.toHaveBeenCalled();
  });

  it("«Подобрать ссылки на все страницы» в проверке ссылок запускает подбор в форме", async () => {
    const watch = demoPageWatch(true, { enabled: true, hold_new: false, decided: [], trial: true });
    const auto = vi.fn(async () => demoPageEdit({ edits: [] }));
    const api = makeApi(demoPageEdit({ edits: [] }), "owner", { getPageWatch: vi.fn(async () => watch), autoPageLink: auto, getSitePages: vi.fn(() => new Promise(() => {})), listPublishedResults: vi.fn(() => new Promise(() => {})), getPostResults: vi.fn(() => new Promise(() => {})), listPublished: vi.fn(() => new Promise(() => {})) }, "admin");
    render(<MemoryRouter initialEntries={["/analytics?tab=pages#team-tools"]}><ApiProvider api={api as unknown as Api}><SessionProvider><Pages period="28" support={false} /></SessionProvider></ApiProvider></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: /Подобрать ссылки на все страницы/, hidden: true }));
    await waitFor(() => expect(auto).toHaveBeenCalledWith(watch.trial?.running?.todo[0]));
  });

  it("битый ответ: чужая ссылка и неизвестное состояние не показываются", () => {
    const e = { ...proposed, pr_url: "https://evil.example/pull/1", can_approve: "yes" };
    const s = normalizePageEdit({ enabled: true, edits: [e, { ...e, status: "?" }, { ...e, url: "javascript:1" }] });
    expect(s.edits).toHaveLength(1);
    expect(s.edits[0]).toMatchObject({ pr_url: null, can_approve: false });
    expect(s.available).toBe(false);
    expect(() => normalizePageEdit({ edits: [] })).toThrow();
  });
});

describe("Внутренние ссылки", () => {
  const TARGET = "https://example.ru/blog/fasady/";
  const linked = demoEdit({ id: "l1", status: "proposed", before_title: "Кухни", after_title: "Кухни", before_description: null, after_description: null, link: { url: TARGET, title: "Фасады", mode: "wrap", text: "фасады для кухни", before: "Сначала выберите ", after: ", потом столешницу." }, pr_url: null, can_approve: true, can_reject: true, can_rollback: false });
  const over = () => ({ findPageLinks: vi.fn(async (u: string, s: string | null) => demoLinks(u, s)), proposePageLink: vi.fn(async () => demoPageEdit({ edits: [linked] })) });

  it("подбор, выбор места, предпросмотр и согласие", async () => {
    const api = show(demoPageEdit({ edits: [] }), "owner", over()) as ReturnType<typeof show> & ReturnType<typeof over>;
    fireEvent.change(await screen.findByLabelText("На какую страницу поставить ссылку"), { target: { value: TARGET } });
    fireEvent.click(screen.getByRole("button", { name: "Подобрать место" }));
    fireEvent.click(await screen.findByRole("button", { name: "Поставить здесь" }));
    expect(api.findPageLinks).toHaveBeenCalledWith(TARGET, null);
    await waitFor(() => expect(api.proposePageLink).toHaveBeenCalledWith({ url: TARGET, source: URL_SOURCE, file_sha: "c".repeat(40), mode: "wrap", at: 120, text: "фасады для кухни" }));
    expect(await screen.findByText(/Ссылка в тексте на/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Согласовать и внести на сайт" }));
    await waitFor(() => expect(api.approvePageEdit).toHaveBeenCalledWith("l1", linked.preview_sha));
  });

  it("сами не нашли: просим назвать страницу и отправляем ее", async () => {
    const find = vi.fn(async (u: string, s: string | null) => (s ? demoLinks(u, s) : { ...demoLinks(u, s), sources: [] }));
    show(demoPageEdit({ edits: [] }), "owner", { ...over(), findPageLinks: find });
    fireEvent.change(await screen.findByLabelText("На какую страницу поставить ссылку"), { target: { value: TARGET } });
    fireEvent.click(screen.getByRole("button", { name: "Подобрать место" }));
    expect(await screen.findByText(/Подходящей страницы сами не нашли/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("С какой страницы, можно не заполнять"), { target: { value: URL_SOURCE } });
    fireEvent.click(screen.getByRole("button", { name: "Подобрать место" }));
    await waitFor(() => expect(find).toHaveBeenLastCalledWith(TARGET, URL_SOURCE));
    expect(await screen.findByRole("button", { name: "Добавить такой абзац" })).toBeTruthy();
  });

  it("отказ словами, у вышедшей ссылки своя кнопка возврата, без разрешения формы нет", async () => {
    show(demoPageEdit({ edits: [{ ...linked, status: "verified", can_approve: false, can_reject: false, can_rollback: true }] }), "owner", { ...over(), findPageLinks: vi.fn(async () => { throw new ApiRequestError("already_linked", 409); }) });
    fireEvent.change(await screen.findByLabelText("На какую страницу поставить ссылку"), { target: { value: TARGET } });
    fireEvent.click(screen.getByRole("button", { name: "Подобрать место" }));
    expect((await screen.findByRole("alert")).textContent).toContain("там уже есть");
    expect(screen.getByRole("button", { name: "Убрать ссылку" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Вернуть прежний текст" })).toBeNull();
  });

  it("файл изменился: прежние места убираем; повторное включение прежний подбор не повторяет", async () => {
    const find = vi.fn(async (u: string, s: string | null) => demoLinks(u, s));
    const api = makeApi(demoPageEdit({ edits: [] }), "owner", { ...over(), findPageLinks: find, proposePageLink: vi.fn(async () => { throw new ApiRequestError("stale", 409); }) });
    render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><PageEditPanel request={{ url: TARGET, what: "link", n: 1 }} /></SessionProvider></ApiProvider></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "Поставить здесь" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Подберите место заново");
    expect(screen.queryByRole("button", { name: "Поставить здесь" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Выключить правку страниц" }));
    fireEvent.click(await screen.findByLabelText(PAGE_EDIT_LABEL));
    fireEvent.click(screen.getByRole("button", { name: "Разрешить правку страниц" }));
    expect(await screen.findByRole("form", { name: "Новая ссылка" })).toBeTruthy();
    expect(find).toHaveBeenCalledTimes(1);
  });

  it("разрешение с прежним текстом: просим прочитать новый", async () => {
    show(demoPageEdit({ enabled: false, renew: true, edits: [] }));
    expect(await screen.findByText(/текст разрешения дополнился/)).toBeTruthy();
  });

  it("ответ сервера с мусором не доходит до экрана", () => {
    const place = { mode: "wrap", at: 1, text: "а", before: "", after: "" };
    const got = normalizePageLinks({ url: TARGET, title: "Т", sources: [{ url: URL_SOURCE, title: "И", file_sha: "x", places: [place, { ...place, mode: "raw" }, { ...place, at: "1" }] }, { url: "javascript:1", file_sha: "x", places: [place] }, { url: URL_SOURCE, file_sha: "x", places: [] }] });
    expect(got.sources).toEqual([{ url: URL_SOURCE, title: "И", file_sha: "x", places: [place] }]);
    expect(() => normalizePageLinks({ url: TARGET })).toThrow();
  });
});
