import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type WordPressAccess as Access } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { wordpressErrorText, wordpressReasonText } from "../errors";
import { WordPressAccess } from "./WordPressAccess";

const owner: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: { url: "https://a.ru", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null },
};
const member: Me = { ...owner, membership_role: "member" };
const empty: Access = { status: "not_connected", site_url: null, username: null, can_reconcile: false, app_password_confirmed: false, reason: null, checked_at: null, updated_at: null };
const connected: Access = { ...empty, status: "connected", site_url: "https://a.ru", username: "echo-ai", app_password_confirmed: true, checked_at: "2026-12-14T10:00:00Z" };

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <WordPressAccess /> : null;
}
async function show(me: Me, over: Record<string, unknown> = {}) {
  const api = { me: vi.fn().mockResolvedValue(me), getWordPressAccess: vi.fn().mockResolvedValue(empty), ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Доступ к сайту на WordPress" });
  return api;
}
const fill = async (pass = "abcd efgh ijkl mnop qrst uvwx") => {
  await userEvent.type(await screen.findByLabelText("Логин WordPress"), "echo-ai");
  await userEvent.type(screen.getByLabelText("Пароль приложения"), pass);
};

describe("доступ к WordPress в кабинете", () => {
  it("владельцу видна форма, поле пароля скрытое и без автозаполнения", async () => {
    await show(owner);
    const p = (await screen.findByLabelText("Пароль приложения")) as HTMLInputElement;
    expect(p.type).toBe("password");
    expect(p.autocomplete).toBe("off");
    expect(screen.getByRole("button", { name: "Проверить и сохранить" })).toBeTruthy();
  });

  it("участнику без роли владельца формы и кнопок нет", async () => {
    await show(member, { getWordPressAccess: vi.fn().mockResolvedValue(connected) });
    await screen.findByText("Подключено");
    expect(screen.queryByLabelText("Пароль приложения")).toBeNull();
    expect(screen.queryByRole("button", { name: "Отключить" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Проверить доступ" })).toBeNull();
  });

  it("успешное сохранение показывает «Подключено», пароль стерт и нигде не сохранен", async () => {
    const save = vi.fn().mockResolvedValue({ ...connected, can_reconcile: false });
    await show(owner, { saveWordPressAccess: save });
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await screen.findByText("Подключено");
    expect(save).toHaveBeenCalledWith({ username: "echo-ai", app_password: "abcd efgh ijkl mnop qrst uvwx", path: "" });
    expect(screen.queryByLabelText("Пароль приложения")).toBeNull();
    expect(screen.getByText(/Права Автора: публикация есть/)).toBeTruthy();
    expect(JSON.stringify({ ...localStorage })).not.toContain("abcd");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("abcd");
    expect(window.location.href).not.toContain("abcd");
  });

  it("ошибка 422 показывает текст, а поле пароля после отправки пустое", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("excessive_rights", 422));
    await show(owner, { saveWordPressAccess: save });
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await screen.findByText(/лишние права/);
    expect((screen.getByLabelText("Пароль приложения") as HTMLInputElement).value).toBe("");
  });

  it("подключено с правом сверки: пометка про автоматическую сверку", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue({ ...connected, can_reconcile: true }) });
    await screen.findByText("Права на сверку чужих записей есть: после сбоя связи сверка идет автоматически.");
  });

  it("нужно действие: причина, «Заменить пароль» открывает форму", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue({ ...connected, status: "action_required", reason: "credentials" }) });
    await screen.findByText("Нужно действие");
    expect(screen.getByText(/Логин или пароль приложения не подошли/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Заменить пароль" }));
    expect(screen.getByLabelText("Пароль приложения")).toBeTruthy();
  });

  it("отключение: подтверждение в интерфейсе и текст по remote_revoked", async () => {
    for (const [remote, text] of [
      [true, /Пароль приложения удален на сайте и у нас/],
      [false, /Отзовите пароль приложения в профиле пользователя WordPress/],
    ] as const) {
      const get = vi.fn().mockResolvedValueOnce(connected).mockResolvedValue({ ...empty, status: "revoked", reason: "client" });
      const disconnect = vi.fn().mockResolvedValue({ remote_revoked: remote });
      const { unmount } = (await (async () => {
        await show(owner, { getWordPressAccess: get, disconnectWordPress: disconnect });
        return { unmount: () => undefined };
      })());
      await userEvent.click(await screen.findByRole("button", { name: "Отключить" }));
      expect(disconnect).not.toHaveBeenCalled();
      await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
      await waitFor(() => expect(disconnect).toHaveBeenCalledTimes(1));
      await screen.findByText(text);
      unmount();
      document.body.innerHTML = "";
    }
  });
});

describe("тексты ошибок WordPress", () => {
  it("у кодов есть русский текст, незнакомый код показывается как есть", () => {
    expect(wordpressErrorText(new ApiRequestError("rate_limited", 429))).toMatch(/раза в 10 секунд/);
    expect(wordpressErrorText(new ApiRequestError("tls", 502))).toMatch(/Сертификат/);
    expect(wordpressReasonText("client")).toBe("Доступ отключен вами.");
    expect(wordpressReasonText(null)).toBeNull();
    expect(wordpressReasonText("zzz")).toContain("zzz");
    expect(wordpressErrorText(new ApiRequestError("owner_only", 403))).toMatch(/владелец/);
  });
});
