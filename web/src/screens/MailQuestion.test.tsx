import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { normalizeMailNotify } from "../api/client";
import { ApiProvider } from "../api/context";
import type { Api, MailNotify, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { MailQuestion } from "./MailQuestion";

const base: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: "ivan@example.ru", yandex_linked: false },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: null,
};
const fresh: MailNotify = { available: true, address: "ivan@example.ru", on: false, reports: true, reports_on: false, asked: false };

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

async function show(me: Me, mail: MailNotify, set = vi.fn()) {
  const api = { me: vi.fn().mockResolvedValue(me), getMailNotify: vi.fn().mockResolvedValue(mail), setMailNotify: set };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready>
            <p>экран</p>
            <MailQuestion />
          </Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByText("экран");
  await Promise.resolve();
  return api;
}
const question = () => screen.queryByText("Присылать на почту, когда нужно ваше действие и когда готов отчет? Отписаться можно в любом письме.");
afterEach(cleanup);

describe("MailQuestion", () => {
  it.each([["Присылать", true], ["Не нужно", false]] as const)("«%s»: один ответ на оба вида писем, вопрос уходит", async (name, yes) => {
    const set = vi.fn().mockResolvedValue({ ...fresh, on: yes, reports_on: yes, asked: true });
    await show(base, fresh, set);
    fireEvent.click(await screen.findByRole("button", { name }));
    await vi.waitFor(() => expect(question()).toBeNull());
    expect(set.mock.calls).toEqual([[{ on: yes, reports_on: yes }]]);
  });

  it("клиент, чей сайт ведет сотрудник, вопрос тоже видит", async () => {
    await show({ ...base, membership_role: "member", decides: true }, fresh);
    expect(await screen.findByRole("button", { name: "Присылать" })).toBeTruthy();
  });

  it("ответ не сохранился: вопрос остается, об этом сказано", async () => {
    await show(base, fresh, vi.fn().mockRejectedValue(new Error("x")));
    fireEvent.click(await screen.findByRole("button", { name: "Присылать" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Не сохранилось");
    expect(question()).toBeTruthy();
  });

  it.each<[string, Partial<MailNotify>]>([
    ["уже отвечал", { asked: true }],
    ["сервер старый и ответа не помнит", { asked: undefined }],
    ["писем об отчете сервер не шлет", { reports: false }],
    ["отправки нет", { available: false }],
  ])("не спрашиваем: %s", async (_, patch) => {
    const api = await show(base, { ...fresh, ...patch });
    await vi.waitFor(() => expect(api.getMailNotify).toHaveBeenCalled());
    await Promise.resolve();
    expect(question()).toBeNull();
  });

  it.each<[string, Me]>([
    ["сотрудник", { ...base, platform_role: "admin" }],
    ["не владелец проекта", { ...base, membership_role: "member" }],
    ["кабинет открыт на просмотр", { ...base, view_only: true }],
    ["режим поддержки", { ...base, support: { expires_at: "2026-12-29T12:00:00Z" } }],
    ["почты входа нет", { ...base, user: { ...base.user, email: null } }],
  ])("не спрашиваем и не запрашиваем: %s", async (_, me) => {
    const api = await show(me, fresh);
    expect(api.getMailNotify).not.toHaveBeenCalled();
    expect(question()).toBeNull();
  });

  it("ответ без поля asked (старый сервер) считаем заданным вопросом", () => {
    expect(normalizeMailNotify({ on: false }).asked).toBe(true);
    expect(normalizeMailNotify({ on: false, asked: false }).asked).toBe(false);
  });
});
