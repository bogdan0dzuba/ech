import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizePageEdit } from "../api/client";
import { demoEdit, demoPageEdit, demoPageLift } from "../api/mockPageEdit";
import { ApiRequestError, type Api, type Me, type PageEditItem, type PageEditState } from "../api/types";
import { SessionProvider } from "../auth/session";
import { PageEditPanel } from "./PageEdit";
import type { LinkBatchRequest } from "./PageLinkBatch";

const link = (n: number, over: Partial<PageEditItem> = {}) => demoEdit({
  id: `l${n}`, url: `https://example.ru/blog/s${n}/`, status: "proposed", preview_sha: String(n).repeat(64).slice(0, 64), pr_url: null, can_approve: true, can_reject: true, can_rollback: false,
  before_title: "", after_title: "", before_description: null, after_description: null,
  link: { url: `https://example.ru/blog/t${n}/`, title: "Фасады", mode: "wrap", text: `анкор ${n}`, before: "до ", after: " после" }, ...over,
});
const many = (n: number) => Array.from({ length: n }, (_, i) => link(i + 1));

function show(first: PageEditState, over: Record<string, unknown> = {}, batch: LinkBatchRequest | null = null, role = "owner") {
  const api = {
    me: vi.fn(async () => ({ user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true }, client: { id: "p", name: "Сайт", slug: "site" }, membership_role: role, platform_role: "client", admin_sections: [], connections: [], site: null }) as unknown as Me),
    getPageLift: vi.fn(async () => demoPageLift({ pages: [], items: [] })),
    getPageEdit: vi.fn(async () => first),
    autoPageLink: vi.fn(async () => first),
    approvePageLinks: vi.fn(async () => demoPageEdit({ edits: [link(1, { status: "opening", can_approve: false, can_reject: false }), link(2, { status: "queued", can_approve: false })] })),
    actPageEdit: vi.fn(async () => demoPageEdit({ edits: [] })),
    ...over,
  };
  const tree = (b: LinkBatchRequest | null) => <MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><PageEditPanel batch={b} /></SessionProvider></ApiProvider></MemoryRouter>;
  const view = render(tree(batch));
  return { api, again: (b: LinkBatchRequest) => view.rerender(tree(b)), unmount: view.unmount };
}
const box = () => document.querySelector('[data-role="link-batch"]') as HTMLElement;
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: true }); });
afterEach(() => vi.useRealTimers());

