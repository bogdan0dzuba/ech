import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { checkVersion, createVersionState, reloadOnce } from "./appVersion";
import * as screenLoad from "./screenLoad";
import VersionWatch from "./VersionWatch";

const A = "a".repeat(40);
const B = "b".repeat(40);
const reply = (text: string, ok = true) => Promise.resolve({ ok, text: () => Promise.resolve(text) } as Response);

describe("проверка версии (решение 939)", () => {
  it("без версии сборки выключена: сервер не спрашиваем", async () => {
    const f = vi.fn(() => reply(B));
    expect(await checkVersion(createVersionState(null), 0, f as unknown as typeof fetch)).toBeNull();
    expect(f).not.toHaveBeenCalled();
  });
  it("другая версия на сервере: запоминается; та же или мусор: нет", async () => {
    const st = createVersionState(A);
    expect(await checkVersion(st, 0, (() => reply(A + "\n")) as unknown as typeof fetch)).toBeNull();
    expect(await checkVersion(st, 61_000, (() => reply("<html>")) as unknown as typeof fetch)).toBeNull();
    expect(await checkVersion(st, 122_000, (() => reply(B, false)) as unknown as typeof fetch)).toBeNull();
    expect(await checkVersion(st, 183_000, (() => Promise.reject(new Error("net"))) as unknown as typeof fetch)).toBeNull();
    expect(await checkVersion(st, 244_000, (() => reply(B)) as unknown as typeof fetch)).toBe(B);
  });
  it("не чаще раза в минуту", async () => {
    const st = createVersionState(A);
    const f = vi.fn(() => reply(A));
    await checkVersion(st, 0, f as unknown as typeof fetch);
    await checkVersion(st, 59_000, f as unknown as typeof fetch);
    expect(f).toHaveBeenCalledTimes(1);
    await checkVersion(st, 60_000, f as unknown as typeof fetch);
    expect(f).toHaveBeenCalledTimes(2);
  });
  it("перезагрузка одна на версию; без хранилища ее нет (нет цикла)", () => {
    const store = new Map<string, string>();
    const s = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) };
    const reload = vi.fn();
    expect(reloadOnce(B, s, reload)).toBe(true);
    expect(reloadOnce(B, s, reload)).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(reloadOnce(B, null, reload)).toBe(false); // хранилища нет вовсе (Firefox dom.storage.enabled=false)
    const broken = { getItem: () => { throw new Error("closed"); }, setItem: () => undefined };
    expect(reloadOnce(A, broken, reload)).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
  });
});

function Go() {
  const nav = useNavigate();
  return <button onClick={() => nav("/analytics?tab=pages")}>перейти</button>;
}

describe("VersionWatch", () => {
  beforeEach(() => sessionStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it("новая версия: плашка сразу, перезагрузка на переходе, один раз", async () => {
    vi.stubGlobal("fetch", vi.fn(() => reply(B)));
    const st = createVersionState(A);
    const reload = vi.fn();
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Go />
        <VersionWatch st={st} reload={reload} />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("status")).toBeTruthy();
    expect(reload).not.toHaveBeenCalled(); // на месте не перезагружаем: ввод на экране цел
    await act(async () => screen.getByText("перейти").click());
    expect(reload).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem("echo-reloaded-for")).toBe(B);
    await act(async () => screen.getByRole("button", { name: "Обновить" }).click());
    expect(reload).toHaveBeenCalledTimes(2); // кнопка работает всегда
  });

  it("новая функция reload на каждой отрисовке: перезагрузки без перехода нет", async () => {
    vi.stubGlobal("fetch", vi.fn(() => reply(B)));
    const st = createVersionState(A);
    const calls: number[] = [];
    const { rerender } = render(
      <MemoryRouter>
        <VersionWatch st={st} reload={() => calls.push(1)} />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("status")).toBeTruthy();
    rerender(
      <MemoryRouter>
        <VersionWatch st={st} reload={() => calls.push(2)} />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(calls).toEqual([]);
  });

  it("та же версия: ни плашки, ни перезагрузки", async () => {
    const f = vi.fn(() => reply(A));
    vi.stubGlobal("fetch", f);
    const reload = vi.fn();
    render(
      <MemoryRouter>
        <Go />
        <VersionWatch st={createVersionState(A)} reload={reload} />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(f).toHaveBeenCalledWith("/version.txt", expect.objectContaining({ cache: "no-store" }));
    await act(async () => screen.getByText("перейти").click());
    expect(screen.queryByRole("status")).toBeNull();
    expect(reload).not.toHaveBeenCalled();
  });

  it("уже перезагружались для этой версии: остается плашка, без цикла", async () => {
    sessionStorage.setItem("echo-reloaded-for", B);
    vi.stubGlobal("fetch", vi.fn(() => reply(B)));
    const reload = vi.fn();
    render(
      <MemoryRouter>
        <Go />
        <VersionWatch st={createVersionState(A)} reload={reload} />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("status")).toBeTruthy();
    await act(async () => screen.getByText("перейти").click());
    expect(reload).not.toHaveBeenCalled();
    expect(screen.getByRole("status")).toBeTruthy();
  });

  it("хранилище закрыто (запрет cookie): ни перехода, ни сбой чанка не перезагружают, плашка видна", async () => {
    const spy = vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => {
      throw new Error("SecurityError");
    });
    try {
      vi.stubGlobal("fetch", vi.fn(() => reply(B)));
      const reload = vi.fn();
      render(
        <MemoryRouter>
          <Go />
          <VersionWatch st={createVersionState(A)} reload={reload} />
        </MemoryRouter>,
      );
      expect(await screen.findByRole("status")).toBeTruthy();
      await act(async () => screen.getByText("перейти").click());
      const ev = new Event("vite:preloadError", { cancelable: true });
      for (let i = 0; i < 3; i++) window.dispatchEvent(ev);
      expect(reload).not.toHaveBeenCalled();
      expect(ev.defaultPrevented).toBe(false); // исходная ошибка загрузки не заглушена
      expect(screen.getByRole("status")).toBeTruthy();
    } finally {
      spy.mockRestore();
    }
  });

  it("сбой чанка: одна перезагрузка, ошибка заглушена только тогда", async () => {
    vi.stubGlobal("fetch", vi.fn(() => reply(A)));
    const reload = vi.fn();
    render(
      <MemoryRouter>
        <VersionWatch st={createVersionState(A)} reload={reload} />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    const first = new Event("vite:preloadError", { cancelable: true });
    window.dispatchEvent(first);
    const second = new Event("vite:preloadError", { cancelable: true });
    window.dispatchEvent(second);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(first.defaultPrevented).toBe(true);
    expect(second.defaultPrevented).toBe(false);
  });

  it("сбой запаса экранов и работа без интернета страницу не перезагружают", async () => {
    vi.stubGlobal("fetch", vi.fn(() => reply(A)));
    const reload = vi.fn();
    render(
      <MemoryRouter>
        <VersionWatch st={createVersionState(A)} reload={reload} />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    const fail = () => {
      const e = new Event("vite:preloadError", { cancelable: true });
      window.dispatchEvent(e);
      return e.defaultPrevented;
    };
    const ahead = vi.spyOn(screenLoad, "onlyAhead").mockReturnValue(true);
    expect(fail()).toBe(false);
    ahead.mockRestore();
    const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    expect(fail()).toBe(false);
    online.mockRestore();
    expect(reload).not.toHaveBeenCalled();
    expect(fail()).toBe(true); // попытка не потрачена
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
