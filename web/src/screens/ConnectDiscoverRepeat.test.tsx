// Повторное открытие шагов «Метрика» и «Вебмастер»: найденное не пропадает за сбой 429 (Issue #576, найдено в E2E #558).
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { Api, DiscoverResponse, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { putDiscover } from "../discoverCache";
import Connect from "./Connect";

const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null as string | null, webmaster_host_id: null as string | null, gsc_site_url: null, ga4_property_id: null };
const me: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: "2026-12-16T07:00:00Z" }],
  site,
};
const found: DiscoverResponse = {
  metrika: { status: "ok", items: [{ id: "111", name: "Сайт ВентПром", site: "ventprom.example", suggested: true, fits: true, in_other_project: null, selected: false }] },
  webmaster: { status: "ok", items: [{ id: "https:ventprom.example:443", url: "https://ventprom.example", verified: true, suggested: true, fits: true, selected: false }] },
};
const failedMetrika: DiscoverResponse = { metrika: { status: "error", error: "unavailable", items: [] }, webmaster: found.webmaster };

let reload: () => Promise<unknown>;
function Ready() {
  const { state, refresh } = useSession();
  reload = refresh;
  if (state.status !== "ready") return null;
  return <Connect />;
}
function Reopen({ path }: { path: string }) {
  const [k, setK] = useState(0);
  return (
    <>
      <button onClick={() => setK((v) => v + 1)}>открыть шаг заново</button>
      <MemoryRouter key={k} initialEntries={[path]}>
        <Ready />
      </MemoryRouter>
    </>
  );
}
async function show(path: string, discover: ReturnType<typeof vi.fn>, session = vi.fn().mockResolvedValue(me)) {
  const api = {
    me: session,
    getProbe: vi.fn().mockResolvedValue(null),
    discover,
    saveSite: vi.fn().mockResolvedValue(site),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getBlog: vi.fn().mockResolvedValue({ state: "none", host: null }),
    webmasterStatus: vi.fn().mockResolvedValue(null),
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <Reopen path={path} />
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("button", { name: "открыть шаг заново" });
  return api;
}
const limited = () => new ApiRequestError("rate_limited", 429);

describe("список Яндекса опроверг права на выбранный сайт (№1206)", () => {
  const chosen = (webmaster_rights: "ok" | "needs_confirm" | null): Me => ({ ...me, site: { ...site, webmaster_host_id: "https:ventprom.example:443", webmaster_rights } as Me["site"] });
  const list = (verified: boolean): DiscoverResponse => ({ ...found, webmaster: { status: "ok", items: [{ ...found.webmaster.items[0], verified, selected: true }] } });

  it.each(["ok", null] as const)("было %s: перечитываем проект один раз, даже если ответ прежний", async (rights) => {
    const session = vi.fn().mockResolvedValue(chosen(rights));
    await show("/connect?step=webmaster&guided=1", vi.fn().mockResolvedValue(list(false)), session);
    await waitFor(() => expect(session).toHaveBeenCalledTimes(2));
    await new Promise((r) => setTimeout(r, 50));
    expect(session).toHaveBeenCalledTimes(2);
  });

  it.each([["ok", true], ["needs_confirm", false]] as const)("права %s, в списке подтвержден: %s, лишнего запроса нет", async (rights, verified) => {
    const session = vi.fn().mockResolvedValue(chosen(rights));
    const discover = vi.fn().mockResolvedValue(list(verified));
    await show("/connect?step=webmaster&guided=1", discover, session);
    await waitFor(() => expect(discover).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 50));
    expect(session).toHaveBeenCalledTimes(1);
  });
});

