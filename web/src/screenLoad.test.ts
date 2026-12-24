import { act, render } from "@testing-library/react";
import { createElement, Suspense } from "react";
import { BrowserRouter, Link, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LOAD, loadFirst, loadRest, needed, onlyAhead, screen as page, screenOf } from "./screenLoad";

const RAW = import.meta.glob<string>(["./**/*.tsx", "./styles/all.ts"], { query: "?raw", import: "default", eager: true });
const src = (name: string) => RAW[`./${name}`];

describe("экраны отдельными файлами", () => {
  it("у каждого адреса кабинета из App.tsx есть файл, который грузится сразу", () => {
    const paths = [...src("App.tsx").matchAll(/<Route path="([^"*]+)"/g)].map((m) => m[1]);
    expect(paths.length).toBeGreaterThan(15);
    const without = paths.filter((p) => p !== "/login" && !p.startsWith("audit") && screenOf(`/${p.replace(/:\w+/g, "x1")}`) === null);
    expect(without).toEqual([]);
    expect(screenOf("/")).toBe("");
  });

  it("вложенные адреса ведут на свой экран, чужие и служебные ни на какой", () => {
    expect(screenOf("/articles/42")).toBe("article");
    expect(screenOf("/articles")).toBe("articles");
    expect(screenOf("/analytics/months/2026-11")).toBe("month");
    expect(screenOf("/analytics/")).toBe("analytics");
    for (const p of ["/login", "/admin/clients", "/month", "/article", "/constructor", "/нет"]) expect(screenOf(p)).toBeNull();
  });

  it("App.tsx не тянет экраны обычным импортом", () => {
    const whole = [...src("App.tsx").matchAll(/^import .* from "\.\/screens\/(\w+)";/gm)].map((m) => m[1]);
    expect(whole.sort()).toEqual(["Audit", "Layout", "Login", "Sections"]);
  });

  describe("загрузка", () => {
    type Key = keyof typeof LOAD;
    let asked: Key[] = [];
    let answer: Partial<Record<Key, { ok: () => void; no: () => void }>> = {};
    beforeEach(() => {
      asked = [];
      answer = {};
      for (const k of Object.keys(LOAD) as Key[]) {
        vi.spyOn(LOAD, k).mockImplementation((() => new Promise<void>((ok, no) => {
          asked.push(k);
          answer[k] = { ok, no: () => no(new Error("нет файла")) };
        })) as never);
      }
    });
    afterEach(() => vi.restoreAllMocks());
    const step = async (k: Key, how: "ok" | "no" = "ok") => {
      await vi.waitFor(() => expect(asked).toContain(k));
      answer[k]![how]();
    };

    it("сначала экран адреса, потом запас по одному; сбой одного файла остальные не останавливает", async () => {
      let run: (() => void) | undefined;
      loadFirst("/analytics");
      loadRest((r) => { run = r; return () => undefined; });
      expect(asked).toEqual(["analytics"]);
      expect(onlyAhead()).toBe(false);
      await new Promise((r) => setTimeout(r, 0));
      expect(run).toBeUndefined(); // экран адреса еще в пути
      await step("analytics", "no"); // и его сбой запас не отменяет
      await vi.waitFor(() => expect(run).toBeDefined());
      run!();
      const all = Object.keys(LOAD) as Key[];
      for (const [i, k] of all.entries()) {
        await vi.waitFor(() => expect(asked.length).toBe(i + 2)); // следующий не раньше ответа на прошлый
        expect(asked.at(-1)).toBe(k);
        expect(onlyAhead()).toBe(true);
        answer[k]![i % 3 === 0 ? "no" : "ok"]();
      }
      await vi.waitFor(() => expect(onlyAhead()).toBe(false));
    });

    it("человек открыл экран, пока грузится запас: сбой уже важен", async () => {
      loadFirst("/login");
      loadRest((r) => { r(); return () => undefined; });
      await vi.waitFor(() => expect(onlyAhead()).toBe(true));
      const opened = needed(LOAD.help).catch(() => "сбой");
      expect(onlyAhead()).toBe(false);
      answer.help!.no();
      expect(await opened).toBe("сбой");
      expect(onlyAhead()).toBe(true);
      for (const [i, k] of (Object.keys(LOAD) as Key[]).entries()) {
        await vi.waitFor(() => expect(asked.length).toBe(i + 2));
        answer[k]!.ok();
      }
      await vi.waitFor(() => expect(onlyAhead()).toBe(false));
    });

    it("обычный запас ждет загрузки страницы и еще 3 секунды", async () => {
      const state = vi.spyOn(document, "readyState", "get").mockReturnValue("interactive");
      vi.useFakeTimers();
      try {
        loadFirst("/login");
        const stop = loadRest();
        await vi.advanceTimersByTimeAsync(10_000);
        expect(asked).toEqual([]);
        window.dispatchEvent(new Event("load"));
        await vi.advanceTimersByTimeAsync(2_900);
        expect(asked).toEqual([]);
        await vi.advanceTimersByTimeAsync(200);
        expect(asked.length).toBe(1);
        stop();
        answer[asked[0]]!.ok();
        await vi.advanceTimersByTimeAsync(0);
        state.mockReturnValue("complete");
        const again = loadRest(); // страница уже загружена, слушать нечего
        await vi.advanceTimersByTimeAsync(3_000);
        expect(asked.length).toBe(2);
        again();
        answer[asked[1]]!.ok();
        await vi.advanceTimersByTimeAsync(0);
      } finally {
        vi.useRealTimers();
      }
    });

    it("вышли из кабинета: запас дальше не грузится", async () => {
      loadFirst("/login");
      const cancelled = vi.fn();
      const stop = loadRest((r) => { r(); return cancelled; });
      await vi.waitFor(() => expect(asked.length).toBe(1));
      stop();
      expect(cancelled).toHaveBeenCalled();
      answer[asked[0]]!.ok();
      await vi.waitFor(() => expect(onlyAhead()).toBe(false));
      expect(asked.length).toBe(1);
    });

    it("экономия трафика: запаса нет", async () => {
      Object.defineProperty(navigator, "connection", { value: { saveData: true }, configurable: true });
      try {
        const later = vi.fn();
        loadFirst("/analytics");
        loadRest(later);
        await step("analytics");
        await new Promise((r) => setTimeout(r, 0));
        expect(later).not.toHaveBeenCalled();
      } finally {
        Reflect.deleteProperty(navigator, "connection");
      }
    });
  });

  it("файл в пути: адрес уже новый, на месте экрана заглушка", async () => {
    let come: (m: { default: () => string }) => void = () => undefined;
    const load = () => new Promise<{ default: () => string }>((r) => { come = r; });
    const Late = page(load, (m) => m.default);
    const Where = () => createElement("i", null, useLocation().pathname);
    const app = () => createElement(BrowserRouter, { useTransitions: false }, createElement(Where), createElement(Link, { to: "/b" }, "открыть"),
      createElement(Suspense, { fallback: "ждем" }, createElement(Routes, null,
        createElement(Route, { path: "/b", element: createElement(Late) }), createElement(Route, { path: "*", element: "прежний" }))));
    window.history.replaceState({}, "", "/a");
    const view = render(app());
    await act(async () => view.getByText("открыть").click());
    expect(view.container.textContent).toBe("/bоткрытьждем");
    await act(async () => come({ default: () => "экран" }));
    expect(view.container.textContent).toBe("/bоткрытьэкран");
    view.unmount();
  });

  it("файл пришел с запасом: первое открытие без заглушки", async () => {
    const load = () => Promise.resolve({ default: () => "экран" });
    await needed(load);
    const wait = vi.fn(() => "ждем");
    const view = render(createElement(Suspense, { fallback: createElement(wait) }, createElement(page(load, (m) => m.default))));
    expect(view.container.textContent).toBe("экран");
    expect(wait).not.toHaveBeenCalled();
    view.unmount();
  });

  it("запас зовет каркас кабинета, а не страница входа", () => {
    expect(src("screens/Layout.tsx")).toContain("useEffect(() => loadRest(), []);");
    expect(src("main.tsx")).not.toContain("loadRest");
  });

  it("каждый lazy грузится через needed", () => {
    const code = Object.entries(RAW).filter(([f]) => !f.includes(".test."));
    const plain = code.filter(([, text]) => /lazy\(\(\) => (?!needed\()/.test(text)).map(([f]) => f);
    expect(plain).toEqual([]);
    expect(code.filter(([, text]) => text.includes("lazy(() => needed(")).length).toBeGreaterThan(2);
  });

  it("в кабинете переход не откладывается", () => {
    expect(src("App.tsx")).toContain("<BrowserRouter useTransitions={false}>");
  });
});

it("все стили экранов вписаны в общий порядок styles/all.ts", () => {
  const listed = [...src("styles/all.ts").matchAll(/^import "(.+)";$/gm)].map((m) => m[1].split("/").pop());
  const files = Object.keys(RAW).filter((f) => f.endsWith(".tsx") && !f.startsWith("./admin/") && !f.includes(".test."));
  const used = new Set(files.flatMap((f) => [...RAW[f].matchAll(/^import ".*?([\w-]+\.css)";$/gm)].map((m) => m[1])));
  expect([...used].filter((f) => !listed.includes(f))).toEqual([]);
});
