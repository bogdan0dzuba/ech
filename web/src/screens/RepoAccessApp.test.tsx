import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type RepoAccess as Access } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { githubChoosePending, markGithubChoose, takeReturn } from "../connectReturn";
import { APP_AUTO_MERGE_LABEL, APP_AUTO_MERGE_RISKS, APP_AUTO_MERGE_VERSION, APP_CONSENT_LABEL, APP_CONSENT_RISKS, APP_CONSENT_VERSION, APP_DISCONNECT_NOTE, AUTO_MERGE_VERSION, CONSENT_LABEL, CONSENT_VERSION } from "../repoAccess";
import { RepoAccess } from "./RepoAccess";

// Подключение репозитория через приложение Echo AI на GitHub (docs/GITHUB-APP.md): кнопка только если сервер предлагает приложение,
// согласие до ухода на GitHub, у подключенного приложения нет маски и срока токена, выбор репозитория после возврата, честное отключение.

const owner: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: { url: "https://a.ru", engine: "static", metrika_counter_id: null, webmaster_host_id: null },
};
const PAGE = "https://github.com/apps/echo-ai-clients";
const none: Access = { status: "none", reason: null, repo: null, token_mask: null, expires_at: null, checked_at: null, format: null, format_source: null, proposal: null, consent_version: CONSENT_VERSION, consent_current: true, auto_merge: false, auto_merge_outdated: false, auto_merge_version: AUTO_MERGE_VERSION, method: null, app_available: true, app_consent_version: APP_CONSENT_VERSION, app_page: PAGE };
const appRow: Access = { ...none, status: "active", method: "app", repo: "acme/site", checked_at: "2026-12-17T10:00:00Z", consent_version: APP_CONSENT_VERSION, auto_merge_version: APP_AUTO_MERGE_VERSION, format: { dir: "src/content/blog", url: "https://a.ru/blog/{slug}/" } };
const tokenRow: Access = { ...none, status: "active", method: "token", repo: "acme/site", token_mask: "…A1A1", expires_at: "2099-06-01T00:00:00Z" };

const assign = vi.fn();

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <RepoAccess /> : null;
}
async function show(over: Record<string, unknown> = {}, entry = "/connect?step=access", me: Me = owner) {
  const api = { me: vi.fn().mockResolvedValue(me), getRepoAccess: vi.fn().mockResolvedValue(none), getPageEdit: vi.fn().mockRejectedValue(new Error("нет")), detectRepoFormat: vi.fn().mockResolvedValue(none), ...over };
  const view = render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[entry]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Доступ к репозиторию сайта" });
  return { api, view };
}

beforeEach(() => {
  sessionStorage.clear();
  assign.mockReset();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});

