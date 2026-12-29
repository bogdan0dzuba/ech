import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizePageMerge } from "../api/client";
import { ApiProvider } from "../api/context";
import { demoMerge, demoMergeBatch, demoPageMerge } from "../api/mockPageMerge";
import { ApiRequestError, type Api, type Me, type PageMergeItem, type PageMergeRow, type PageMergeState } from "../api/types";
import { SessionProvider } from "../auth/session";
import { PAGE_MERGE_LABEL, PAGE_MERGE_VERSION, pageMergeReason, parseMergeRows } from "../pageMerge";
import { PageMergePanel } from "./PageMerge";

const A = "https://example.ru/blog/a/", B = "https://example.ru/blog/b/";
const proposed = (over = {}) => demoMerge({ id: "p1", batch: null, url: A, title: "Слабая", status: "proposed", info: { words: 420, heads: ["Что это"], visited: true }, preview_sha: "1".repeat(64), can_rollback: false, verified_at: null, ...over });

function show(first: PageMergeState, { role = "owner", staff = false, ...over }: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn(async () => ({ user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true }, client: { id: "p", name: "Сайт", slug: "site" }, membership_role: role, platform_role: "client", admin_sections: [], connections: [], site: null }) as unknown as Me),
    getPageMerge: vi.fn(async () => first),
    setPageMergePermission: vi.fn(async (enabled: boolean) => demoPageMerge({ enabled })),
    proposePageMerge: vi.fn(async (rows: PageMergeRow[]) => ({ state: first, results: rows.map((r) => ({ url: r.url, error: null as string | null })) })),
    approvePageMerge: vi.fn(async () => demoPageMerge()),
    actPageMerge: vi.fn(async () => demoPageMerge()),
    nudgePageMerge: vi.fn(async () => demoPageMerge()),
    ...over,
  };
  render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><PageMergePanel staff={staff as boolean} /></SessionProvider></ApiProvider></MemoryRouter>);
  return api;
}
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

