import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizePageEdit } from "../api/client";
import { ApiProvider } from "../api/context";
import { demoEdit, demoPageEdit, demoReadPage } from "../api/mockPageEdit";
import { demoPageWatch } from "../api/mockPageWatch";
import { ApiRequestError, type Api, type Me, type PageEditState } from "../api/types";
import { SessionProvider } from "../auth/session";
import { PAGE_EDIT_LABEL, PAGE_EDIT_VERSION, pageEditReason } from "../pageEdit";
import { Pages } from "./analytics/Pages";
import { PageEditPanel } from "./PageEdit";

const proposed = demoEdit({ id: "p1", status: "proposed", pr_url: null, can_approve: true, can_reject: true, can_rollback: false });
const URL = "https://example.ru/blog/fasady/";

function makeApi(first: PageEditState, role: string, over: Record<string, unknown>) {
  return {
    me: vi.fn(async () => ({ user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true }, client: { id: "p", name: "Сайт", slug: "site" }, membership_role: role, platform_role: "client", admin_sections: [], connections: [], site: null }) as unknown as Me),
    getPageEdit: vi.fn(async () => first),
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

describe("Правка страниц", () => {
  it("выключено: включается только после галочки, с версией прочитанного текста", async () => {
    const api = show(demoPageEdit({ enabled: false, edits: [] }));
    const button = (await screen.findByRole("button", { name: "Включить правку страниц" })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.getByText(/сам сольет его в основную ветку, если в нем только эта правка/)).toBeTruthy();
    expect(screen.queryByRole("form", { name: "Новая правка" })).toBeNull();
    fireEvent.click(screen.getByLabelText(PAGE_EDIT_LABEL));
    fireEvent.click(button);
    await waitFor(() => expect(api.setPageEditPermission).toHaveBeenCalledWith(true, PAGE_EDIT_VERSION));
    expect(await screen.findByRole("form", { name: "Новая правка" })).toBeTruthy();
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
    expect(pageEditReason(demoEdit({ status: "open", error: "forbidden" }))).toContain("Слейте запрос сами");
    expect(pageEditReason(demoEdit({ status: "open", error: "permission_off" }))).toContain("сами мы этот запрос не сольем");
    expect(pageEditReason(demoEdit({ status: "failed", error: "token_invalid" }))).toContain("«Подключениях»");
    expect(pageEditReason(demoEdit({ status: "failed", error: "disconnected", pr_url: "https://github.com/a/b/pull/1" }))).toContain("Проверьте запрос на GitHub");
    expect(pageEditReason(demoEdit({ status: "failed", error: "disconnected", pr_url: null }))).not.toContain("GitHub");
    expect(pageEditReason(demoEdit({ status: "open", error: "pr_old" }))).toContain("нажмите «Проверить»");
  });

  it("запрос сливает владелец: причина и ссылка видны", async () => {
    show(demoPageEdit({ edits: [demoEdit({ status: "open", error: "protected", can_check: true, can_rollback: false })] }));
    expect(await screen.findByText(/Основная ветка защищена.*Слейте запрос сами/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Запрос на GitHub" }).getAttribute("href")).toBe("https://github.com/example/site/pull/12");
    expect(screen.getByRole("button", { name: "Проверить" })).toBeTruthy();
  });

  it("возврат прежнего текста доступен и после выключения", async () => {
    const api = show(demoPageEdit({ enabled: false }));
    fireEvent.click(await screen.findByRole("button", { name: "Вернуть прежний текст" }));
    await waitFor(() => expect(api.actPageEdit).toHaveBeenCalledWith("e1", "rollback"));
  });

  it("участник видит правки, но не меняет", async () => {
    show(demoPageEdit({ edits: [proposed] }), "member");
    const card = (await screen.findByText("Ждет вашего согласия")).closest("li") as HTMLElement;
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
    const api = makeApi(demoPageEdit({ edits: [] }), "owner", { getPageWatch: vi.fn(async () => watch), readPageForEdit: read, getSitePages: vi.fn(() => new Promise(() => {})), listPublishedResults: vi.fn(() => new Promise(() => {})), listPublished: vi.fn(() => new Promise(() => {})) });
    render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><Pages period="28" support={false} /></SessionProvider></ApiProvider></MemoryRouter>);
    const button = await screen.findByRole("button", { name: "Предложить текст", hidden: true });
    fireEvent.click(button);
    await waitFor(() => expect(read).toHaveBeenCalledWith(watch.groups.find((g) => g.kind === "title")?.rows[0].url));
    expect(await screen.findByDisplayValue("Фасады")).toBeTruthy();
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
