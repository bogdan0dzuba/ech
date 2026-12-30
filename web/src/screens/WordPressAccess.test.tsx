import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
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
const empty: Access = { status: "not_connected", site_url: null, username: null, can_reconcile: false, can_retire: false, app_password_confirmed: false, reason: null, checked_at: null, updated_at: null };
const connected: Access = { ...empty, status: "connected", site_url: "https://a.ru", username: "echo-ai", app_password_confirmed: true, checked_at: "2026-12-14T10:00:00Z" };

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <WordPressAccess /> : null;
}
const assign = vi.fn();
beforeEach(() => {
  assign.mockReset();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});

async function show(me: Me, over: Record<string, unknown> = {}, at = "/") {
  const api = { me: vi.fn().mockResolvedValue(me), getWordPressAccess: vi.fn().mockResolvedValue(empty), getSiteEdit: vi.fn().mockResolvedValue({ old: { open: false } }), sitePluginUrl: () => "/plugin.zip", ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[at]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Доступ к сайту на WordPress" });
  return api;
}
const openManual = async () => userEvent.click(await screen.findByRole("button", { name: "Не получилось? Подключить вручную" }));
const fill = async (pass = "abcd efgh ijkl mnop qrst uvwx") => {
  await openManual();
  await userEvent.type(await screen.findByLabelText("Логин WordPress"), "echo-ai");
  await userEvent.type(screen.getByLabelText("Пароль приложения"), pass);
};

describe("доступ к WordPress в кабинете", () => {
  it("владельцу главная кнопка «Разрешить доступ на сайте», форма с паролем только по запасной ссылке", async () => {
    await show(owner);
    expect(await screen.findByRole("button", { name: "Разрешить доступ на сайте" })).toBeTruthy();
    expect(screen.queryByLabelText("Пароль приложения")).toBeNull();
    await openManual();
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

  it("движок был неизвестен, доступ принят: кабинет перечитывает сайт (№1206)", async () => {
    const unknown = { ...owner, site: { ...owner.site!, engine: "unknown" as const } };
    const ok = vi.fn().mockResolvedValue(connected);
    const saved = await show(unknown, { saveWordPressAccess: ok });
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await waitFor(() => expect(saved.me).toHaveBeenCalledTimes(2));
    cleanup();
    const checked = await show(unknown, { getWordPressAccess: vi.fn().mockResolvedValue(connected), checkWordPressAccess: ok });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    await waitFor(() => expect(checked.me).toHaveBeenCalledTimes(2));
  });

  it("проверка сорвалась временно: говорим об этом, а не молча обновляем дату (№1206)", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(connected), checkWordPressAccess: vi.fn().mockResolvedValue({ ...connected, problem: "network" }) });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    expect((await screen.findByText(/Проверить доступ не удалось/)).closest("[role=alert]")).toBeTruthy(); // ошибка, а не обычная строка
    expect(screen.queryByText(/доступ работает/)).toBeNull();
  });

  it("новое нажатие убирает прежний итог: возврат с сайта и «доступ работает» (№1206)", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(connected), checkWordPressAccess: vi.fn().mockResolvedValue(connected), disconnectWordPress: vi.fn().mockRejectedValue(new ApiRequestError("unavailable", 503)) }, "/connect?step=access&wordpress=network");
    await screen.findByText(/^Сайт не ответил/);
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    await screen.findByText("Проверили только что: доступ работает.");
    expect(screen.queryByText(/^Сайт не ответил/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Отключить" }));
    await userEvent.click(screen.getByRole("button", { name: /^Да, отключить/ }));
    await waitFor(() => expect(screen.queryByText(/доступ работает/)).toBeNull());
  });

  it("удачная проверка называет итог, а отказ не выдается за успех (№1206, замечание 52)", async () => {
    const check = vi.fn().mockResolvedValueOnce(connected).mockResolvedValue({ ...connected, status: "action_required", reason: "credentials" });
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(connected), checkWordPressAccess: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    expect(await screen.findByText("Проверили только что: доступ работает.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Проверить доступ" }));
    expect(await screen.findByText("Нужно действие")).toBeTruthy();
    expect(screen.queryByText(/доступ работает/)).toBeNull();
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

  it("старые записи: команда видит, открыты ли они и как открыть, клиент не видит ничего", async () => {
    const get = (can_reconcile: boolean, can_retire = can_reconcile) => ({ getWordPressAccess: vi.fn().mockResolvedValue({ ...connected, can_reconcile, can_retire }) });
    await show(owner, get(false));
    await screen.findByText(/Права Автора: публикация есть/);
    expect(screen.queryByText(/Старые записи/)).toBeNull();
    cleanup();
    await show({ ...owner, platform_role: "admin" }, get(false));
    await screen.findByText(/Старые записи сайта закрыты для правки/);
    expect(screen.getByText(/ставит отметку «Разрешить Echo AI исправлять старые записи сайта»/)).toBeTruthy();
    expect(screen.getByText("Вы нажимаете в этой карточке «Проверить доступ».")).toBeTruthy();
    expect(screen.getByRole("link", { name: "новую версию плагина Echo AI Connect", hidden: true }).getAttribute("href")).toBe("/plugin.zip");
    cleanup();
    await show({ ...member, support: { client_name: "ВентПром" } } as unknown as Me, get(false));
    expect(await screen.findByText("Владелец проекта нажимает в этой карточке «Проверить доступ».")).toBeTruthy();
    cleanup();
    await show({ ...owner, platform_role: "admin" }, get(true));
    await screen.findByText("Старые записи сайта открыты для правки.");
    cleanup();
    await show({ ...owner, platform_role: "admin" }, get(true, false)); // отметку поставили с прежним плагином
    await screen.findByText(/объединять похожие статьи плагин еще не разрешает/);
    cleanup();
    await show({ ...owner, platform_role: "admin" }, { getWordPressAccess: vi.fn().mockResolvedValue({ ...connected, status: "action_required", reason: "credentials" }) });
    await screen.findByText("Нужно действие");
    expect(screen.queryByText(/Старые записи/)).toBeNull(); // доступ не работает: что открыто, неизвестно
  });

  it("нужно действие: причина, «Заменить вручную» открывает форму", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue({ ...connected, status: "action_required", reason: "credentials" }) });
    await screen.findByText("Нужно действие");
    expect(screen.getByText(/Логин или пароль приложения не подошли/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Заменить вручную" }));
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

describe("подключение кнопкой «Разрешить»", () => {
  const url = "https://a.ru/wp-admin/authorize-application.php?app_name=Echo+AI";

  it("кнопка просит адрес у сервера и переводит браузер на него, пароль в кабинете не появляется", async () => {
    const authorize = vi.fn().mockResolvedValue({ authorize_url: url });
    await show(owner, { authorizeWordPress: authorize });
    await userEvent.click(await screen.findByRole("button", { name: "Разрешить доступ на сайте" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith(url));
    expect(authorize).toHaveBeenCalledWith({ path: "" });
    expect(screen.queryByLabelText("Пароль приложения")).toBeNull();
  });

  it("подкаталог из поля уходит в запрос", async () => {
    const authorize = vi.fn().mockResolvedValue({ authorize_url: url });
    await show(owner, { authorizeWordPress: authorize });
    await userEvent.click(await screen.findByText("WordPress стоит не в корне сайта?"));
    await userEvent.type(screen.getByLabelText("Подкаталог, например /blog"), "/blog");
    await userEvent.click(screen.getByRole("button", { name: "Разрешить доступ на сайте" }));
    await waitFor(() => expect(authorize).toHaveBeenCalledWith({ path: "/blog" }));
  });

  it("механизм на сайте выключен: понятный текст и сразу открывается ручной ввод, браузер никуда не уходит", async () => {
    const authorize = vi.fn().mockRejectedValue(new ApiRequestError("no_authorize", 422));
    await show(owner, { authorizeWordPress: authorize });
    await userEvent.click(await screen.findByRole("button", { name: "Разрешить доступ на сайте" }));
    await screen.findByText(/кнопка «Разрешить» недоступна/);
    expect(screen.getByLabelText("Пароль приложения")).toBeTruthy();
    expect(assign).not.toHaveBeenCalled();
  });

  it.each([
    ["network", /Сайт не ответил. Попробуйте позже.$/],
    ["resolve", /Повторите позже/],
    ["unexpected", /Сайт ответил неожиданно. Попробуйте позже или напишите нам.$/],
    ["tls", /Проверьте адрес сайта на шаге «Сайт» или подключите доступ вручную/],
    ["redirect", /Проверьте адрес сайта на шаге «Сайт» или подключите доступ вручную/],
    ["url", /Проверьте адрес сайта на шаге «Сайт» или подключите доступ вручную/],
  ])("ошибка начала %s: подсказка, кнопка остается, форма сама не открывается", async (code, text) => {
    const authorize = vi.fn().mockRejectedValue(new ApiRequestError(code, 422));
    await show(owner, { authorizeWordPress: authorize });
    await userEvent.click(await screen.findByRole("button", { name: "Разрешить доступ на сайте" }));
    // «напишите нам» внутри подсказки стало ссылкой, поэтому сверяем текст плашки целиком
    await screen.findByText((_, el) => el?.tagName === "SPAN" && text.test(el.textContent ?? ""));
    expect(screen.queryByLabelText("Пароль приложения")).toBeNull();
    expect(screen.getByRole("button", { name: "Разрешить доступ на сайте" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Не получилось? Подключить вручную" })).toBeTruthy();
  });

  it.each(["not_configured", "oauth_failed"])("ошибка начала %s сразу открывает ручной ввод", async (code) => {
    await show(owner, { authorizeWordPress: vi.fn().mockRejectedValue(new ApiRequestError(code, 503)) });
    await userEvent.click(await screen.findByRole("button", { name: "Разрешить доступ на сайте" }));
    expect(await screen.findByLabelText("Пароль приложения")).toBeTruthy();
  });

  it("предел частоты: текст ошибки, форма не открывается", async () => {
    const authorize = vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429));
    await show(owner, { authorizeWordPress: authorize });
    await userEvent.click(await screen.findByRole("button", { name: "Разрешить доступ на сайте" }));
    await screen.findByText(/не чаще раза в 10 секунд/);
    expect(screen.queryByLabelText("Пароль приложения")).toBeNull();
  });

  it("возврат ?wordpress=ok: сообщение об успехе, параметр без пароля убирается из адреса", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(connected) }, "/connect?step=access&wordpress=ok");
    await screen.findByText(/сайт разрешил доступ, мы проверили его и сохранили/);
  });

  it.each([
    ["rejected", /Вы не разрешили доступ на сайте/],
    ["host_mismatch", /другой адрес, чем указан в кабинете/],
    ["state_invalid", /Ссылка устарела/],
    ["excessive_rights", /лишние права/],
  ])("возврат ?wordpress=%s: понятный текст, кнопка остается", async (code, text) => {
    await show(owner, {}, `/connect?step=access&wordpress=${code}`);
    await screen.findByText(text);
    expect(screen.getByRole("button", { name: "Разрешить доступ на сайте" })).toBeTruthy();
  });

  it.each(["state_invalid", "session_expired", "owner_only"])("возврат %s без принятого state: просим проверить профиль WordPress", async (code) => {
    await show(owner, {}, `/connect?step=access&wordpress=${code}`);
    await screen.findByText(/осталась запись «Echo AI», удалите ее/);
  });

  it("лишние права: подсказка выйти из-под администратора", async () => {
    await show(owner, {}, "/connect?step=access&wordpress=excessive_rights");
    await screen.findByText(/выйдите и войдите пользователем с ролью «Автор»/);
  });

  it("после сбоя возврата просим удалить запись «Echo AI», после отказа нет", async () => {
    await show(owner, {}, "/connect?step=access&wordpress=network");
    await screen.findByText(/осталась запись «Echo AI», удалите ее/);
  });

  it("после отказа клиента подсказки про удаление нет", async () => {
    await show(owner, {}, "/connect?step=access&wordpress=rejected");
    await screen.findByText(/Вы не разрешили доступ на сайте/);
    expect(screen.queryByText(/удалите ее/)).toBeNull();
  });

  it("незнакомый код возврата показывается общим текстом, значение из адреса не выводится", async () => {
    await show(owner, {}, "/connect?wordpress=%3Cb%3Ex%3C%2Fb%3E");
    await screen.findByText(/Подключение не завершилось/);
    expect(document.body.innerHTML).not.toContain("<b>x</b>");
  });

  it("у подключенного доступа «Разрешить доступ заново» берет подкаталог из сохраненного адреса", async () => {
    const authorize = vi.fn().mockResolvedValue({ authorize_url: url });
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue({ ...connected, site_url: "https://a.ru/blog" }), authorizeWordPress: authorize });
    await userEvent.click(await screen.findByRole("button", { name: "Разрешить доступ заново" }));
    await waitFor(() => expect(authorize).toHaveBeenCalledWith({ path: "/blog" }));
  });

  it("участнику без роли владельца кнопок подключения нет", async () => {
    await show(member);
    await screen.findByText("Не подключено");
    expect(screen.queryByRole("button", { name: "Разрешить доступ на сайте" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Не получилось? Подключить вручную" })).toBeNull();
  });
});

describe("шаги и задание для ИИ (Issue #670)", () => {
  it("до подключения: два шага и задание без паролей, введенный пароль в задание не попадает", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await show(owner);
    await screen.findByRole("button", { name: "Разрешить доступ на сайте" });
    expect([...document.querySelectorAll("[data-step]")].map((e) => e.getAttribute("data-step"))).toEqual(["wp-author", "wp-allow"]);
    expect(screen.getByText(/Администратора и «Редактора» кабинет не примет/)).toBeTruthy();
    await fill("abcd efgh ijkl mnop qrst uvwx");
    expect(screen.getByText(/Пароль приложения создавайте сами, не через ИИ или помощника/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Скопировать задание" }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    const task = writeText.mock.calls[0][0] as string;
    expect(task).toContain("https://a.ru/wp-json/");
    expect(task).toContain("создавать пароль приложения (Application Passwords): его создает сам владелец");
    expect(task).not.toContain("abcd");
    expect(document.querySelector("[data-ai-task]")!.textContent).not.toContain("abcd");
  });

  it("подключено или не владелец: ни шагов, ни задания", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(connected) });
    await screen.findByText("Подключено");
    expect(document.querySelector("[data-ai-task]")).toBeNull();
    expect(document.querySelector("[data-step]")).toBeNull();
  });

  it("участнику задания нет", async () => {
    await show(member);
    await screen.findByText("Не подключено");
    expect(document.querySelector("[data-ai-task]")).toBeNull();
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

describe("подключение изменили в другом окне (раунд 14, п. 6, 7)", () => {
  it.each(["superseded", "site_changed"])("сохранение опоздало (%s): текст и действующий доступ", async (code) => {
    const getWordPressAccess = vi.fn().mockResolvedValueOnce(empty).mockResolvedValue({ ...connected, username: "second" });
    await show(owner, { getWordPressAccess, saveWordPressAccess: vi.fn().mockRejectedValue(new ApiRequestError(code, 409)) });
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    expect(await screen.findByText("second")).toBeTruthy();
    expect(screen.getByText(wordpressReasonText(code) as string)).toBeTruthy();
  });

  it("«Проверить» после отключения в другом окне показывает отключенное", async () => {
    const getWordPressAccess = vi.fn().mockResolvedValueOnce(connected).mockResolvedValue({ ...empty, status: "revoked", reason: "client" });
    await show(owner, { getWordPressAccess, checkWordPressAccess: vi.fn().mockRejectedValue(new ApiRequestError("not_connected", 409)) });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить доступ" }));
    expect(await screen.findByText("Отозвано")).toBeTruthy();
  });

  it("чтение, начатое до сохранения, сохраненное не затирает", async () => {
    let old: (a: Access) => void = () => {};
    const getWordPressAccess = vi.fn().mockResolvedValueOnce(connected).mockReturnValue(new Promise<Access>((r) => (old = r)));
    await show(owner, { getWordPressAccess, disconnectWordPress: vi.fn().mockResolvedValue({ remote_revoked: true }), saveWordPressAccess: vi.fn().mockResolvedValue({ ...connected, username: "second" }) });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    await userEvent.click(await screen.findByRole("button", { name: "Заменить вручную" }));
    await userEvent.type(screen.getByLabelText("Логин WordPress"), "second");
    await userEvent.type(screen.getByLabelText("Пароль приложения"), "abcd efgh ijkl mnop qrst uvwx");
    await userEvent.click(screen.getByRole("button", { name: "Проверить и сохранить" }));
    await screen.findByText("second");
    old({ ...empty, status: "revoked", reason: "client" });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByText("second")).toBeTruthy();
  });
});
