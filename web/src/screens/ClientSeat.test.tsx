import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { createMockApi } from "../api/mock";
import { demoOldPosts } from "../api/mockOldPosts";
import { demoPageEdit } from "../api/mockPageEdit";
import { demoPageMerge } from "../api/mockPageMerge";
import type { Api } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Analytics from "./Analytics";
import Articles from "./Articles";
import ArticleView from "./ArticleView";
import Connect from "./Connect";
import Home from "./Home";
import { PageEditPanel } from "./PageEdit";
import { PageMergePanel } from "./PageMerge";
import SiteEdit from "./SiteEdit";

// Клиент вошел в кабинет, который завел сотрудник (Issue #1671): согласует и разрешает клиент, остальное ведет сотрудник.

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
function Ready() {
  return useSession().state.status !== "ready" ? null : (
    <Routes>
      <Route path="/overview" element={<Home />} />
      <Route path="/articles" element={<Articles />} />
      <Route path="/articles/:id" element={<ArticleView />} />
      <Route path="/connect" element={<Connect />} />
      <Route path="/edit" element={<SiteEdit />} />
      <Route path="/analytics" element={<Analytics />} />
      <Route path="/page-edit" element={<PageEditPanel />} />
      <Route path="/page-merge" element={<PageMergePanel />} />
    </Routes>
  );
}
type Who = "member" | "staff";
function open(who: Who, path: string, over: Partial<Api> = {}) {
  const api: Api = { ...createMockApi(memoryStorage(), `?mock=${who}&mock_login=1&mock_seat=1`), ...over };
  render(<MemoryRouter initialEntries={[path]}><ApiProvider api={api}><SessionProvider><Ready /></SessionProvider></ApiProvider></MemoryRouter>);
  return api;
}
const page = () => document.body.textContent ?? "";
const off = { open: true, enabled: false, allowed: false, auto: false, text: false, retire: "permission_off", current: false };
afterEach(cleanup);

describe("статьи", () => {
  it("клиент решает и не видит просьбы подключить блог", async () => {
    open("member", "/articles");
    expect(await screen.findByText(/вашего решения\./)).toBeTruthy();
    expect(page()).not.toMatch(/Подключить блог|Требуется ваше действие/);
  });

  it("сотрудник видит, что статьи у клиента, и решить не может", async () => {
    open("staff", "/articles");
    expect(await screen.findByText(/на согласовании у клиента\./)).toBeTruthy();
    expect(page()).not.toMatch(/вашего решения/);
    expect(screen.queryByRole("button", { name: /Согласовать все/ })).toBeNull();
  });

  it("на странице статьи кнопки только у клиента", async () => {
    open("member", "/articles/a1");
    expect(await screen.findByRole("button", { name: /Утвердить/ })).toBeTruthy();
    cleanup();
    open("staff", "/articles/a1");
    expect(await screen.findByText(/Статью согласует клиент: он вошел в кабинет/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Утвердить/ })).toBeNull();
  });
});

