// «Написать нам» на шагах подключения (Issue #560).
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createHttpApi } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { setActiveProject } from "../api/project";
import { forgetErrors, lastErrorAt, noteError, placeOf } from "../lastError";
import { HelpAsk } from "./HelpAsk";

const me = (over: Partial<Me> = {}): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "ventprom" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
  ...over,
});
function Ready() {
  return useSession().state.status === "ready" ? <><p>готово</p><HelpAsk topic="metrika" place="/connect?step=metrika" /></> : null;
}
async function show(who: Me, sendHelp = vi.fn().mockResolvedValue({ number: 7 })) {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue(who), sendHelp } as unknown as Api}>
      <SessionProvider><MemoryRouter><Ready /></MemoryRouter></SessionProvider>
    </ApiProvider>,
  );
  await screen.findByText("готово");
  return sendHelp;
}
const button = () => screen.queryByRole("button", { name: "Написать нам" });
const field = () => screen.getByLabelText("Что не получается") as HTMLTextAreaElement;

beforeEach(() => {
  setActiveProject("c1");
  window.history.replaceState(null, "", "/connect?step=metrika&guided=1");
});
afterEach(() => {
  vi.useRealTimers();
  forgetErrors();
  window.history.replaceState(null, "", "/");
});

describe("«Написать нам» под шагом", () => {
  it("прикладывает шаг и код последнего отказа, без почты просит контакт", async () => {
    noteError("counter_missing");
    const send = await show(me());
    expect(screen.queryByLabelText("Что не получается")).toBeNull(); // пока не нажали, поля нет
    await userEvent.click(button()!);
    expect(screen.getByText(/Почты в вашем аккаунте нет: допишите, как с вами связаться/)).toBeTruthy();
    await userEvent.type(field(), "Не вижу счетчик");
    await userEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(await screen.findByText("Обращение № 7 получено.")).toBeTruthy();
    expect(document.activeElement?.textContent).toContain("Обращение № 7 получено."); // кнопка исчезла, фокус не потерян
    expect(send).toHaveBeenCalledExactlyOnceWith({ step: "metrika", code: "counter_missing", note: "Не вижу счетчик" });
    await userEvent.click(screen.getByRole("button", { name: "Написать еще" }));
    expect(field().value).toBe("");
  });

  it("пустое не отправляет, при отказе текст и почта остаются", async () => {
    const send = await show(me(), vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429)));
    await userEvent.click(button()!);
    await userEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect(screen.getByRole("alert").textContent).toContain("Напишите в двух словах");
    expect(send).not.toHaveBeenCalled();
    await userEvent.type(field(), "вопрос");
    await userEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect((await screen.findByText(/уже получили от вас несколько обращений/)).textContent).toContain("info@echo-ai.tech");
    expect(field().value).toBe("вопрос");
    expect(screen.getByRole("link", { name: "Написать на info@echo-ai.tech" })).toBeTruthy();
  });

  it("команде и чужому кабинету на просмотр кнопки нет", async () => {
    await show(me({ platform_role: "admin" }));
    expect(button()).toBeNull();
    await show(me({ platform_role: "admin", view_only: true }));
    expect(button()).toBeNull();
  });
});

describe("Последняя ошибка на странице", () => {
  it("своя для шага, живет 10 минут, странное не запоминает", () => {
    vi.useFakeTimers();
    noteError("no_access");
    noteError("Ошибка: token=ya29.x");
    expect(lastErrorAt("/connect?step=metrika")).toBe("no_access");
    expect(lastErrorAt("/connect?step=google")).toBeNull();
    vi.advanceTimersByTime(10 * 60_000 + 1);
    expect(lastErrorAt("/connect?step=metrika")).toBeNull();
    expect(placeOf("/connect", "?step=metrika&code=secret")).toBe("/connect?step=metrika");
    expect(placeOf("/connect", "?step=<b>")).toBe("/connect");
  });

  it("отказ сервера запоминает сам кабинет, отказ самого обращения нет", async () => {
    const reply = (status: number, body: unknown) => vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
    const input = { step: "site", code: null, note: "x" };
    await expect(createHttpApi("https://api.test", reply(503, { error: "blog_down" }) as unknown as typeof fetch).getBlog()).rejects.toThrow();
    await expect(createHttpApi("https://api.test", reply(503, { error: "help_unavailable" }) as unknown as typeof fetch).sendHelp(input)).rejects.toThrow();
    expect(lastErrorAt("/connect?step=metrika")).toBe("blog_down");
    expect(await createHttpApi("https://api.test", reply(201, { number: 5 }) as unknown as typeof fetch).sendHelp(input)).toEqual({ number: 5 });
    await expect(createHttpApi("https://api.test", reply(201, {}) as unknown as typeof fetch).sendHelp(input)).rejects.toThrow();
  });

  it("чужой проект и новый вход прежнюю ошибку не видят, помощь ошибку шага не затирает", () => {
    setActiveProject("a");
    noteError("credentials");
    window.history.replaceState(null, "", "/help");
    noteError("blog_down");
    expect(lastErrorAt("/connect?step=metrika")).toBe("credentials");
    setActiveProject("b");
    expect(lastErrorAt("/connect?step=metrika")).toBeNull();
    setActiveProject("a");
    forgetErrors();
    expect(lastErrorAt("/connect?step=metrika")).toBeNull();
  });

  it.each([
    ["discover", { metrika: { status: "error", error: "token_rejected", items: [] }, webmaster: { status: "ok", items: [] } }, "token_rejected"],
    ["checkWordPressAccess", { status: "connected", problem: "unavailable" }, "unavailable"],
    ["discover", { metrika: { status: "none", items: [] }, webmaster: { status: "none", items: [] } }, null],
  ] as const)("отказ внутри успешного ответа %s запоминается за шагом, с которого спросили", async (method, body, code) => {
    let answer = (_: Response) => {};
    const api = createHttpApi("https://api.test", (() => new Promise<Response>((ok) => (answer = ok))) as unknown as typeof fetch);
    const asked = api[method]();
    window.history.replaceState(null, "", "/connect?step=google"); // не дождался и ушел дальше
    answer(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    await asked;
    expect(lastErrorAt("/connect?step=metrika")).toBe(code);
    expect(lastErrorAt("/connect?step=google")).toBeNull();
  });
});