describe("кнопка приложения GitHub", () => {
  it("сервер приложение не предлагает: кнопки нет, остается форма с токеном как раньше", async () => {
    await show({ getRepoAccess: vi.fn().mockResolvedValue({ ...none, app_available: false }) });
    expect(await screen.findByLabelText("Токен")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Установить приложение Echo AI в GitHub" })).toBeNull();
    expect(screen.queryByText(/Подключить через GitHub/)).toBeNull();
  });

  it("сервер предлагает: рекомендуем приложение, риски и согласие на виду, токен свернут вторым способом", async () => {
    await show();
    expect(await screen.findByText("Подключить через GitHub (рекомендуем)")).toBeTruthy();
    for (const r of APP_CONSENT_RISKS) expect(screen.getByText(r)).toBeTruthy();
    // решение 849: риски свернуты, но выход статьи до слияния виден над галочкой; подсказка называет организацию и Authorize
    const build = APP_CONSENT_RISKS.find((r) => r.includes("в любую ветку"))!;
    expect(screen.getByText(build).closest("details")).toBeNull();
    // решение 1478: согласие включает выход статей без просмотра, это тоже видно до галочки
    expect(screen.getByText(/^Статьи выходят сами.*без вашего участия/).closest("details")).toBeNull();
    expect(screen.getByText(APP_CONSENT_RISKS[0]).closest("details")).toBeTruthy();
    expect(screen.getByText(/выберите аккаунт или организацию.*«Install» и «Authorize».*ставит ее владелец/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Установить приложение Echo AI в GitHub" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Приложение уже установлено" })).toBeTruthy();
    expect(screen.queryByLabelText("Токен")).toBeNull();
    const more = screen.getByRole("button", { name: "Другой способ: ключ доступа (токен)" });
    expect(more.getAttribute("aria-expanded")).toBe("false");
    await userEvent.click(more);
    expect(await screen.findByLabelText("Токен")).toBeTruthy();
    expect(screen.getByLabelText(CONSENT_LABEL)).toBeTruthy();
  });

  it("без согласия обе кнопки закрыты и запроса нет", async () => {
    const start = vi.fn();
    await show({ startGithubApp: start });
    const install = (await screen.findByRole("button", { name: "Установить приложение Echo AI в GitHub" })) as HTMLButtonElement;
    const authorize = screen.getByRole("button", { name: "Приложение уже установлено" }) as HTMLButtonElement;
    expect(install.disabled).toBe(true);
    expect(authorize.disabled).toBe(true);
    await userEvent.click(install);
    expect(start).not.toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText(APP_CONSENT_LABEL));
    expect(install.disabled).toBe(false);
    expect(authorize.disabled).toBe(false);
  });

  it("установка: версия текста из сборки, режим install, шаг мастера запомнен, переход на адрес сервера", async () => {
    const url = "https://github.com/apps/echo-ai-clients/installations/new?state=s1";
    const start = vi.fn().mockResolvedValue({ url });
    await show({ startGithubApp: start }, "/connect?step=access&guided=1");
    await userEvent.click(await screen.findByLabelText(APP_CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Установить приложение Echo AI в GitHub" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith(url));
    expect(start).toHaveBeenCalledWith("install", APP_CONSENT_VERSION);
    expect(takeReturn("github")).toBe("/connect?step=access&guided=1");
  });

  it("«Приложение уже установлено»: режим authorize", async () => {
    const start = vi.fn().mockResolvedValue({ url: "https://github.com/login/oauth/authorize?x=1" });
    await show({ startGithubApp: start });
    await userEvent.click(await screen.findByLabelText(APP_CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Приложение уже установлено" }));
    await waitFor(() => expect(start).toHaveBeenCalledWith("authorize", APP_CONSENT_VERSION));
    expect(assign).toHaveBeenCalledWith("https://github.com/login/oauth/authorize?x=1");
  });

  it("ошибка начала: понятный текст, перехода нет; 503 не настроено советует токен", async () => {
    const start = vi.fn().mockRejectedValue(new ApiRequestError("not_configured", 503));
    await show({ startGithubApp: start });
    await userEvent.click(await screen.findByLabelText(APP_CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Установить приложение Echo AI в GitHub" }));
    expect(await screen.findByText(/сейчас недоступно. Подключите доступ ключом \(токеном\)/)).toBeTruthy();
    expect(assign).not.toHaveBeenCalled();
  });

  it("страница со старым текстом приложения: согласия и кнопок нет, есть «Обновить страницу»", async () => {
    const start = vi.fn();
    await show({ startGithubApp: start, getRepoAccess: vi.fn().mockResolvedValue({ ...none, app_consent_version: "2099-01-01.1" }) });
    expect(await screen.findByRole("button", { name: "Обновить страницу" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Установить приложение Echo AI в GitHub" })).toBeNull();
    expect(start).not.toHaveBeenCalled();
  });

  it("сервер ответил consent_outdated: согласие снимается, просим обновить страницу", async () => {
    const start = vi.fn().mockRejectedValue(new ApiRequestError("consent_outdated", 409));
    await show({ startGithubApp: start });
    await userEvent.click(await screen.findByLabelText(APP_CONSENT_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Установить приложение Echo AI в GitHub" }));
    expect((await screen.findAllByText(/Текст согласия обновился/)).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: "Обновить страницу" }).length).toBeGreaterThan(0);
    expect(assign).not.toHaveBeenCalled();
  });

  it("участник проекта: кнопок подключения нет", async () => {
    await show({}, "/connect?step=access", { ...owner, membership_role: "member" });
    await screen.findByText("Не подключено");
    expect(screen.queryByRole("button", { name: "Установить приложение Echo AI в GitHub" })).toBeNull();
  });
});

describe("подключено через приложение", () => {
  it("репозиторий и способ, без маски и срока токена, со ссылкой на настройку приложения", async () => {
    await show({ getRepoAccess: vi.fn().mockResolvedValue(appRow) });
    await screen.findByText("Подключено");
    expect(screen.getByText("acme/site")).toBeTruthy();
    expect(screen.getByText("Подключено через приложение GitHub")).toBeTruthy();
    expect(screen.queryByText("Токен")).toBeNull();
    expect(screen.queryByText(/GitHub не сообщил срок токена/)).toBeNull();
    expect(screen.queryByText(/Срок токена/)).toBeNull();
    expect(screen.getByRole("link", { name: "Настроить приложение на GitHub" }).getAttribute("href")).toBe(PAGE);
  });

  it("у доступа по токену маска и срок остаются, ссылки на приложение нет", async () => {
    await show({ getRepoAccess: vi.fn().mockResolvedValue(tokenRow) });
    await screen.findByText("Подключено");
    expect(screen.getByText("…A1A1")).toBeTruthy();
    expect(screen.getByText(/Токен действует до/)).toBeTruthy();
    expect(screen.queryByText("Подключено через приложение GitHub")).toBeNull();
    expect(screen.queryByRole("link", { name: "Настроить приложение на GitHub" })).toBeNull();
  });

  it("причины needs_action приложения: что сделать на GitHub", async () => {
    await show({ getRepoAccess: vi.fn().mockResolvedValue({ ...appRow, status: "needs_action", reason: "app_repo_removed" }) });
    expect(await screen.findByText(/Репозиторий убран из установки приложения/)).toBeTruthy();
    expect(screen.queryByText(/токен/i)).toBeNull();
  });

  it("приложение удалено: форма установки открыта сразу", async () => {
    await show({ getRepoAccess: vi.fn().mockResolvedValue({ ...appRow, status: "needs_action", reason: "app_removed" }) });
    expect(await screen.findByText(/Приложение Echo AI удалено из вашего GitHub/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Установить приложение Echo AI в GitHub" })).toBeTruthy();
  });

  it("автослияние: тексты и версия приложения, а не токена", async () => {
    const on = { ...appRow, auto_merge: true };
    const set = vi.fn().mockResolvedValue(on);
    await show({ getRepoAccess: vi.fn().mockResolvedValue(appRow), setRepoAutoMerge: set });
    await userEvent.click(await screen.findByRole("button", { name: "Включить" }));
    for (const r of APP_AUTO_MERGE_RISKS) expect(screen.getByText(r)).toBeTruthy();
    await userEvent.click(screen.getByLabelText(APP_AUTO_MERGE_LABEL));
    await userEvent.click(screen.getByRole("button", { name: "Включить автоматическое слияние" }));
    expect(set).toHaveBeenCalledWith(true, APP_AUTO_MERGE_VERSION);
    await screen.findByText(/Включено: мы сами сливаем/);
  });

  it("повторное согласие: тексты приложения и версия приложения, переустановка не нужна", async () => {
    const again = vi.fn().mockResolvedValue(appRow);
    await show({ getRepoAccess: vi.fn().mockResolvedValue({ ...appRow, consent_current: false }), reconfirmRepoConsent: again });
    await screen.findByText(/Заново устанавливать приложение не нужно/);
    await userEvent.click(screen.getByLabelText(APP_CONSENT_LABEL));
    await userEvent.click(screen.getAllByRole("button", { name: "Подтвердить новый текст" })[0]);
    expect(again).toHaveBeenCalledWith(APP_CONSENT_VERSION);
    await screen.findByText("Новый текст согласия подтвержден.");
  });

  it("отключение: предупреждение про GitHub, итог честно говорит, что отзывать у нас нечего", async () => {
    const disconnect = vi.fn().mockResolvedValue({ remote_revoked: false, method: "app", app_page: PAGE });
    const get = vi.fn().mockResolvedValueOnce(appRow).mockResolvedValue({ ...none, reason: "client" });
    await show({ getRepoAccess: get, disconnectRepoAccess: disconnect });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить" }));
    expect(screen.getByText(/отзывать нечего/)).toBeTruthy();
    expect(screen.getByText(new RegExp(APP_DISCONNECT_NOTE.slice(0, 40)))).toBeTruthy();
    expect(disconnect).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    expect(await screen.findByText(/Привязку мы стерли у себя/)).toBeTruthy();
    expect(screen.queryByText(/GitHub принял запрос на отзыв/)).toBeNull();
    expect(screen.getByRole("link", { name: "Открыть страницу приложения на GitHub" }).getAttribute("href")).toBe(PAGE);
    expect(await screen.findByText("Не подключено")).toBeTruthy();
  });

  it("можно сменить репозиторий: открывается установка, отмена закрывает", async () => {
    await show({ getRepoAccess: vi.fn().mockResolvedValue(appRow) });
    await userEvent.click(await screen.findByRole("button", { name: "Сменить репозиторий или способ" }));
    expect(screen.getByRole("button", { name: "Установить приложение Echo AI в GitHub" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(screen.queryByRole("button", { name: "Установить приложение Echo AI в GitHub" })).toBeNull();
  });
});

describe("выбор репозитория после возврата с GitHub", () => {
  const items = [
    { installation_id: 7, repository_id: 70, repo: "acme/site", account: "acme" },
    { installation_id: 7, repository_id: 71, repo: "acme/docs", account: "acme" },
  ];

  it("?connected=github&choose=1: список, выбор радиокнопкой, «Подключить выбранный» вызывает choose и подключает", async () => {
    const choose = vi.fn().mockResolvedValue({ ...appRow, status: "no_format", format: null });
    const choices = vi.fn().mockResolvedValue({ items, more: false, wholeAccount: false });
    markGithubChoose();
    const detect = vi.fn().mockResolvedValue({ ...appRow, status: "no_format", format: null });
    await show({ getGithubAppChoices: choices, chooseGithubAppRepo: choose, detectRepoFormat: detect }, "/connect?step=access&connected=github&choose=1");
    const box = await screen.findByText("Выберите репозиторий сайта");
    expect(box).toBeTruthy();
    const go = (await screen.findByRole("button", { name: "Подключить выбранный" })) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    await userEvent.click(screen.getByRole("radio", { name: /acme\/docs/ }));
    expect(go.disabled).toBe(false);
    await userEvent.click(screen.getByRole("radio", { name: /acme\/site/ }));
    await userEvent.click(go);
    await waitFor(() => expect(choose).toHaveBeenCalledWith(7, 70));
    expect(await screen.findByText("Репозиторий подключен через приложение GitHub.")).toBeTruthy();
    expect(screen.getByText("Подключено через приложение GitHub")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подключить выбранный" })).toBeNull();
    expect(githubChoosePending()).toBe(false);
  });

  it("репозиторий с адресом сайта помечен, у остальных пометки нет (№1206, замечание 42)", async () => {
    markGithubChoose();
    await show({ getGithubAppChoices: vi.fn().mockResolvedValue({ items: [{ ...items[0], names_site: true }, items[1]], more: false, wholeAccount: false }) });
    expect(await screen.findByRole("radio", { name: /acme\/site.*указан адрес этого сайта/ })).toBeTruthy();
    expect(screen.queryByRole("radio", { name: /acme\/docs.*указан адрес/ })).toBeNull();
  });

  it("отметка вкладки открывает выбор и без параметров в адресе (адрес уже очищен)", async () => {
    markGithubChoose();
    await show({ getGithubAppChoices: vi.fn().mockResolvedValue({ items, more: false, wholeAccount: false }) });
    expect(await screen.findByRole("radio", { name: /acme\/site/ })).toBeTruthy();
  });

  it("неполный список и доступ ко всем репозиториям: обе подсказки про «Only select repositories»", async () => {
    markGithubChoose();
    await show({ getGithubAppChoices: vi.fn().mockResolvedValue({ items, more: true, wholeAccount: true }) });
    await screen.findByRole("radio", { name: /acme\/site/ });
    expect(document.querySelector("[data-whole-account]")?.textContent).toMatch(/All repositories.*Only select repositories/);
    expect(document.querySelector("[data-more]")?.textContent).toMatch(/Показаны не все/);
  });

  it("охрана убрала репозитории аккаунта Echo AI: сказано, что показаны не все; иначе строки нет", async () => {
    // список обрезан: нужный мог не поместиться, остается один совет
    for (const [hidden, more, want, wholeAccount] of [[true, false, true, false], [true, false, true, true], [false, false, false, false], [true, true, false, false]]) {
      markGithubChoose();
      await show({ getGithubAppChoices: vi.fn().mockResolvedValue({ items, more, wholeAccount, hidden }) });
      await screen.findByRole("radio", { name: /acme\/site/ });
      expect(/подключить нельзя.*ничего не выбирайте/.test(document.querySelector("[data-hidden]")?.textContent ?? "")).toBe(want);
      expect(Boolean(document.querySelector("[data-more]"))).toBe(more);
      cleanup();
    }
  });

  it("полный список без доступа ко всему аккаунту: подсказок нет", async () => {
    markGithubChoose();
    await show({ getGithubAppChoices: vi.fn().mockResolvedValue({ items, more: false, wholeAccount: false }) });
    await screen.findByRole("radio", { name: /acme\/site/ });
    expect(document.querySelector("[data-whole-account]")).toBeNull();
    expect(document.querySelector("[data-more]")).toBeNull();
  });

  it("без параметров и отметки выбора нет и список не запрашивается", async () => {
    const choices = vi.fn();
    await show({ getGithubAppChoices: choices });
    await screen.findByRole("button", { name: "Установить приложение Echo AI в GitHub" });
    expect(choices).not.toHaveBeenCalled();
    expect(screen.queryByText("Выберите репозиторий сайта")).toBeNull();
  });

  it("список устарел (404 no_choice): понятный текст, закрыть можно, отметка снимается", async () => {
    markGithubChoose();
    await show({ getGithubAppChoices: vi.fn().mockRejectedValue(new ApiRequestError("no_choice", 404)) });
    expect(await screen.findByText(/Список репозиториев устарел/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Закрыть" }));
    expect(githubChoosePending()).toBe(false);
    expect(screen.queryByText("Выберите репозиторий сайта")).toBeNull();
    expect(screen.getByRole("button", { name: "Установить приложение Echo AI в GitHub" })).toBeTruthy();
  });

  it("ошибка выбора: текст на экране, выбор остается", async () => {
    const choose = vi.fn().mockRejectedValue(new ApiRequestError("repo_not_found", 422));
    markGithubChoose();
    await show({ getGithubAppChoices: vi.fn().mockResolvedValue({ items, more: false, wholeAccount: false }), chooseGithubAppRepo: choose });
    await userEvent.click(await screen.findByRole("radio", { name: /acme\/site/ }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить выбранный" }));
    const chooser = document.querySelector("[data-repo-chooser]") as HTMLElement;
    expect(await within(chooser).findByText(/GitHub не показывает приложению такой репозиторий/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить выбранный" })).toBeTruthy();
  });

  it.each(["superseded", "site_changed"])("выбор опоздал (%s): список закрыт, состояние перечитано", async (code) => {
    markGithubChoose();
    const getRepoAccess = vi.fn().mockResolvedValue({ ...appRow, repo: "acme/new" });
    await show({ getRepoAccess, getGithubAppChoices: vi.fn().mockResolvedValue({ items, more: false, wholeAccount: false }), chooseGithubAppRepo: vi.fn().mockRejectedValue(new ApiRequestError(code, 409)) });
    await userEvent.click(await screen.findByRole("radio", { name: /acme\/site/ }));
    const before = getRepoAccess.mock.calls.length;
    await userEvent.click(screen.getByRole("button", { name: "Подключить выбранный" }));
    const chooser = document.querySelector("[data-repo-chooser]") as HTMLElement;
    expect(await within(chooser).findByText(code === "superseded" ? /Это подключение не сохранено/ : /Адрес сайта в кабинете изменился/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подключить выбранный" })).toBeNull();
    await waitFor(() => expect(getRepoAccess.mock.calls.length).toBe(before + 1));
  });
});