describe("Объединение страниц", () => {
  it("сайт не снимает страницы (Issue #1584): новых не убираем, список разобрать и вернуть страницу можно", async () => {
    show(normalizePageMerge(demoPageMerge({ reach: { edits: "ok", merges: "stopped", match: "yes", pages: 4, missing: 0, checked_at: null }, items: [proposed(), demoMerge()] })));
    expect((await screen.findByText(/Объединение остановлено/)).textContent).toContain("клиента ни о чем не просим");
    expect(screen.queryByLabelText("Список страниц")).toBeNull();
    expect(screen.queryByText(/Согласовать все/)).toBeNull();
    expect(screen.getByText("Убрать из списка")).toBeTruthy();
    expect(screen.getByText("Вернуть страницу")).toBeTruthy();
  });

  it("выключено: включается только после галочки, с версией прочитанного текста", async () => {
    const api = show(demoPageMerge({ enabled: false, items: [], batches: [] }));
    const button = (await screen.findByText("Разрешить объединение страниц", { selector: "button" })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.queryByLabelText("Список страниц")).toBeNull();
    fireEvent.click(screen.getByLabelText(PAGE_MERGE_LABEL));
    fireEvent.click(button);
    await waitFor(() => expect(api.setPageMergePermission).toHaveBeenCalledWith(true, { version: PAGE_MERGE_VERSION, repo: "example/site", site_url: "https://example.ru" }));
    expect(await screen.findByLabelText("Список страниц")).toBeTruthy();
  });

  it("согласие показывает сайт и репозиторий; сменились в другом окне: отказ виден, разрешения нет (Issue #1563)", async () => {
    show(demoPageMerge({ enabled: false, items: [], batches: [] }), { setPageMergePermission: vi.fn(async () => { throw new ApiRequestError("place_changed", 409); }) });
    fireEvent.click(await screen.findByLabelText(PAGE_MERGE_LABEL));
    expect(document.querySelector("[data-role=permission-place]")?.textContent).toBe("Разрешение для сайта example.ru и репозитория example/site.");
    fireEvent.click(screen.getByText("Разрешить объединение страниц", { selector: "button" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Сайт или репозиторий с тех пор сменился");
  });

  it("репозиторий и сайт не теряются при разборе ответа", () => {
    expect(normalizePageMerge({ ...demoPageMerge(), repo: "a/b", site_url: "https://a.ru" })).toMatchObject({ repo: "a/b", site_url: "https://a.ru" });
  });

  it("одно согласие на весь показанный список, с меткой каждого предпросмотра", async () => {
    const items = Array.from({ length: 30 }, (_, n) => proposed({ id: `p${n}`, preview_sha: String(n), info: { words: 1, heads: [], visited: n === 0 }, target: n === 1 ? null : B }));
    const api = show(demoPageMerge({ items, batches: [] }));
    const button = await screen.findByRole("button", { name: "Согласовать все (30) и внести на сайт" });
    expect(document.querySelectorAll('[data-status="proposed"]')).toHaveLength(30); // согласие относится к показанному: ничего не свернуто
    expect(screen.getByText(/заходили из поиска: 1/)).toBeTruthy();
    expect(screen.getByText(/убрать совсем: 1/)).toBeTruthy();
    fireEvent.click(button);
    await waitFor(() => expect(api.approvePageMerge).toHaveBeenCalledWith(items.map((i) => ({ id: i.id, preview_sha: i.preview_sha }))));
  });

  it.each([["yes", /ведут прежние переадресации/], ["unknown", /прочитать не удалось/], ["no", null], ["new", null], [undefined, null]])("прежние переадресации на убираемую страницу: %s", async (value, want) => {
    const item = { ...proposed({ target: null, target_title: null }), info: { words: 5, heads: [], visited: null, old_redirects: value } };
    show(normalizePageMerge(demoPageMerge({ items: [item as PageMergeItem] })));
    await screen.findByText(/Убрать из поиска/);
    if (want) expect(screen.getByText(want)).toBeTruthy();
    else expect(screen.queryByText(/прежние переадресации/i)).toBeNull();
  });

  it.each([[3, true], [0, false], [null, false], [undefined, false]])("на убираемую страницу ссылаются другие: %s", async (value, said) => {
    const item = { ...proposed({ target: null, target_title: null }), info: { words: 5, heads: [], visited: null, linked_from: value } };
    show(normalizePageMerge(demoPageMerge({ items: [item as PageMergeItem] })));
    await screen.findByText(/Убрать из поиска/);
    expect(!!screen.queryByText(/ссылаются другие страницы сайта \(3\)/)).toBe(said);
    expect(!!screen.queryByText(/ссылаются/)).toBe(said);
  });

  it("предпросмотр говорит, что потеряем, куда ведет и какой раздел появится", async () => {
    show(demoPageMerge({ items: [proposed({ section: "## Замер\n\nТекст раздела", has_section: true }), proposed({ id: "p2", target: null, target_title: null, info: { words: 5, heads: [], visited: null } })] }));
    const first = (await screen.findByText("Как выбрать кухню")).closest("li") as HTMLElement;
    expect(first.textContent).toContain("Слов: 420");
    expect(first.textContent).toContain("За 28 дней на нее заходили из поиска");
    expect(first.textContent).toContain("Разделы: Что это");
    expect(within(first).getByText(/Текст раздела/)).toBeTruthy();
    const second = screen.getByText("Убрать из поиска, без переадресации").closest("li") as HTMLElement;
    expect(second.textContent).toContain("О переходах из поиска данных нет");
    fireEvent.click(within(second).getByRole("button", { name: "Убрать из списка" }));
  });

  it("список из таблицы уходит частями, непрочитанное присылается снова, отказы названы", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const seen: string[][] = [];
    let busy = true;
    const api = show(demoPageMerge({ items: [], batches: [] }), {
      proposePageMerge: vi.fn(async (rows: PageMergeRow[]) => {
        seen.push(rows.map((r) => r.url));
        if (seen.length === 1) throw new ApiRequestError("busy", 503);
        const results = rows.map((r, n) => ({ url: r.url, error: n === 9 && busy ? "busy" : r.url.endsWith("/3/") ? "trial_running" : null }));
        busy = false;
        return { state: demoPageMerge({ items: [], batches: [] }), results };
      }),
    });
    const text = Array.from({ length: 12 }, (_, n) => `https://example.ru/blog/${n}/\t${n % 2 ? B : "убрать"}`).join("\n");
    fireEvent.change(await screen.findByLabelText(/Что с чем объединить/), { target: { value: `${text}\nне адрес` } });
    fireEvent.click(screen.getByRole("button", { name: "Проверить и добавить в список (12)" }));
    for (let n = 0; n < 3; n += 1) await act(async () => { await vi.advanceTimersByTimeAsync(3300); });
    await screen.findByText("Не вошли (2)");
    expect(api.proposePageMerge).toHaveBeenCalledTimes(3);
    expect(seen.map((x) => x.length)).toEqual([10, 10, 3]);
    expect(seen[2]).toEqual([9, 10, 11].map((n) => `https://example.ru/blog/${n}/`));
    expect(screen.getByText(/\/blog\/3\/:/).textContent).toContain("идущую проверку ссылок");
    expect((screen.getByLabelText(/Что с чем объединить/) as HTMLTextAreaElement).value).toBe("");
  });

  it("остановка на полпути оставляет неотправленное в поле", async () => {
    show(demoPageMerge({ items: [], batches: [] }), { proposePageMerge: vi.fn(async () => { throw new ApiRequestError("permission_off", 409); }) });
    fireEvent.change(await screen.findByLabelText(/Что с чем объединить/), { target: { value: `${A} убрать` } });
    fireEvent.click(screen.getByRole("button", { name: /Проверить и добавить/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("Разрешение на объединение страниц выключено");
    expect((screen.getByLabelText(/Что с чем объединить/) as HTMLTextAreaElement).value).toBe(`${A}\tубрать`);
  });

  it("раздел можно приложить к одной паре", async () => {
    const api = show(demoPageMerge({ items: [], batches: [] }));
    const box = await screen.findByLabelText(/Что с чем объединить/);
    fireEvent.change(box, { target: { value: `${A} убрать` } });
    expect(screen.queryByLabelText(/Раздел, который переносим/)).toBeNull();
    fireEvent.change(box, { target: { value: `${A} ${B}` } });
    fireEvent.change(screen.getByLabelText(/Раздел, который переносим/), { target: { value: "Текст" } });
    fireEvent.click(screen.getByRole("button", { name: /Проверить и добавить/ }));
    await waitFor(() => expect(api.proposePageMerge).toHaveBeenCalledWith([{ url: A, target: B, section: "Текст" }]));
  });

  it("очередь остановилась: причина, продолжить и вернуть с подтверждением", async () => {
    const ask = vi.spyOn(window, "confirm").mockReturnValue(false);
    const api = show(demoPageMerge({
      paused: { error: "not_permanent" }, items: [demoMerge({ id: "x", status: "moving", error: "not_permanent" }), demoMerge({ id: "y" })],
      batches: [demoMergeBatch({ status: "merged", error: "not_permanent", count: 2 })],
    }));
    expect((await screen.findByText(/Очередь остановлена/)).closest("div")!.textContent).toContain("временно (302)");
    fireEvent.click(screen.getAllByRole("button", { name: "Вернуть страницу" })[0]);
    expect(ask).toHaveBeenCalled();
    expect(api.actPageMerge).not.toHaveBeenCalled();
    ask.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Вернуть страницы (2)" }));
    await waitFor(() => expect(api.actPageMerge).toHaveBeenCalledWith("rollback", ["x", "y"]));
  });

  it("продолжить и проверить это разные действия", async () => {
    const api = show(demoPageMerge({ paused: { error: "closed" }, items: [demoMerge({ status: "moving" })] }));
    fireEvent.click(await screen.findByRole("button", { name: "Продолжить очередь" }));
    await waitFor(() => expect(api.nudgePageMerge).toHaveBeenCalledWith("resume"));
  });

  it("участник только смотрит", async () => {
    show(demoPageMerge({ items: [proposed(), demoMerge()], paused: { error: "closed" } }), { role: "member" });
    await screen.findByText("Слабая");
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("сотрудник без разрешения владельца ничего не меняет и сам его не включает", async () => {
    show(demoPageMerge({ enabled: false, items: [proposed(), demoMerge()] }), { staff: true });
    expect(await screen.findByText(/еще не разрешил объединение страниц/)).toBeTruthy();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("отказ по списку перечитывает его", async () => {
    const api = show(demoPageMerge({ items: [proposed()] }), { approvePageMerge: vi.fn(async () => { throw new ApiRequestError("expired", 409); }) });
    fireEvent.click(await screen.findByRole("button", { name: /Согласовать все/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("Срок согласия у части страниц вышел");
    expect(api.getPageMerge).toHaveBeenCalledTimes(2);
  });

  it("сайт не в репозитории: раздела нет", async () => {
    const api = show(demoPageMerge({ available: false, reason: "no_access", enabled: false, items: [], batches: [] }));
    await waitFor(() => expect(api.getPageMerge).toHaveBeenCalled());
    expect(screen.queryByText("Объединение страниц")).toBeNull();
  });
});

describe("разбор списка и ответа", () => {
  it("исход назван явно: забытый второй адрес не значит «убрать»", () => {
    expect(parseMergeRows(`${A}\t${B}\r\n\n${B} ;  Убрать из поиска\n${A}\n${A} ${B} ${B}\nhttp://example.ru/x/ убрать`)).toEqual({
      rows: [{ url: A, target: B, section: null }, { url: B, target: null, section: null }],
      bad: [A, `${A} ${B} ${B}`, "http://example.ru/x/ убрать"],
    });
  });

  it("незнакомое состояние и чужие ссылки не показываем", () => {
    const s = normalizePageMerge({ ...demoPageMerge(), items: [demoMerge(), { ...demoMerge(), status: "new" }, { ...demoMerge(), target: "javascript:alert(1)" }], batches: [{ ...demoMergeBatch(), pr_url: "https://evil.example/pull/1" }] });
    expect([s.items.length, s.batches[0].pr_url]).toEqual([1, null]);
    expect(() => normalizePageMerge({ items: [] })).toThrow();
    expect(pageMergeReason("что-то новое")).toContain("Не получилось");
  });

  it("сотрудник ходит на маршруты этого клиента", async () => {
    const seen: string[] = [];
    const api = createHttpApi("https://api.example", (async (u: string) => { seen.push(String(u)); return new Response(JSON.stringify({ ...demoPageMerge(), results: [{ url: A, error: "busy" }] }), { status: 200, headers: { "Content-Type": "application/json" } }); }) as unknown as typeof fetch);
    expect((await api.clientPageMerge("c1").proposePageMerge([{ url: A, target: null, section: null }])).results).toEqual([{ url: A, error: "busy" }]);
    await api.actPageMerge("rollback", ["1"]);
    expect(seen).toEqual(["https://api.example/api/admin/clients/c1/page-merge/proposals", "https://api.example/api/site/page-merge/rollback"]);
  });
});
