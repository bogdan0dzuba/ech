// Порядок ответов /api/me во вкладке (Issue #623, приемка PR 1261): действует последний выбор человека, поздний ответ
// прежнего чтения его не меняет; после срока поддержки вкладка перечитывает /api/me, пока сервер не подтвердит конец.
import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { emitProjectChanged } from "../api/events";
import { activeProject, setActiveProject, setTabView } from "../api/project";
import type { Api, Me } from "../api/types";
import { SessionProvider, useSession } from "./session";

const me = (id: string, supportUntil: string | null = null) =>
  ({
    user: { id: "u1", display_name: "Иван" },
    client: { id, name: id, slug: id },
    projects: [],
    platform_role: "super_admin",
    admin_sections: [],
    admin_mfa: "off",
    membership_role: "owner",
    support: supportUntil ? { expires_at: supportUntil } : null,
    connections: [],
    site: null,
  }) as unknown as Me;

/** Ответ, который приходит, когда тест его отпустит. */
function gate() {
  let open: () => void = () => {};
  const wait = new Promise<void>((r) => (open = r));
  return { wait, open: () => open() };
}

let session: ReturnType<typeof useSession>;
function Probe() {
  session = useSession();
  const { state } = session;
  return <p data-testid="at">{state.status === "ready" ? `${state.me.client.id}${state.me.support ? ":support" : ""}` : state.status}</p>;
}
const at = () => screen.getByTestId("at").textContent;
const show = (api: Partial<Record<keyof Api, unknown>>) =>
  render(
    <ApiProvider api={{ selectProject: async () => undefined, logout: async () => undefined, logoutBrowser: async () => undefined, ...api } as unknown as Api}>
      <SessionProvider>
        <Probe />
      </SessionProvider>
    </ApiProvider>,
  );
/** Проект запроса, как его посчитал бы сервер: явный, иначе проект вкладки, иначе A. */
const asked = (project?: string) => project ?? activeProject() ?? "A";

beforeEach(() => {
  sessionStorage.clear();
  setActiveProject(null);
  setTabView(null);
});
afterEach(() => {
  vi.useRealTimers();
});

describe("переключение сайта и другие чтения /api/me", () => {
  it.each([true, false])("отмена по времени не трогает сайт, который человек выбрал сам (новый выбор: %s)", async (newer) => {
    const late = gate();
    const select = vi.fn(async (id: string) => (id === "A" ? undefined : late.wait));
    show({ me: async (project?: string) => me(asked(project)), selectProject: select });
    await waitFor(() => expect(at()).toBe("A"));
    const giveUp = new AbortController();
    let sw: Promise<unknown> = Promise.resolve();
    act(() => void (sw = session.switchProject("B", giveUp.signal)));
    let own: Promise<unknown> = Promise.resolve();
    if (newer) act(() => void (own = session.switchProject("C")));
    act(() => giveUp.abort());
    await act(async () => {
      late.open();
      expect(await sw).toBe(false);
      await own;
    });
    const kept = newer ? "C" : "A";
    expect(at()).toBe(kept);
    expect(activeProject()).toBe(kept);
    expect(select.mock.lastCall).toEqual([kept]);
  });

  it("refresh() экрана прежнего сайта, начатый во время переключения, не отменяет выбор", async () => {
    const late = gate();
    let first = true;
    const read = vi.fn(async (project?: string) => {
      const id = asked(project);
      if (!first) await late.wait;
      first = false;
      return me(id);
    });
    show({ me: read });
    await waitFor(() => expect(at()).toBe("A"));
    let both: Promise<unknown> = Promise.resolve();
    act(() => void (both = session.switchProject("B")));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    act(() => void (both = Promise.all([both, session.refresh()]))); // экран A сохранил правку и перечитывает /api/me
    await act(async () => {
      late.open();
      await both;
    });
    expect([at(), activeProject()]).toEqual(["B", "B"]);
  });

  it("сигнал «не тот проект» во время переключения не возвращает прежний сайт ни до, ни после его ответа", async () => {
    const slowA = gate();
    const slowB = gate();
    let first = true;
    const read = vi.fn(async (project?: string) => {
      const id = asked(project);
      if (id === "B") await slowB.wait;
      else if (!first) await slowA.wait;
      first = false;
      return me(id);
    });
    show({ me: read });
    await waitFor(() => expect(at()).toBe("A"));
    let sw: Promise<unknown> = Promise.resolve();
    act(() => void (sw = session.switchProject("B")));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    act(() => emitProjectChanged());
    await waitFor(() => expect(read).toHaveBeenCalledTimes(3));
    await act(async () => {
      slowB.open();
      await sw;
    });
    await act(async () => slowA.open());
    expect([at(), activeProject()]).toEqual(["B", "B"]);
  });

  it.each(["logout", "logoutBrowser"] as const)("выход (%s) во время переключения: поздний ответ не возвращает кабинет", async (how) => {
    const slow = gate();
    show({
      me: async (project?: string) => {
        const id = asked(project);
        if (id === "B") await slow.wait;
        return me(id);
      },
    });
    await waitFor(() => expect(at()).toBe("A"));
    let sw: Promise<unknown> = Promise.resolve();
    act(() => void (sw = session.switchProject("B")));
    await act(async () => session[how]());
    await act(async () => {
      slow.open();
      await sw;
    });
    expect(at()).toBe("anon");
  });

  it("сигнал во время чтения, ушедшего до начала поддержки, дает еще одно чтение", async () => {
    const slow = gate();
    let calls = 0;
    let support = false;
    show({
      me: async () => {
        calls += 1;
        const answer = support ? me("X", new Date(Date.now() + 1e6).toISOString()) : me("A");
        if (calls === 2) await slow.wait;
        return answer;
      },
    });
    await waitFor(() => expect(at()).toBe("A"));
    act(() => emitProjectChanged());
    support = true;
    act(() => emitProjectChanged());
    await act(async () => slow.open());
    await waitFor(() => expect(at()).toBe("X:support"));
    expect(calls).toBe(3);
  });
});

describe("конец поддержки по сроку", () => {
  const MIN = 60_000;
  it.each([
    ["часы компьютера спешат на 5 с", (d: number) => (d < MIN + 5_000 ? "support" : "own")],
    ["в момент срока нет сети", (d: number) => (d < MIN ? "support" : d < MIN + 10_000 ? "network" : "own")],
  ])("%s: вкладка все же уходит из кабинета клиента и больше не опрашивает сервер", async (_name, server) => {
    vi.useFakeTimers();
    const start = Date.now();
    const until = new Date(start + MIN).toISOString();
    const read = vi.fn(async () => {
      const answer = server(Date.now() - start);
      if (answer === "network") throw new Error("network");
      return answer === "support" ? me("X", until) : me("A");
    });
    show({ me: read });
    await act(async () => vi.advanceTimersByTimeAsync(10));
    expect(at()).toBe("X:support");
    await act(async () => vi.advanceTimersByTimeAsync(MIN - 1_000));
    expect(read).toHaveBeenCalledTimes(1); // до срока лишних запросов нет
    await act(async () => vi.advanceTimersByTimeAsync(20_000));
    expect(at()).toBe("A");
    const calls = read.mock.calls.length;
    await act(async () => vi.advanceTimersByTimeAsync(10 * MIN));
    expect(read).toHaveBeenCalledTimes(calls);
  });
});