describe("Общий список ссылок", () => {
  it("одно согласие на все показанные ссылки, каждая видна", async () => {
    const { api } = show(demoPageEdit({ edits: [...many(8), demoEdit({ id: "t", status: "proposed", can_approve: true })] }));
    fireEvent.click(await screen.findByRole("button", { name: "Согласовать все (8) и внести на сайт" }));
    for (let n = 1; n <= 8; n += 1) expect(screen.getByText(`анкор ${n}`)).toBeTruthy();
    // правка заголовка в согласие на ссылки не попадает
    await waitFor(() => expect(api.approvePageLinks).toHaveBeenCalledWith(many(8).map((e) => ({ id: e.id, preview_sha: e.preview_sha }))));
    expect(await screen.findByText(/ждет очереди: 1/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Убрать из очереди" }));
    await waitFor(() => expect(api.actPageEdit).toHaveBeenCalledWith("l2", "reject"));
  });

  it("страниц больше десяти: следующее нажатие берет следующие", async () => {
    const pages = Array.from({ length: 12 }, (_, i) => ({ url: `https://example.ru/blog/p${i}/`, title: null }));
    const autoPageLink = vi.fn(async (_url: string) => demoPageEdit({ edits: many(1) }));
    show(demoPageEdit({ edits: [] }), { autoPageLink, getPageLift: vi.fn(async () => demoPageLift({ total: 12, pages, items: [] })) });
    fireEvent.click(await screen.findByRole("button", { name: "Подобрать ссылки (10)" }));
    expect((await screen.findByRole("button", { name: "Подбираем, список ниже" }) as HTMLButtonElement).disabled).toBe(true);
    for (let i = 0; i < 11; i += 1) await tick(3300);
    fireEvent.click(await screen.findByRole("button", { name: "Подобрать следующие (2)" }));
    for (let i = 0; i < 3; i += 1) await tick(3300);
    expect(autoPageLink.mock.calls.map(([x]) => x)).toEqual(pages.map((p) => p.url));
    expect((await screen.findByRole("button", { name: "Подобрали, список ниже" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("попросили, пока идет прежний подбор: берем следом, а не теряем", async () => {
    const u = (n: number) => `https://example.ru/blog/t${n}/`;
    const autoPageLink = vi.fn(async (_url: string) => demoPageEdit({ edits: many(1) }));
    const { again } = show(demoPageEdit({ edits: [] }), { autoPageLink }, { urls: [u(1), u(2)], n: 1 });
    await screen.findByText(/Подбираем места для ссылок/);
    again({ urls: [u(3)], n: 2 });
    again({ urls: [u(4)], n: 3 });
    for (let i = 0; i < 6; i += 1) await tick(3300);
    expect(autoPageLink.mock.calls.map(([x]) => x)).toEqual([u(1), u(2), u(3), u(4)]);
  });

  it("подбирает по одной с паузой, занятый сервер ждет, неудачные страницы называет", async () => {
    const urls = ["https://example.ru/blog/t1/", "https://example.ru/blog/t2/", "https://example.ru/blog/t3/"];
    const autoPageLink = vi.fn<(url: string) => Promise<PageEditState>>()
      .mockResolvedValueOnce(demoPageEdit({ edits: many(1) }))
      .mockRejectedValueOnce(new ApiRequestError("busy", 503))
      .mockRejectedValueOnce(new ApiRequestError("no_sources", 409))
      .mockResolvedValueOnce(demoPageEdit({ edits: many(2) }));
    show(demoPageEdit({ edits: [] }), { autoPageLink }, { urls, n: 1 });
    expect(await screen.findByText(/Подбираем места для ссылок/)).toBeTruthy();
    expect(autoPageLink).toHaveBeenCalledTimes(1);
    await tick(15000);
    expect(autoPageLink.mock.calls.map((c) => c[0])).toEqual([urls[0], urls[1], urls[1], urls[2]]);
    expect(within(box()).getByText(/\/blog\/t2\/: Подходящей страницы сами не нашли/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Согласовать все \(2\)/ })).toBeTruthy();
  });

  it("файлов в репозитории нет ни для одной страницы: причина видна сразу, без раскрытия", async () => {
    const autoPageLink = vi.fn(async (): Promise<PageEditState> => { throw new ApiRequestError("sources_not_in_repo", 409); });
    show(demoPageEdit({ edits: [] }), { autoPageLink }, { urls: ["https://example.ru/a/", "https://example.ru/b/"], n: 1 });
    expect(await screen.findByText(/Подбираем места для ссылок/)).toBeTruthy();
    await tick(10000);
    expect(autoPageLink).toHaveBeenCalledTimes(2);
    expect(within(box()).getAllByText(/не нашли файлов в основной ветке репозитория сайта/)).toHaveLength(2);
    expect(box().querySelector("details")?.open).toBe(true);
  });

  it("общий отказ останавливает подбор; повторное нажатие начинает заново", async () => {
    const autoPageLink = vi.fn(async (): Promise<PageEditState> => { throw new ApiRequestError("hourly_limit", 429); });
    const { again } = show(demoPageEdit({ edits: [] }), { autoPageLink }, { urls: ["https://example.ru/a/", "https://example.ru/b/"], n: 1 });
    expect((await screen.findByRole("alert")).textContent).toContain("Подбор остановился");
    await tick(10000);
    expect(autoPageLink).toHaveBeenCalledTimes(1);
    again({ urls: ["https://example.ru/b/"], n: 2 });
    await waitFor(() => expect(autoPageLink).toHaveBeenCalledTimes(2));
  });

  it("пока подбираем, согласовать нельзя; ушли со страницы, и запросов больше нет", async () => {
    const autoPageLink = vi.fn(async () => demoPageEdit({ edits: many(3) }));
    const { unmount } = show(demoPageEdit({ edits: many(3) }), { autoPageLink }, { urls: ["https://example.ru/a/", "https://example.ru/b/"], n: 1 });
    await waitFor(() => expect(autoPageLink).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("button", { name: /Согласовать все/ })).toBeNull();
    unmount();
    await tick(10000);
    expect(autoPageLink).toHaveBeenCalledTimes(1);
  });

  it("разрешение выключили и включили: прежнее нажатие подбор не повторяет", async () => {
    const autoPageLink = vi.fn(async () => demoPageEdit({ edits: many(1) }));
    const setPageEditPermission = vi.fn(async (enabled: boolean) => demoPageEdit({ enabled, edits: [] }));
    show(demoPageEdit({ edits: [] }), { autoPageLink, setPageEditPermission }, { urls: ["https://example.ru/a/"], n: 1 });
    await screen.findByText("анкор 1");
    fireEvent.click(screen.getByRole("button", { name: "Выключить правку страниц" }));
    fireEvent.click(await screen.findByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Разрешить правку страниц" }));
    await screen.findByRole("form", { name: "Новая ссылка" });
    await tick(5000);
    expect(autoPageLink).toHaveBeenCalledTimes(1);
  });

  it("отказ по списку перечитывает его; очередь, которую держит прежняя правка, этого не скрывает", async () => {
    const getPageEdit = vi.fn(async () => demoPageEdit({ edits: [demoEdit({ status: "open", error: "protected", can_rollback: false }), link(3, { status: "queued", can_approve: false })] }))
      .mockResolvedValueOnce(demoPageEdit({ edits: many(2) }));
    show(demoPageEdit(), { getPageEdit, approvePageLinks: vi.fn(async () => { throw new ApiRequestError("expired", 409); }) });
    fireEvent.click(await screen.findByRole("button", { name: /Согласовать все \(2\)/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("Срок согласия вышел");
    expect(screen.queryByRole("button", { name: /Согласовать все/ })).toBeNull();
    expect(screen.getByText(/Сначала нужно закончить прежние правки/)).toBeTruthy();
  });

  it("ссылки уже предложены: так и пишем", async () => {
    show(demoPageEdit({ edits: many(1) }), { autoPageLink: vi.fn(async () => { throw new ApiRequestError("link_exists", 409); }) }, { urls: ["https://example.ru/a/"], n: 1 });
    expect(await screen.findByText(/уже предложены или стоят/)).toBeTruthy();
  });

  it("участник списком не согласует", async () => {
    show(demoPageEdit({ edits: many(3) }), {}, null, "member");
    expect(await screen.findByText("анкор 1")).toBeTruthy();
    expect(box()).toBeNull();
  });

  it("незнакомое кабинету состояние пропускается, очередь понятна", () => {
    const raw = demoPageEdit({ edits: [link(1, { status: "queued" }), link(2, { status: "other" as never })] });
    expect(normalizePageEdit(raw).edits.map((e) => e.status)).toEqual(["queued"]);
  });
});