describe("«Обзор» клиента", () => {
  it("просит только согласовать статьи, подключения и настройку не поручает", async () => {
    open("member", "/overview");
    expect(await screen.findByText(/ждут вашего решения/)).toBeTruthy();
    expect(within(screen.getByRole("heading", { name: "Нужно от вас" }).closest("section")!).getAllByRole("link").map((x) => x.getAttribute("href"))).toEqual(["/articles"]);
    expect(page()).not.toMatch(/Отметьте цели-заявки|Правки статей ждут вашего согласия|План месяца ждет|Подключить доступ/);
  });

  it("согласовывать нечего: блока «Нужно от вас» нет", async () => {
    open("member", "/overview", { listArticles: async () => [] });
    expect(await screen.findByText(/Подключения и настройку ведет ваш менеджер Echo AI/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Нужно от вас" })).toBeNull();
  });
});

describe("разрешения менять сайт", () => {
  it("клиент находит их в «Подключениях», самих подключений не настраивает", async () => {
    open("member", "/connect", { getSiteEdit: async () => demoOldPosts({ old: off }), getPageEdit: async () => demoPageEdit({ enabled: false, edits: [] }), getPageMerge: async () => demoPageMerge({ enabled: false, items: [], batches: [] }) });
    expect(await screen.findByRole("heading", { name: "Ваши разрешения" })).toBeTruthy();
    expect(await screen.findByText("Разрешить правку старых записей")).toBeTruthy();
    expect(await screen.findByText("Разрешить правку страниц", { selector: "button" })).toBeTruthy();
    expect(await screen.findByText("Разрешить объединение страниц", { selector: "button" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Подключить/ })).toBeNull();
  });

  it("правка страниц включена подключением: клиент видит это и может выключить", async () => {
    const setPageEditPermission = vi.fn().mockRejectedValueOnce(new Error("сбой")).mockResolvedValue(demoPageEdit({ enabled: false, auto: false, edits: [] }));
    open("member", "/connect", { getPageEdit: async () => demoPageEdit({ enabled: true, auto: true, edits: [] }), setPageEditPermission });
    const button = await screen.findByRole("button", { name: "Выключить правку страниц" });
    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toBeTruthy();
    fireEvent.click(button);
    expect(await screen.findByText("Разрешить правку страниц", { selector: "button" })).toBeTruthy();
    expect(setPageEditPermission).toHaveBeenCalledWith(false);
  });

  it("разрешать нечего или не прочиталось: так и сказано", async () => {
    const none = { getSiteEdit: async () => demoOldPosts({ old: { ...off, open: false } }), getPageEdit: async () => demoPageEdit({ available: false, enabled: false, edits: [] }), getPageMerge: async () => demoPageMerge({ available: false, enabled: false, items: [], batches: [] }) };
    const base = createMockApi(memoryStorage(), "?mock=member&mock_login=1&mock_seat=1");
    const me = async () => { const m = (await base.me())!; return { ...m, site: { ...m.site!, engine: "tilda" as const } }; };
    open("member", "/connect", { ...none, me });
    expect(await screen.findByText("Сейчас разрешать нечего.")).toBeTruthy();
    cleanup();
    open("member", "/connect", { ...none, me, getPageMerge: async () => { throw new Error("сбой"); } });
    expect(await screen.findByText(/Часть разрешений не загрузилась/)).toBeTruthy();
    expect(screen.queryByText("Сейчас разрешать нечего.")).toBeNull();
  });

  it("клиент выключает объединение страниц сам, сбой назван", async () => {
    const setPageMergePermission = vi.fn().mockRejectedValueOnce(new Error("сбой")).mockResolvedValue(demoPageMerge({ enabled: false, items: [], batches: [] }));
    open("member", "/connect", { getPageMerge: async () => demoPageMerge({ enabled: true }), setPageMergePermission });
    const button = await screen.findByRole("button", { name: "Выключить объединение страниц" });
    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toBeTruthy();
    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Выключить объединение страниц" })).toBeNull());
    expect(setPageMergePermission).toHaveBeenCalledWith(false);
  });

  it("участнику без права согласовать блока нет", async () => {
    const base = createMockApi(memoryStorage(), "?mock=member&mock_login=1");
    open("member", "/connect", { me: base.me.bind(base) });
    expect(await screen.findByText(/настраивает владелец вашего клиента/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Ваши разрешения" })).toBeNull();
  });

  it("правка записей: клиент разрешает, правки согласует менеджер", async () => {
    const real = await createMockApi(memoryStorage(), "?mock=connected&mock_login=1").getSiteEdit();
    const getSiteEdit = async () => ({ ...real, available: true, enabled: false });
    open("member", "/edit", { getSiteEdit });
    expect(await screen.findByText(/после согласия моего менеджера Echo AI на каждую правку/)).toBeTruthy();
    expect(page()).not.toMatch(/ждет вашего согласия|только после вашего согласия/);
    cleanup();
    open("staff", "/edit", { getSiteEdit });
    expect(await screen.findByText("Включить может только клиент: он вошел в кабинет.")).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("сотруднику вместо просьбы разрешить правку и объединение страниц сказано, что решает клиент", async () => {
    open("staff", "/page-edit", { getPageEdit: async () => demoPageEdit({ enabled: false, edits: [] }) });
    expect(await screen.findByText(/Разрешить правку страниц может только клиент/)).toBeTruthy();
    expect(screen.queryByText("Разрешить правку страниц", { selector: "button" })).toBeNull();
    cleanup();
    open("staff", "/page-merge", { getPageMerge: async () => demoPageMerge({ enabled: false, items: [], batches: [] }) });
    expect(await screen.findByText(/Разрешить объединение страниц может только клиент/)).toBeTruthy();
    expect(screen.queryByText("Разрешить объединение страниц", { selector: "button" })).toBeNull();
  });

  it("«Страницы и статьи»: просьба видна клиенту, но проверку страниц он не выключает", async () => {
    open("member", "/analytics?tab=pages", { getPageEdit: async () => demoPageEdit({ enabled: false, edits: [] }) });
    expect(await screen.findByText("Разрешить правку страниц", { selector: "button" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Выключить проверку" })).toBeNull();
  });
});