describe("повторное открытие шага подключения", () => {
  it.each([
    ["metrika", /Сайт ВентПром/],
    ["webmaster", /ventprom\.example/],
  ])("шаг %s сразу после поиска: найденное показано без нового запроса, без 429", async (step, name) => {
    const discover = vi.fn().mockResolvedValueOnce(found).mockRejectedValue(limited());
    await show(`/connect?step=${step}`, discover);
    await screen.findByRole("radio", { name });
    await userEvent.click(screen.getByRole("button", { name: "открыть шаг заново" }));
    await screen.findByRole("radio", { name });
    expect(screen.queryByText(/Не удалось найти/)).toBeNull();
    expect(screen.queryByText(/Поиск уже запускали/)).toBeNull();
    expect(discover).toHaveBeenCalledTimes(1);
  });

  it("сайт сменился, пока мастер открыт: прежний список и поздний ответ не показаны, ищем заново", async () => {
    let late!: (v: DiscoverResponse) => void;
    const other: DiscoverResponse = { metrika: { status: "ok", items: [{ id: "333", name: "Второй сайт", site: "second.example", suggested: true, fits: true, in_other_project: null, selected: false }] }, webmaster: found.webmaster };
    const discover = vi.fn().mockResolvedValueOnce(found).mockResolvedValueOnce(other).mockImplementationOnce(() => new Promise((r) => (late = r))).mockResolvedValue(found);
    const api = await show("/connect?step=metrika", discover);
    await screen.findByRole("radio", { name: /Сайт ВентПром/ });
    const move = async (url: string) => {
      api.me.mockResolvedValue({ ...me, site: { ...site, url } });
      await act(async () => void (await reload()));
    };
    await move("https://second.example");
    await screen.findByRole("radio", { name: /Второй сайт/ });
    expect(screen.queryByRole("radio", { name: /Сайт ВентПром/ })).toBeNull();
    expect(discover).toHaveBeenCalledTimes(2);
    await move("https://third.example"); // ответ для третьего сайта задержался
    expect(screen.queryByRole("radio", { name: /Второй сайт/ })).toBeNull();
    await move("https://fourth.example");
    await screen.findByRole("radio", { name: /Сайт ВентПром/ });
    await act(async () => late(other));
    expect(screen.queryByRole("radio", { name: /Второй сайт/ })).toBeNull();
  });

  it("прошло больше 15 секунд и сервер ответил 429: прежний список с пояснением, а не «Не удалось найти»", async () => {
    const discover = vi.fn().mockResolvedValueOnce(found).mockRejectedValueOnce(limited());
    await show("/connect?step=metrika", discover);
    await screen.findByRole("radio", { name: /Сайт ВентПром/ });
    const real = Date.now();
    const spy = vi.spyOn(Date, "now").mockReturnValue(real + 20_000);
    try {
      await userEvent.click(screen.getByRole("button", { name: "открыть шаг заново" }));
      await screen.findByText(/Показываем результат прошлого поиска/);
      expect(screen.getByRole("radio", { name: /Сайт ВентПром/ })).toBeTruthy();
      expect(screen.queryByText(/Не удалось найти/)).toBeNull();
      expect(discover).toHaveBeenCalledTimes(2);
    } finally {
      spy.mockRestore();
    }
  });

  it("явное «Повторить поиск» идет на сервер даже сразу после поиска, а 429 при нем объяснен подсказкой", async () => {
    const discover = vi.fn().mockResolvedValueOnce(failedMetrika).mockRejectedValueOnce(limited());
    await show("/connect?step=metrika", discover);
    await userEvent.click(await screen.findByRole("button", { name: "Повторить поиск" }));
    await screen.findByText(/Показываем результат прошлого поиска. Новый можно запустить через 15 секунд/);
    expect(discover).toHaveBeenCalledTimes(2);
  });

  it("раньше ничего не находили и сервер ответил 429: сбой с понятным текстом, как и было", async () => {
    // Issue #578: сначала один автоповтор через 16 секунд, и только повторный отказ показывается как сбой
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const discover = vi.fn().mockRejectedValue(limited());
      await show("/connect?step=metrika", discover);
      await waitFor(() => expect(discover).toHaveBeenCalledTimes(1));
      expect(screen.queryByText("Не удалось найти счетчики")).toBeNull();
      await vi.advanceTimersByTimeAsync(16500);
      await screen.findByText("Не удалось найти счетчики");
      expect(screen.getByText(/Поиск уже запускали пару секунд назад/)).toBeTruthy();
      expect(discover).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("после смены аккаунта ответ прежнего аккаунта не показываем даже при 429: ключ кэша другой, ждем автоповтор (Issue #578)", async () => {
    putDiscover("yandex", "c|2026-12-15T07:00:00Z|https://ventprom.example", found); // прежнее подключение
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const discover = vi.fn().mockRejectedValueOnce(limited()).mockResolvedValue({ ...found, metrika: { status: "none", items: [] } });
      await show("/connect?step=metrika", discover);
      await waitFor(() => expect(discover).toHaveBeenCalledTimes(1));
      expect(screen.queryByRole("radio", { name: /Сайт ВентПром/ })).toBeNull();
      expect(screen.queryByText(/Показываем результат прошлого поиска/)).toBeNull();
      await vi.advanceTimersByTimeAsync(16500);
      await waitFor(() => expect(discover).toHaveBeenCalledTimes(2));
      expect(screen.queryByRole("radio", { name: /Сайт ВентПром/ })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("обновление страницы: ответ берется из вкладки, а не из памяти страницы", async () => {
    const discover = vi.fn().mockResolvedValueOnce(found).mockRejectedValue(limited());
    await show("/connect?step=metrika", discover);
    await screen.findByRole("radio", { name: /Сайт ВентПром/ });
    const saved = Object.entries(sessionStorage).filter(([k]) => k.startsWith("echo.discover:"));
    expect(saved).toHaveLength(1);
    expect(saved[0][0]).toContain("c|2026-12-16T07:00:00Z|https://ventprom.example");
    expect(saved[0][1]).not.toMatch(/token|secret/i);
  });
});
