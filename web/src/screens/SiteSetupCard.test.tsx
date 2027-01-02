import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createHttpApi, normalizeSiteSetup } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type SiteSetup } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { codeSteps, pluginValues, developerTask, needText, onSetupChanged, setupChanged, snippet, startActions } from "../siteSetup";
import { SiteSetupCard } from "./SiteSetupCard";

const ACTIONS = [
  { code: "counter_create", text: "Создать счетчик в вашем аккаунте.", separate: false },
  { code: "webmaster_add", text: "Добавить сайт в Вебмастер.", separate: false },
  { code: "counter_new", text: "Создать новый счетчик поверх чужого.", separate: true },
];
const setup = (over: Partial<SiteSetup> = {}): SiteSetup => ({
  site: "https://shop.example",
  host: "shop.example",
  status: "off",
  busy: false,
  held: false,
  yandex: true,
  channel: "tilda",
  consent: null,
  offer: { version: "v1", actions: ACTIONS },
  steps: { counter: false, webmaster: false, code: false, data: false },
  needs: [],
  values: { counter_id: null, counter_code: null, verification_code: null, verification_tag: null, google_tag: null },
  checked_at: null,
  next_at: null,
  deadline_at: null,
  journal: [],
  ...over,
});
const consent = { at: "2026-12-21T10:00:00Z", version: "v1", actions: ["counter_create", "webmaster_add"], source: "owner" };
const active = (over: Partial<SiteSetup> = {}) => setup({ status: "active", consent, ...over });
const pair222 = () => active({ needs: [need("choose_counter", { counters: [{ id: "111", name: "", site: "" }, { id: "222", name: "", site: "" }] })] });
const need = (code: string, over: Record<string, unknown> = {}) => ({ code, reason: null, counters: [], url: null, connected: false, link: false, ...over });
const values = { counter_id: "98765432", counter_code: "<script>счетчик 98765432</script>", verification_code: "abc", verification_tag: '<meta name="yandex-verification" content="abc" />', google_tag: null };
const op = { id: "o1", action: "install_wordpress", status: "done" as const, error: null, resource: null, url: null, undo_pull: null, at: "2026-12-21T10:00:00Z", undone_at: null, can_undo: true };

const me = (role: "owner" | "member" = "owner"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "Магазин", slug: "m" },
  platform_role: "client",
  membership_role: role,
  admin_sections: [],
  connections: [],
  site: { url: "https://shop.example", engine: "tilda", metrika_counter_id: null, webmaster_host_id: "h1" },
});

let reload: () => Promise<unknown>;
function Ready() {
  const { state, refresh } = useSession();
  reload = refresh;
  return state.status === "ready" ? <SiteSetupCard /> : null;
}
function show(first: SiteSetup | null, over: Record<string, unknown> = {}, who = me(), path = "/connect") {
  const api = { me: vi.fn().mockResolvedValue(who), getSiteSetup: vi.fn().mockResolvedValue(first), sitePluginUrl: () => "https://api.example/plugin.zip", ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}
/** Синих кнопок в карточке: главная всегда одна. */
const primary = () => [...document.querySelectorAll(".btn.primary")].filter((b) => !b.closest("details:not([open])"));

afterEach(() => vi.useRealTimers());

it("сайт добавлен в Вебмастер (появился код подтверждения): строки «Подключений» перечитываются (№1206)", async () => {
  const first = active({ needs: [need("check_account", { link: true })] });
  const api = show(first, { checkSiteSetup: vi.fn().mockResolvedValue({ ...first, values: { ...first.values, verification_code: "abc" } }) });
  await userEvent.click(await screen.findByRole("button", { name: "Проверить сейчас" }));
  await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
});

describe("Настройка сайта: переход из «Моих сайтов»", () => {
  it.each([["/connect#site-setup", true], ["/connect", false]])("адрес %s: фокус на карточке %s", async (path, led) => {
    show(active({ needs: [need("check_account", { link: true })] }), {}, me(), path);
    await screen.findByText("Проверьте, что доступ дал клиент");
    const card = document.getElementById("site-setup")!;
    await waitFor(() => expect(document.activeElement === card).toBe(led)); // фокус ставит эффект после отрисовки
  });
});

describe("Настройка сайта: запуск", () => {
  it("показывает, на что человек соглашается, и отправляет ровно этот список", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(setup(), { startSiteSetup });
    const skipped = `echo.connections.skipped.v1:${me().client.id}`;
    window.localStorage.setItem(skipped, '["metrika","webmaster","google"]');
    await userEvent.click(await screen.findByRole("button", { name: "Настроить сайт" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add"]);
    expect(await screen.findByText(/Сейчас от вас ничего не нужно/)).toBeTruthy();
    expect(window.localStorage.getItem(skipped)).toBe('["google"]'); // настройка взяла их на себя
    window.localStorage.removeItem(skipped);
  });

  it("каждый шаг говорит о себе: «Сделано» только у сделанных", async () => {
    show(active({ steps: { counter: true, webmaster: false, code: true, data: false } }));
    const steps = [...(await screen.findByRole("list", { name: "Ход настройки" })).children];
    expect(steps.map((li) => [li.querySelector(".cx-ico")!.textContent, li.querySelector(".badge")!.textContent]))
      .toEqual([["✓", "Сделано"], ["", "Еще нет"], ["✓", "Сделано"], ["", "Еще нет"]]);
  });

  it("незнакомые слова объяснены рядом, в свернутом блоке", async () => {
    show(setup());
    const words = (await screen.findByText("Что значат эти слова")).closest("details")!;
    expect(words.open).toBe(false);
    for (const word of ["Яндекс Метрика", "Счетчик", "Яндекс Вебмастер", "Код подтверждения (метатег)", "Поддомен"]) expect(within(words).getByText(word)).toBeTruthy();
  });

  it("новый счетчик поверх чужого в общее согласие не входит и заранее не показан", async () => {
    show(setup());
    await screen.findByText("Создать счетчик в вашем аккаунте.");
    expect(screen.queryByText("Создать новый счетчик поверх чужого.")).toBeNull();
    expect(primary()).toHaveLength(1);
  });

  it("запрос в репозиторий: только по отдельной галочке", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    const repo = { code: "install_repo", text: "Отправить запрос в репозиторий.", separate: true };
    show(setup({ channel: "repo", offer: { version: "v1", actions: [...ACTIONS, repo] } }), { startSiteSetup });
    const box = (await screen.findByRole("checkbox")) as HTMLInputElement;
    expect(box.checked).toBe(false);
    await userEvent.click(box);
    await userEvent.click(screen.getByRole("button", { name: "Настроить сайт" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add", "install_repo"]);
  });

  it("без Яндекса: кнопка сначала показывает список, согласие и вход в Яндекс только второй кнопкой", async () => {
    const calls: string[] = [];
    const startSiteSetup = vi.fn(async () => (calls.push("setup"), active({ yandex: false })));
    const startConnect = vi.fn(async () => (calls.push("yandex"), new Promise<never>(() => {})));
    show(setup({ yandex: false }), { startSiteSetup, startConnect });
    const button = await screen.findByRole("button", { name: "Подключить Яндекс и настроить сайт" });
    expect(screen.queryByText("Создать счетчик в вашем аккаунте.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Настроить сайт" })).toBeNull();
    await userEvent.click(button);
    expect(screen.getByText("Создать счетчик в вашем аккаунте.")).toBeTruthy();
    expect(calls).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Разрешить и перейти в Яндекс" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add"]);
    await waitFor(() => expect(calls).toEqual(["setup", "yandex"]));
  });

  it("разрешать нечего: кнопка сразу ведет в Яндекс, пустого списка нет", async () => {
    const startConnect = vi.fn(() => new Promise<never>(() => {}));
    show(setup({ yandex: false, offer: { version: "v1", actions: [] } }), { startSiteSetup: vi.fn().mockResolvedValue(active({ yandex: false })), startConnect });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Яндекс и настроить сайт" }));
    await waitFor(() => expect(startConnect).toHaveBeenCalled());
  });

  it("клиент подтвердил Яндекс, пока экран открыт: карточка сама предлагает запуск", async () => {
    let connected = false;
    const who = async () => ({ ...me(), connections: [{ provider: "yandex", status: connected ? "connected" : "not_connected", delegated: connected }] });
    const getSiteSetup = vi.fn(async () => setup({ yandex: connected }));
    show(null, { me: who, getSiteSetup });
    await screen.findByRole("button", { name: "Подключить Яндекс и настроить сайт" });
    connected = true;
    await act(async () => void (await reload()));
    expect(await screen.findByRole("button", { name: "Настроить сайт" })).toBeTruthy();
    expect(getSiteSetup).toHaveBeenCalledTimes(2);
  });

  it("настройка идет: карточка обновляется сама; запуск и остановка будят соседнюю", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const heard = vi.fn();
    const off = onSetupChanged("setup", heard);
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active()).mockResolvedValue(active({ needs: [need("connect_yandex", { link: true })] }));
    show(null, { getSiteSetup, stopSiteSetup: vi.fn().mockResolvedValue(setup()), startSiteSetup: vi.fn().mockResolvedValue(active()) });
    const stop = await screen.findByRole("button", { name: "Остановить" });
    await act(async () => void (await vi.advanceTimersByTimeAsync(15000)));
    expect(screen.getByText("Ждем, когда клиент подтвердит доступ")).toBeTruthy();
    fireEvent.click(stop);
    fireEvent.click(await screen.findByRole("button", { name: "Настроить сайт" }));
    await waitFor(() => expect(heard).toHaveBeenCalledTimes(2));
    off();
    vi.useRealTimers();
  });

  it("соседняя карточка выдала ссылку: перечитываем настройку", async () => {
    const api = show(setup());
    await screen.findByRole("button", { name: "Настроить сайт" });
    act(() => setupChanged("invite"));
    await waitFor(() => expect(api.getSiteSetup).toHaveBeenCalledTimes(2));
  });

  it("согласие не принято: в Яндекс не уводим", async () => {
    const startConnect = vi.fn();
    show(setup({ yandex: false }), { startSiteSetup: vi.fn().mockRejectedValue(new ApiRequestError("consent_outdated", 409)), startConnect });
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Яндекс и настроить сайт" }));
    await userEvent.click(screen.getByRole("button", { name: "Разрешить и перейти в Яндекс" }));
    expect(await screen.findByText(/Список действий изменился/)).toBeTruthy();
    expect(startConnect).not.toHaveBeenCalled();
  });

  it("ссылка у клиента: ждем его, сотрудника подключать Яндекс не просим", async () => {
    show(active({ yandex: false, needs: [need("connect_yandex", { link: true })] }));
    expect(await screen.findByText("Ждем, когда клиент подтвердит доступ")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Подключить Яндекс/ })).toBeNull();
  });

  it("участник видит ход, но кнопок нет", async () => {
    show(setup(), {}, me("member"));
    expect(await screen.findByText(/Запускает и отменяет настройку владелец/)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("обслуживание остановлено: запуска нет", async () => {
    show(setup({ held: true }));
    expect(await screen.findByText(/Обслуживание сайта остановлено/)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("сайта нет: карточки нет; сбой загрузки: повтор, без падения экрана", async () => {
    const getSiteSetup = vi.fn().mockRejectedValueOnce(new Error("сеть")).mockResolvedValue(null);
    show(null, { getSiteSetup });
    await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(screen.queryByText("Настройка сайта")).toBeNull());
  });
});

describe("Настройка сайта: что нужно от человека", () => {
  it("код для сайта: шаги Тильды, готовый код и одно задание помощнику", async () => {
    show(active({ steps: { counter: true, webmaster: false, code: false, data: false }, values, needs: [need("install_code")] }));
    const box = (await screen.findByText("Поставьте счетчик на сайт")).closest("[data-need]") as HTMLElement;
    expect(within(box).getByText("Опубликуйте все страницы: без этого код на сайте не появится.")).toBeTruthy();
    expect(box.textContent).toContain(values.counter_code);
    expect(within(box).getByRole("button", { name: "Скопировать задание" })).toBeTruthy();
    expect(primary()).toHaveLength(1);
  });

  it("чужой счетчик: новый создается только этой кнопкой", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(active({ needs: [need("foreign_counter")] }), { startSiteSetup });
    await userEvent.click(await screen.findByRole("button", { name: "Создать новый счетчик" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add", "counter_new"]);
  });

  it("выбор счетчика сохраняется в сайт; Вебмастер, который настройка записывает сама, не трогаем и не сверяем", async () => {
    const saveSite = vi.fn().mockResolvedValue({});
    const counters = [{ id: "111111", name: "Магазин", site: "shop.example" }, { id: "222222", name: "", site: "" }];
    const { me: read } = show(active({ needs: [need("choose_counter", { counters })] }), { saveSite });
    const go = (await screen.findByRole("button", { name: "Использовать этот счетчик" })) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    await userEvent.click(screen.getByRole("radio", { name: /222222/ }));
    await userEvent.click(go);
    expect(saveSite).toHaveBeenCalledWith({ url: "https://shop.example", engine: "tilda", metrika_counter_id: "222222", expected: { url: "https://shop.example", engine: "tilda", metrika_counter_id: null } });
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2)); // соседние карточки узнают новый номер
  });

  const pair = (...ids: string[]) => active({ needs: [need("choose_counter", { counters: ids.map((id) => ({ id, name: "", site: "" })) })] });
  const use = () => screen.queryByRole("button", { name: "Использовать этот счетчик" }) as HTMLButtonElement | null;

  it("список счетчиков сменился: исчезнувший номер не отправляется, оставшийся выбор не слетает", async () => {
    const saveSite = vi.fn().mockResolvedValue({});
    const getSiteSetup = vi.fn().mockResolvedValue(pair("111", "222"));
    show(null, { saveSite, getSiteSetup });
    const next = async (...ids: string[]) => {
      getSiteSetup.mockResolvedValue(pair(...ids));
      act(() => setupChanged("invite"));
      await waitFor(() => expect(screen.getAllByRole("radio").map((r) => (r as HTMLInputElement).value)).toEqual(ids));
    };
    await userEvent.click(await screen.findByRole("radio", { name: /111/ }));
    await next("111", "333");
    expect((screen.getByRole("radio", { name: /111/ }) as HTMLInputElement).checked).toBe(true);
    expect(use()!.disabled).toBe(false);
    await next("333", "444");
    expect(use()!.disabled).toBe(true);
    await userEvent.click(use()!);
    await next("111", "444"); // номер вернулся: прежняя отметка сама не всплывает
    expect(use()!.disabled).toBe(true);
    expect(saveSite).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("radio", { name: /444/ }));
    await userEvent.click(use()!);
    expect(saveSite).toHaveBeenCalledTimes(1);
    expect(saveSite.mock.calls[0][0].metrika_counter_id).toBe("444");
  });

  it.each(["Обновить", "сеть"])("счетчик сохранен, карточка не прочиталась: повторяем только чтение (%s)", async (how) => {
    const saveSite = vi.fn().mockResolvedValue({});
    const getSiteSetup = vi.fn().mockResolvedValueOnce(pair("111", "222")).mockRejectedValue(new ApiRequestError("network", 0));
    show(null, { saveSite, getSiteSetup });
    await userEvent.click(await screen.findByRole("radio", { name: /111/ }));
    await userEvent.click(use()!);
    expect(await screen.findByText(/Счетчик № 111 выбран и сохранен/)).toBeTruthy();
    expect(use()).toBeNull();
    expect(document.querySelector(".banner.crit")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Обновить" }));
    expect(await screen.findByText(/Счетчик № 111 выбран и сохранен/)).toBeTruthy(); // сети еще нет
    getSiteSetup.mockResolvedValue(active());
    if (how === "сеть") act(() => void window.dispatchEvent(new Event("online")));
    else await userEvent.click(screen.getByRole("button", { name: "Обновить" }));
    expect(await screen.findByText(/Сейчас от вас ничего не нужно/)).toBeTruthy();
    expect(screen.queryByText(/выбран и сохранен/)).toBeNull();
    expect(saveSite).toHaveBeenCalledTimes(1);
  });

  it("сама запись счетчика не прошла: ошибка видна, выбор на месте, нажать можно снова", async () => {
    const saveSite = vi.fn().mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue({});
    show(pair("111", "222"), { saveSite });
    await userEvent.click(await screen.findByRole("radio", { name: /111/ }));
    await userEvent.click(use()!);
    await waitFor(() => expect(document.querySelector(".banner.crit")).toBeTruthy());
    expect(screen.queryByText(/выбран и сохранен/)).toBeNull();
    await userEvent.click(use()!);
    expect(saveSite).toHaveBeenCalledTimes(2);
  });

  it("плагин: ссылка на архив, шаги и одна главная кнопка; остальные причины строками", async () => {
    show(active({ channel: "wordpress", values, needs: [need("counter_unknown"), need("install_plugin", { connected: true }), need("grant_webmaster")] }));
    expect(((await screen.findByRole("link", { name: "Скачать плагин" })) as HTMLAnchorElement).href).toBe("https://api.example/plugin.zip");
    expect(screen.getByText("Проверяем, создался ли счетчик")).toBeTruthy();
    expect(screen.getByText("Разрешите работать с Вебмастером")).toBeTruthy();
    expect(primary()).toHaveLength(1);
  });

  it("плагин без доступа к сайту: показываем значения для его полей, код без тега", async () => {
    show(active({ channel: "wordpress", values, needs: [need("install_plugin")] }));
    expect(await screen.findByText("98765432", { selector: "b" })).toBeTruthy();
    expect(screen.getByText("abc", { selector: "b" })).toBeTruthy();
    expect(screen.getByText(/впишите значения ниже/)).toBeTruthy();
    expect(primary()).toHaveLength(1);
  });

  it("появилось новое действие: просим разрешить, само не включается", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    const extra = { code: "install_blog", text: "Поставить счетчик на ваш блог.", separate: false };
    show(active({ status: "done", offer: { version: "v1", actions: [extra] } }), { startSiteSetup });
    await userEvent.click(await screen.findByRole("button", { name: "Разрешить" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add", "install_blog"]);
  });

  it("не хватает только разрешения на счетчик блога: «ничего не нужно» не пишем, кнопка главная", async () => {
    const BLOG = { code: "install_blog", text: "Поставить счетчик на ваш блог.", separate: false };
    show(active({ needs: [], values, offer: { version: "v1", actions: [...ACTIONS, BLOG] } }));
    expect(await screen.findByText("Сайт проверяем сами. От вас нужно только разрешение ниже.")).toBeTruthy();
    expect(screen.getByText("Пока счетчика на блоге нет, посещения статей не считаются.")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/ничего не нужно/);
    expect(primary().map((b) => b.textContent)).toEqual(["Разрешить"]);
  });

  const closed = { status: "done" as const, steps: { counter: true, webmaster: true, code: true, data: true } };

  it("пояснение стоит только у текущего шага: у сделанных и следующих его нет (№1206)", async () => {
    show(active({ steps: { counter: true, webmaster: false, code: false, data: false } }));
    const steps = within(await screen.findByRole("list", { name: "Ход настройки" })).getAllByRole("listitem").map((x) => x.querySelector(".cx-note") !== null);
    expect(steps).toEqual([false, true, false, false]);
  });

  it("клиент пропустил Яндекс: сотруднику названы оба пути (№1206)", async () => {
    show(active({ yandex: false, needs: [need("connect_yandex", { skipped: true })] }));
    expect(await screen.findByText("Клиент пропустил Яндекс")).toBeTruthy();
    expect(screen.getByText(/заведет его бесплатно.*рабочий аккаунт/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить рабочий Яндекс" })).toBeTruthy();
  });

  const card = () => document.querySelector("[data-site-setup]")!;
  it("все сделано: одна строка, ход и отмена внутри; открытое не закрывается во время отмены", async () => {
    let finish = (_: SiteSetup) => {};
    const undoSiteSetup = vi.fn(() => new Promise<SiteSetup>((ok) => { finish = ok; }));
    show(active({ ...closed, journal: [op] }), { undoSiteSetup });
    const head = await screen.findByRole("heading", { name: "Настройка сайта" });
    const box = head.closest("details")!;
    expect(box.open).toBe(false);
    expect(within(box.querySelector("summary")!).getByText("Готово")).toBeTruthy();
    await userEvent.click(box.querySelector("summary")!);
    await waitFor(() => expect(box.open).toBe(true));
    await userEvent.click(within(box).getByRole("button", { name: "Отменить изменение" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отменить" }));
    expect(undoSiteSetup).toHaveBeenCalledTimes(1);
    expect(box.isConnected && box.open).toBe(true);
    finish(active({ ...closed, journal: [{ ...op, status: "rolled_back" as never, can_undo: false }] }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Отменить изменение" })).toBeNull());
    expect(box.isConnected && box.open).toBe(true);
  });

  it.each([
    ["ждет человека", { needs: [need("choose_counter")] }],
    ["шаг не сделан", { steps: { ...closed.steps, code: false } }],
    ["обслуживание остановлено", { held: true }],
    ["настройка еще идет", { status: "active" as const }],
    ["список действий стал длиннее", { offer: { version: "v1", actions: [...ACTIONS, { code: "install_blog", text: "Поставить счетчик на ваш блог.", separate: false }] } }],
  ])("%s: карточка раскрыта", async (_, over) => {
    show(active({ ...closed, ...over }));
    await screen.findByRole("heading", { name: "Настройка сайта" });
    expect(card().querySelector("details.ss-done")).toBeNull();
    expect(screen.getByRole("list", { name: "Ход настройки" })).toBeTruthy();
  });

  it("карточку свернули, пока отмена шла: пришедший сбой ее раскрывает", async () => {
    let fail = (_: Error) => {};
    show(active({ ...closed, journal: [op] }), { undoSiteSetup: vi.fn(() => new Promise<SiteSetup>((_, no) => { fail = no; })) });
    const box = (await screen.findByRole("heading", { name: "Настройка сайта" })).closest("details")!;
    await userEvent.click(box.querySelector("summary")!);
    await userEvent.click(screen.getByRole("button", { name: "Отменить изменение" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отменить" }));
    await userEvent.click(box.querySelector("summary")!);
    await waitFor(() => expect(box.open).toBe(false));
    await act(async () => fail(new ApiRequestError("boom", 500)));
    await waitFor(() => expect(box.open).toBe(true));
    expect(box.querySelector(".banner")).toBeTruthy();
  });

  it("законченная настройка: сбой отмены виден, журнал остается открытым, повтор карточку не сворачивает", async () => {
    const undoSiteSetup = vi.fn().mockRejectedValueOnce(new ApiRequestError("boom", 500)).mockReturnValue(new Promise(() => {}));
    show(active({ ...closed, journal: [op] }), { undoSiteSetup });
    const box = (await screen.findByRole("heading", { name: "Настройка сайта" })).closest("details")!;
    await userEvent.click(box.querySelector("summary")!);
    await userEvent.click(screen.getByText("Журнал изменений (1)"));
    const undo = async () => {
      await userEvent.click(screen.getByRole("button", { name: "Отменить изменение" }));
      await userEvent.click(screen.getByRole("button", { name: "Да, отменить" }));
    };
    await undo();
    await waitFor(() => expect(box.querySelector(".banner")).toBeTruthy());
    const journal = screen.getByText("Журнал изменений (1)").closest("details")!;
    expect(box.isConnected && box.open && journal.open).toBe(true);
    await undo();
    expect(undoSiteSetup).toHaveBeenCalledTimes(2);
    expect(box.isConnected && box.open && journal.isConnected && journal.open).toBe(true);
  });

  it("законченная настройка без доступа к Яндексу не обещает сбор и предлагает подключить", async () => {
    show(active({ ...closed, yandex: false, steps: { ...closed.steps, data: false }, needs: [need("connect_yandex")] }));
    expect(await screen.findByRole("button", { name: "Подключить Яндекс" })).toBeTruthy();
    expect(screen.getByText("Нужен ваш шаг")).toBeTruthy();
    expect(screen.getByText("без доступа к Яндексу мы их не получаем")).toBeTruthy();
    expect(screen.queryByText(/Все готово/)).toBeNull();
    expect(screen.queryByText("Готово")).toBeNull();
    expect(screen.queryByRole("button", { name: "Проверить сейчас" })).toBeNull();
  });

  it("доступ отозван, ждем клиента по ссылке: кнопки нет, подпись не зовет к действию", async () => {
    show(active({ ...closed, yandex: false, steps: { ...closed.steps, data: false }, needs: [need("connect_yandex", { link: true })] }));
    expect(await screen.findByText("Ждем клиента")).toBeTruthy();
    expect(screen.queryByText("Нужен ваш шаг")).toBeNull();
  });

  it("идущая настройка без доступа не обещает, что данные придут в течение суток", async () => {
    show(active({ yandex: false, needs: [need("connect_yandex")] }));
    expect(await screen.findByText("без доступа к Яндексу мы их не получаем")).toBeTruthy();
  });

  const BLOG = { code: "install_blog", text: "Поставить счетчик на ваш блог.", separate: false };
  const lagging = { values, blog_counter: "555001", offer: { version: "v1", actions: [...ACTIONS, BLOG] } };

  it.each(["active", "done"] as const)("в блоге прежний номер (%s): оба номера, одна кнопка, «Готово» нет", async (status) => {
    const start = vi.fn().mockResolvedValue(active());
    show(active({ ...lagging, status, needs: [need("blog_old_counter")] }), { startSiteSetup: start });
    expect(await screen.findByText(/прежний счетчик № 555001, а для сайта выбран № 98765432/)).toBeTruthy();
    expect(screen.queryByText("Готово")).toBeNull();
    expect(screen.queryByRole("button", { name: "Разрешить" })).toBeNull(); // то же действие списком не повторяем
    expect(primary()).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Разрешить замену" }));
    expect(start).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add", "install_blog"]);
  });

  it("текст согласия сменился: замену номера в блоге разрешают вместе со всем списком", async () => {
    show(active({ ...lagging, consent: { ...consent, version: "v0" }, needs: [need("blog_old_counter")] }));
    expect(await screen.findByRole("button", { name: "Разрешить" })).toBeTruthy();
    expect(screen.getByText("Поставить счетчик на ваш блог.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Разрешить замену" })).toBeNull();
  });

  it.each(["off", "expired"] as const)("настройка стоит (%s): расхождение с блогом видно до запуска", async (status) => {
    show(setup({ ...lagging, status, consent: status === "off" ? null : consent }));
    expect(await screen.findByText(/В блоге стоит прежний счетчик № 555001/)).toBeTruthy();
  });

  it("Яндекс еще не подключен: прежний номер в блоге назван раньше согласия на замену", async () => {
    show(setup({ ...lagging, status: "off", consent: null, yandex: false }));
    expect(await screen.findByText(/В блоге стоит прежний счетчик № 555001/)).toBeTruthy();
  });

  it("доступа к репозиторию нет, нужный запрос человек закрыл сам: об этом можно сказать", async () => {
    const check = vi.fn().mockResolvedValue(active());
    show(active({ needs: [need("reconnect_repo", { url: "https://github.com/owner/site/pull/7", number: 7 })] }), { checkSiteSetup: check });
    await userEvent.click(await screen.findByRole("button", { name: "Запрос закрыт" }));
    expect(check).toHaveBeenCalledWith(7);
  });

  it("человек закрыл запрос сам: его слово уходит на сервер с номером", async () => {
    const check = vi.fn().mockResolvedValue(active());
    const url = "https://github.com/owner/site/pull/7";
    show(active({ needs: [need("close_repo_pr", { url, number: 7, lost: true })] }), { checkSiteSetup: check });
    expect((await screen.findByRole("link", { name: "Открыть запрос" })).getAttribute("href")).toBe(url);
    expect(primary()).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Запрос закрыт" }));
    expect(check).toHaveBeenCalledWith(7);
  });

  it("обычная проверка ничего о запросе не говорит", async () => {
    const check = vi.fn().mockResolvedValue(active());
    show(active(), { checkSiteSetup: check });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить сейчас" }));
    expect(check).toHaveBeenCalledWith(undefined);
  });

  it("код чужого счетчика работает: ставить его не просим и код не даем", async () => {
    const other = active({ needs: [need("counter_other_address")], values, steps: { counter: true, webmaster: true, code: true, data: false } });
    show(other);
    expect(await screen.findByText(/ставить его еще раз не нужно/)).toBeTruthy();
    expect(snippet(other)).toBeNull();
  });

  it("вставка есть, но не выполняется: просим проверить, а не вставлять второй код", async () => {
    show(active({ needs: [need("install_code", { reason: "inactive" })], values }));
    expect(await screen.findByText("Проверьте, включается ли счетчик")).toBeTruthy();
    expect(screen.getByText(/Второй раз код не вставляйте/)).toBeTruthy();
    expect(screen.queryByText("Вставить код самому")).toBeNull();
    const waits = active({ needs: [need("webmaster_other_code"), need("install_code", { reason: "inactive" })], values });
    expect(snippet(waits)).toBe(values.verification_tag);
    expect(developerTask(waits)).not.toContain(values.counter_code);
  });

  it("пустая строка yandex-verification: просим заменить, а не ставить вторую", async () => {
    const empty = active({ needs: [need("install_code", { empty_tag: true })], values });
    show(empty);
    expect(await screen.findByText(/замените ее, второй такой строки быть не должно/)).toBeTruthy();
    expect(developerTask(empty)).toContain("двух таких строк быть не должно");
    expect(developerTask(active({ needs: [need("install_code")], values }))).not.toContain("без кода");
  });

  it("пустая строка рядом с кодом, который Яндекс не принял: просим убрать пустую", async () => {
    show(active({ needs: [need("webmaster_other_code", { empty_tag: true })], values }));
    expect(await screen.findByText("Уберите пустой код подтверждения")).toBeTruthy();
    expect(screen.queryByText("На сайте стоит другой код подтверждения")).toBeNull();
  });

  it.each([
    ["unread", "Проверьте счетчик, который уже стоит на сайте"],
    ["other_site", "Счетчик заведен для другого адреса"],
    ["site_unknown", "Укажите адрес сайта у счетчика"],
    ["in_template", "Опубликуйте изменения сайта"],
  ])("%s: второй код не показываем ни на экране, ни в задании", async (reason, title) => {
    const s = active({ needs: [need("install_code", { reason })], values });
    show(s);
    expect(await screen.findByText(title)).toBeTruthy();
    expect(screen.queryByText("Вставить код самому")).toBeNull();
    expect(snippet(s) ?? "").not.toContain(values.counter_code);
    expect(developerTask(s) ?? "").not.toContain(values.counter_code);
  });

  it("доступ к счетчику потерян: его номер не раздаем, метатег даем", () => {
    const s = active({ needs: [need("counter_no_access"), need("install_code", { tag: true })], values });
    expect(snippet(s)).toBe(values.verification_tag);
    expect(pluginValues(s).rows.map((r) => r[1])).toEqual([values.verification_code]);
    expect(needText(s.needs[1], s).text).not.toMatch(/уже есть/);
  });

  it("Метрика не ответила: даем только метатег", async () => {
    const s = active({ needs: [need("install_code", { reason: "metrika_silent", tag: true })], values });
    show(s);
    expect(await screen.findByText("Метрика пока не отвечает")).toBeTruthy();
    expect(snippet(s)).toBe(values.verification_tag);
  });

  it("репозиторий при сомнении: причину говорим и запрос не предлагаем", () => {
    const offer = { version: "1", actions: [{ code: "install_repo", text: "x", separate: true }] };
    const s = active({ channel: "repo", offer, needs: [need("install_code", { reason: "not_determined" })], values });
    const t = needText(s.needs[0], s);
    expect(t.text).toMatch(/тег-менеджер/);
    expect(t.act?.kind).not.toBe("start");
  });

  it.each(["not_determined", "truncated", "hidden"])("%s: готового скрипта счетчика нет нигде, метатег только если его точно нет (раунд 7 #1206)", async (reason) => {
    const unsure = active({ needs: [need("install_code", { reason })], values });
    expect(snippet(unsure)).toBeNull();
    expect(developerTask(unsure)).toBeNull();
    expect(pluginValues(unsure).rows.map((r) => r[1])).not.toContain(values.counter_id);
    const noTag = active({ needs: [need("install_code", { reason, tag: true })], values });
    show(noTag);
    expect(await screen.findByText("Проверьте, стоит ли счетчик на сайте")).toBeTruthy();
    expect(snippet(noTag)).toBe(values.verification_tag);
    expect(developerTask(noTag)).not.toContain(values.counter_code);
    expect(snippet(active({ needs: [need("webmaster_other_code"), need("install_code", { reason })], values }))).toBe(values.verification_tag);
  });

  it("страница прочитана не вся: причина своя, а не тег-менеджер", async () => {
    show(active({ needs: [need("install_code", { reason: "truncated" })], values }));
    expect(await screen.findByText(/целиком мы ее не прочитали/)).toBeTruthy();
    expect(screen.queryByText(/тег-менеджер/)).toBeNull();
  });

  it.each(["tilda", "other", "repo"] as const)("%s: не хватает только метатега, счетчик ставить не просим", async (channel) => {
    const s = active({ channel, needs: [need("install_code")], values, steps: { counter: true, webmaster: false, code: true, data: false } });
    show(s);
    expect(await screen.findByText("Добавьте на сайт код подтверждения Вебмастера")).toBeTruthy();
    expect(screen.queryByText("Поставьте счетчик на сайт")).toBeNull();
    expect(snippet(s)).toBe(values.verification_tag);
  });

  it.each(["install_plugin", "plugin_blocked", "plugin_other_values"])("%s: работающий счетчик второй раз вписать не предлагаем", async (code) => {
    show(active({ channel: "wordpress", needs: [need(code)], values, steps: { counter: true, webmaster: false, code: true, data: false } }));
    expect(await screen.findByText(/Номер счетчика вписывать не нужно/)).toBeTruthy();
    expect(screen.queryByText(values.counter_id)).toBeNull();
    expect(screen.getByText(values.verification_code)).toBeTruthy();
    const tagDone = active({ needs: [need(code)], values, steps: { counter: true, webmaster: true, code: false, data: false } });
    expect(pluginValues(tagDone)).toEqual({ rows: [["Номер счетчика Яндекс Метрики", values.counter_id]], keep: false });
  });

  it("код без плагина: шаги WordPress не отправляют обратно к плагину Echo AI", () => {
    expect(codeSteps("wordpress").join(" ")).not.toMatch(/Echo AI|[Пп]лагины/);
  });

  it("выключенная вставка другого адреса: выбирает человек", async () => {
    show(active({ needs: [need("choose_counter", { reason: "inactive", counters: [{ id: "555002", name: "Другой", site: "other.example" }] })] }));
    expect(await screen.findByText("Проверьте, ваш ли это счетчик")).toBeTruthy();
    expect(screen.getByRole("radio")).toBeTruthy();
  });

  it("код счетчика другого адреса, визитов отсюда нет: выбирает человек", async () => {
    show(active({ needs: [need("choose_counter", { reason: "other_address", counters: [{ id: "555002", name: "", site: "other.example" }] })] }));
    expect(await screen.findByText("Проверьте, ваш ли это счетчик")).toBeTruthy();
    expect(screen.getByRole("radio")).toBeTruthy();
    expect(document.body.textContent).toContain("посещений с вашего сайта в нем пока не видно");
  });

  it("Метрика не ответила про счетчик другого адреса: «посещений нет» не говорим и убрать код не советуем", async () => {
    show(active({ needs: [need("choose_counter", { reason: "metrika_silent", counters: [{ id: "555002", name: "", site: "other.example" }] })] }));
    expect(await screen.findByText("Проверьте, ваш ли это счетчик")).toBeTruthy();
    expect(document.body.textContent).toContain("Метрика сейчас не ответила");
    expect(document.body.textContent).not.toMatch(/не видно|уберите/);
  });

  it("ответ о создании потерян, подходящих счетчиков несколько: выбирает человек", async () => {
    const counters = [{ id: "70001", name: "", site: "client.example" }, { id: "555002", name: "", site: "client.example" }];
    show(active({ needs: [need("choose_counter", { reason: "created_unknown", counters })] }));
    expect(await screen.findByText("Выберите счетчик")).toBeTruthy();
    expect(screen.getAllByRole("radio")).toHaveLength(2);
    expect(document.body.textContent).toContain("ответ Яндекса не дошел");
  });

  it("единственный счетчик из обрезанного списка: человек подтверждает его", async () => {
    show(active({ needs: [need("choose_counter", { reason: "list_full", counters: [{ id: "555001", name: "", site: "client.example" }] })] }));
    expect(await screen.findByText("Проверьте, тот ли это счетчик")).toBeTruthy();
    expect(screen.getByRole("radio")).toBeTruthy();
  });

  it("главная не прочитана, а счетчиков в аккаунте несколько: человек подтверждает, «посещений нет» не говорим", async () => {
    show(active({ needs: [need("choose_counter", { reason: "page_unread", counters: [{ id: "555001", name: "", site: "client.example" }] })] }));
    expect(await screen.findByText("Проверьте, тот ли это счетчик")).toBeTruthy();
    expect(screen.getByRole("radio")).toBeTruthy();
    expect(document.body.textContent).toContain("целиком не удалось");
    expect(document.body.textContent).not.toMatch(/посещений .*не видно|Уберите/);
  });

  it("настройка закончилась, пока кнопка была на экране: «Готово» без «не запущена»", async () => {
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active()).mockResolvedValue(active(closed));
    show(null, { getSiteSetup, checkSiteSetup: vi.fn().mockRejectedValue(new ApiRequestError("not_active", 409)) });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить сейчас" }));
    expect(await screen.findByText("Готово")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("«только что проверяли» пропадает, когда обновление показало новый статус", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active()).mockResolvedValueOnce(active()).mockResolvedValue(active(closed));
    show(null, { getSiteSetup, checkSiteSetup: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429, { retry_after: 20 })) });
    fireEvent.click(await screen.findByRole("button", { name: "Проверить сейчас" }));
    await screen.findByRole("alert");
    await act(async () => void (await vi.advanceTimersByTimeAsync(15000)));
    expect(screen.getByText("Готово")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("поздний ответ прежнего чтения не возвращает «Идет настройка» после «Готово»", async () => {
    let late: (s: SiteSetup) => void = () => {};
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active()).mockImplementationOnce(() => new Promise<SiteSetup>((r) => (late = r)));
    show(null, { getSiteSetup, checkSiteSetup: vi.fn().mockResolvedValue(active(closed)) });
    const check = await screen.findByRole("button", { name: "Проверить сейчас" });
    act(() => setupChanged("invite")); // чтение ушло до нажатия
    await userEvent.click(check);
    await screen.findByText("Готово");
    await act(async () => late(active()));
    expect(screen.getByText("Готово")).toBeTruthy();
    expect(screen.queryByText("Идет настройка")).toBeNull();
  });

  it.each([
    ["старое «готово» не прячет выбор", active(closed), pair222()],
    ["старая настройка не отменяет «Готово»", pair222(), active(closed)],
  ])("два чтения, раннее ответило позже: %s", async (_name, old, fresh) => {
    let late: (s: SiteSetup) => void = () => {};
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active()).mockImplementationOnce(() => new Promise<SiteSetup>((r) => (late = r))).mockResolvedValue(fresh);
    show(null, { getSiteSetup });
    await screen.findByText(/Сейчас от вас ничего не нужно/);
    act(() => setupChanged("invite"));
    act(() => setupChanged("invite"));
    const seen = () => (fresh.status === "done" ? screen.queryByText("Готово") : screen.queryByRole("radio", { name: /222/ }));
    await waitFor(() => expect(seen()).toBeTruthy());
    await act(async () => late(old));
    expect(seen()).toBeTruthy();
  });

  it("сайт сменили в том же проекте: карточка и поздний ответ прежнего сайта не показываются", async () => {
    let late: (s: SiteSetup) => void = () => {};
    let mine: (s: SiteSetup) => void = () => {};
    const who = vi.fn().mockResolvedValueOnce(me()).mockResolvedValue({ ...me(), site: { ...me().site!, url: "https://other.example" } });
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active()).mockImplementationOnce(() => new Promise<SiteSetup>((r) => (late = r))).mockImplementationOnce(() => new Promise<SiteSetup>((r) => (mine = r)));
    show(null, { getSiteSetup, me: who });
    await screen.findByText(/Сейчас от вас ничего не нужно/);
    act(() => setupChanged("invite"));
    await act(async () => void (await reload()));
    await waitFor(() => expect(getSiteSetup).toHaveBeenCalledTimes(3));
    await act(async () => late(active(closed)));
    expect(screen.queryByText("Готово")).toBeNull();
    await act(async () => mine(pair222()));
    expect(screen.getByRole("radio", { name: /222/ })).toBeTruthy();
  });

  it("обновление не прошло: прежние сведения остаются с пометкой, повтор ее снимает", async () => {
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active(closed)).mockRejectedValueOnce(new ApiRequestError("network", 0)).mockResolvedValue(active(closed));
    show(null, { getSiteSetup });
    await screen.findByText("Готово");
    expect(screen.queryByText(/могли устареть/)).toBeNull();
    act(() => setupChanged("invite"));
    expect(await screen.findByText(/могли устареть/)).toBeTruthy();
    expect(card().querySelector<HTMLDetailsElement>("details.ss-done")!.open).toBe(true); // свернутая строка молчала бы о сбое
    expect(screen.getByText("Готово")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(screen.queryByText(/могли устареть/)).toBeNull());
    expect(card().querySelector<HTMLDetailsElement>("details.ss-done")!.open).toBe(true); // под рукой не сворачиваем
  });

  it("сайт изменили в другом окне: счетчик не записан, сказано почему, данные перечитаны", async () => {
    const saveSite = vi.fn().mockRejectedValue(new ApiRequestError("site_changed", 409));
    const { me: who } = show(pair222(), { saveSite });
    await userEvent.click(await screen.findByRole("radio", { name: /222/ }));
    await userEvent.click(screen.getByRole("button", { name: "Использовать этот счетчик" }));
    expect((await screen.findByRole("alert")).textContent).toContain("изменились: в другом окне");
    await waitFor(() => expect(who).toHaveBeenCalledTimes(2));
  });

  it.each(["версия", "текст"])("отдельное согласие на запрос в репозиторий снимается, когда сменилось предложение: %s", async (what) => {
    const offer = (version: string, text: string) => setup({ channel: "repo", offer: { version, actions: [...ACTIONS, { code: "install_repo", text, separate: true }] } });
    const getSiteSetup = vi.fn().mockResolvedValueOnce(offer("v1", "Прислать запрос.")).mockResolvedValue(offer(what === "версия" ? "v2" : "v1", "Прислать запрос и принять его."));
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(null, { getSiteSetup, startSiteSetup });
    await userEvent.click(await screen.findByRole("checkbox"));
    act(() => setupChanged("invite"));
    await screen.findByText("Прислать запрос и принять его.");
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Настроить сайт" }));
    expect(startSiteSetup.mock.calls[0][1]).not.toContain("install_repo");
  });

  it("просьба обновиться во время нажатия не теряется", async () => {
    let answer: (s: SiteSetup) => void = () => {};
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active()).mockResolvedValue(active(closed));
    show(null, { getSiteSetup, checkSiteSetup: vi.fn(() => new Promise<SiteSetup>((r) => (answer = r))) });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить сейчас" }));
    act(() => setupChanged("invite"));
    expect(getSiteSetup).toHaveBeenCalledTimes(1);
    await act(async () => answer(active()));
    expect(await screen.findByText("Готово")).toBeTruthy();
  });

  it("отказ отмены остается, даже если статус сменился", async () => {
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active({ ...closed, journal: [op] })).mockResolvedValue(setup({ journal: [op] }));
    show(null, { getSiteSetup, undoSiteSetup: vi.fn().mockRejectedValue(new ApiRequestError("site_changed", 409)) });
    await userEvent.click(await screen.findByText(/Журнал изменений/));
    await userEvent.click(screen.getByRole("button", { name: "Отменить изменение" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отменить" }));
    expect(await screen.findByText("Не запущено")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("Адрес сайта с тех пор сменился");
  });

  it("нажатие зависло: карточка все равно обновляется", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSiteSetup = vi.fn().mockResolvedValueOnce(active()).mockResolvedValue(active(closed));
    show(null, { getSiteSetup, checkSiteSetup: vi.fn(() => new Promise<SiteSetup>(() => {})) });
    fireEvent.click(await screen.findByRole("button", { name: "Проверить сейчас" }));
    await act(async () => void (await vi.advanceTimersByTimeAsync(31000)));
    expect(screen.getByText("Готово")).toBeTruthy();
  });

  it("проверка слишком часто: понятная причина, а не код", async () => {
    show(active(), { checkSiteSetup: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429, { retry_after: 20 })) });
    await userEvent.click(await screen.findByRole("button", { name: "Проверить сейчас" }));
    expect((await screen.findByRole("alert")).textContent).toContain("через 20 секунд");
  });

  it("сервер работает с сайтом: экран опрашивает его и блокирует кнопки", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const api = show(active({ busy: true }), { getSiteSetup: vi.fn().mockResolvedValueOnce(active({ busy: true })).mockResolvedValue(active()) });
    expect(await screen.findByText(/Работаем с сайтом/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Остановить" }) as HTMLButtonElement).disabled).toBe(true);
    await vi.advanceTimersByTimeAsync(5100);
    expect(await screen.findByText(/Сейчас от вас ничего не нужно/)).toBeTruthy();
    expect(api.getSiteSetup).toHaveBeenCalledTimes(2);
  });
});

describe("Настройка сайта: журнал и отмена", () => {
  it("отмена спрашивает подтверждение и отправляется один раз", async () => {
    const undoSiteSetup = vi.fn().mockResolvedValue(setup({ journal: [{ ...op, status: "rolled_back", can_undo: false }] }));
    show(active({ status: "done", journal: [op] }), { undoSiteSetup });
    await userEvent.click(await screen.findByText("Журнал изменений (1)"));
    await userEvent.click(screen.getByRole("button", { name: "Отменить изменение" }));
    expect(undoSiteSetup).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, отменить" }));
    expect(undoSiteSetup).toHaveBeenCalledExactlyOnceWith("o1");
    expect(await screen.findByText("Отменено")).toBeTruthy();
  });

  it("отмена доступна и после остановки настройки", async () => {
    show(setup({ journal: [op] }));
    await userEvent.click(await screen.findByText("Журнал изменений (1)"));
    expect((screen.getByRole("button", { name: "Отменить изменение" }) as HTMLButtonElement).disabled).toBe(false);
  });

  const wp = { code: "install_wordpress", text: "Передать номер плагину.", separate: false };
  const grown = { version: "v1", actions: [...ACTIONS, wp] };

  it("срок вышел, появилось новое действие: «Продолжить» его не разрешает", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(active({ status: "expired", offer: grown }), { startSiteSetup });
    await userEvent.click(await screen.findByRole("button", { name: "Продолжить" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add"]);
  });

  it("срок вышел, текст действий сменился: сначала показываем весь список, отдельные действия в него не входят", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(active({ status: "expired", offer: { ...grown, version: "v2" }, consent: { ...consent, actions: ["webmaster_add", "install_repo"] } }), { startSiteSetup });
    const go = await screen.findByRole("button", { name: "Продолжить" });
    for (const a of [ACTIONS[0], ACTIONS[1], wp]) expect(screen.getByText(a.text)).toBeTruthy();
    expect(screen.queryByText(ACTIONS[2].text)).toBeNull();
    await userEvent.click(go);
    expect(startSiteSetup).toHaveBeenCalledWith("v2", ["counter_create", "webmaster_add", "install_wordpress"]);
  });

  it.each([
    ["check_account", "Это аккаунт клиента", ["account_checked"]],
    ["counter_failed", "Повторить", []],
    ["foreign_counter", "Создать новый счетчик", ["counter_new"]],
  ])("кнопка причины %s разрешает только свое, новое действие ждет «Разрешить»", async (code, name, add) => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(active({ needs: [need(code)], offer: grown }), { startSiteSetup });
    await userEvent.click(await screen.findByRole("button", { name }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add", ...add]);
  });

  it("текст действий сменился посреди настройки: сначала «Разрешить» с новым списком, потом кнопка причины", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(active({ needs: [need("check_account")], offer: { ...grown, version: "v2" } }), { startSiteSetup });
    const allow = await screen.findByRole("button", { name: "Разрешить" });
    expect(screen.getByText(wp.text)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Это аккаунт клиента" })).toBeNull();
    await userEvent.click(allow);
    expect(startSiteSetup).toHaveBeenCalledWith("v2", ["counter_create", "webmaster_add", "install_wordpress"]);
  });

  it("текст действий сменился, а осталось только отдельное действие: кнопка причины видна, иначе согласиться негде", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    const repo = { code: "install_repo", text: "Отправить запрос в репозиторий.", separate: true };
    show(active({ channel: "repo", needs: [need("install_code")], offer: { version: "v2", actions: [repo] }, consent }), { startSiteSetup });
    await userEvent.click(await screen.findByRole("button", { name: "Отправить запрос в репозиторий" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v2", ["install_repo"]);
  });

  it("срок вышел: «Продолжить» запускает тот же список", async () => {
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(active({ status: "expired" }), { startSiteSetup });
    await userEvent.click(await screen.findByRole("button", { name: "Продолжить" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add"]);
  });
});

describe("Настройка сайта: тексты и ответ сервера", () => {
  const CODES = ["close_repo_pr", "check_account", "connect_yandex", "reconnect_yandex", "choose_counter", "counter_in_other_project", "create_counter", "foreign_counter", "counter_maybe", "counter_shared", "site_closed", "site_no_https", "write_consent", "grant_counter_write", "grant_counter_reading", "grant_counter_goals", "counter_failed", "counter_unknown", "counter_no_access", "grant_webmaster", "webmaster_limit", "webmaster_other_code", "add_webmaster", "install_code", "install_plugin", "allow_plugin", "plugin_blocked", "plugin_other_values", "reconnect_wordpress", "reconnect_repo", "approve_repo_pr", "code_not_visible", "blog_old_counter", "counter_other_address"];

  it("у каждой причины сервера свой текст, служебных кодов на экране нет", () => {
    const unknown = needText(need("незнакомый"), active()).title;
    for (const code of CODES) {
      const t = needText(need(code), active({ values, blog_counter: "555001" }));
      expect(t.title, code).not.toBe(unknown);
      expect(`${t.title} ${t.text}`, code).not.toMatch(/_|undefined|null/);
    }
  });

  it("доступа к репозиторию нет, а запрос открыт: ссылка видна в любом случае, совет зависит от запроса", () => {
    const url = "https://github.com/owner/site/pull/7";
    const read = (n: Record<string, unknown>) => needText(normalizeSiteSetup({ site: "https://a.example", offer: {}, values: {}, steps: {}, needs: [{ url, number: 7, ...n }] })!.needs[0], active());
    const good = read({ code: "reconnect_repo" });
    const old = read({ code: "reconnect_repo", outdated: true });
    expect([good.link?.href, old.link?.href]).toEqual([url, url]);
    expect(good.text).toMatch(/можно принять его/);
    expect(old.text).toMatch(/не принимайте его/);
    expect([good.closed, old.closed]).toEqual([7, 7]);
    expect(needText(need("reconnect_repo"), active())).toMatchObject({ link: undefined, closed: undefined });
    expect(read({ code: "close_repo_pr", lost: true })).toMatchObject({ act: { kind: "closed", number: 7 }, link: { href: url } });
    expect(read({ code: "close_repo_pr" }).act).toEqual({ kind: "href", label: "Открыть запрос", href: url });
  });

  it("запрос в репозиторий: карточка называет только то, что в нем есть", () => {
    const words = (adds?: string[], drops?: unknown) => needText(normalizeSiteSetup({ site: "https://a.example", offer: {}, values: {}, steps: {}, needs: [{ code: "approve_repo_pr", adds, drops }] })!.needs[0], active()).text;
    expect(words(["counter", "tag"])).toMatch(/^Мы отправили запрос, в нем счетчик и код подтверждения для Вебмастера\. Проверьте/);
    expect(words(["counter"])).toMatch(/в нем счетчик\. Проверьте/);
    expect(words(["tag"])).toMatch(/в нем код подтверждения для Вебмастера\. Второго счетчика в нем нет\. Проверьте/);
    expect(words(["tag"], "555001")).toMatch(/Второго счетчика в нем нет\. Прежний счетчик № 555001 он убирает\. Проверьте/);
    expect(words(["tag"], "")).not.toMatch(/убирает/);
    for (const none of [undefined, []]) expect(words(none)).toMatch(/^Мы отправили запрос с нашим кодом\. Проверьте/);
  });

  it("доступ по ссылке: просим клиента, а не сотрудника подключить свой Яндекс", () => {
    for (const code of ["reconnect_yandex", "grant_webmaster", "write_consent", "grant_counter_write", "grant_counter_reading", "grant_counter_goals"]) {
      expect(needText(need(code, { link: true }), active()).act, code).toEqual({ kind: "to", label: "Запросить доступ", to: "/connect#access-invite" });
      if (code !== "write_consent") expect(needText(need(code), active()).act?.kind, code).toBe("yandex");
    }
    expect(needText(need("create_counter", { link: true, reason: "manual" }), active()).text).toContain("в аккаунте клиента");
    for (const code of ["foreign_counter", "counter_failed"]) {
      expect(needText(need(code, { link: true }), active()).text, code).toMatch(/клиент/);
      expect(needText(need(code), active()).text, code).not.toMatch(/клиент/);
    }
    // номер на сайте мог быть нашим: прежнего подрядчика не поминаем, новый счетчик не торопим
    const ours = needText(need("foreign_counter", { reason: "created_unknown" }), active());
    expect(ours.text).toMatch(/может быть нашим.*только если это точно чужой/);
    expect(ours.text).not.toMatch(/подрядчик/);
    expect(ours.act?.kind).toBe("start");
    // согласия сотрудника на счетчик еще нет: разрешает он сам, клиента не беспокоим
    expect(needText(need("create_counter", { reason: "consent" }), active())).toMatchObject({ title: "Разрешите создать счетчик", act: null });
    expect(normalizeSiteSetup({ site: "https://a.example", offer: {}, values: {}, steps: {}, journal: [], needs: [{ code: "x", link: true }, { code: "y", link: "да" }] })!.needs.map((n) => n.link)).toEqual([true, false]);
  });

  it("чей аккаунт: логин виден сразу, без него просим спросить клиента", () => {
    const [known] = normalizeSiteSetup({ site: "https://a.example", offer: {}, values: {}, steps: {}, journal: [], needs: [{ code: "check_account", account: "ivan.petrov" }] })!.needs;
    expect(needText(known, active()).text).toContain("«ivan.petrov»");
    const blind = needText(need("check_account"), active()).text;
    expect(blind).toContain("Спросите клиента");
    expect(blind).not.toContain("undefined");
  });

  it("плагин может поставить клиент: говорим, только пока действует ссылка", () => {
    expect(needText(need("install_plugin", { link: true }), active()).text).toContain("на странице по вашей ссылке");
    expect(needText(need("install_plugin"), active()).text).not.toContain("ссылке");
    expect(needText(need("install_plugin", { link: true, connected: true }), active()).text).not.toContain("ссылке");
  });

  it("«это аккаунт клиента» уходит только по своей кнопке, прежнее подтверждение само не повторяется", async () => {
    const kept = { ...consent, actions: ["webmaster_add", "account_checked"] };
    expect(startActions(active({ consent: kept }), [])).toEqual(["webmaster_add"]);
    const startSiteSetup = vi.fn().mockResolvedValue(active());
    show(active({ needs: [need("check_account")] }), { startSiteSetup });
    await userEvent.click(await screen.findByRole("button", { name: "Это аккаунт клиента" }));
    expect(startSiteSetup).toHaveBeenCalledWith("v1", ["counter_create", "webmaster_add", "account_checked"]);
  });

  it("задание помощнику: код, запрет удалять чужое, без паролей и без уже сделанного", () => {
    const s = active({ steps: { counter: true, webmaster: false, code: false, data: false }, values });
    const text = developerTask(s)!;
    expect(text).toContain(values.counter_code);
    expect(text).toContain(values.verification_tag);
    expect(text).toContain("второй раз его не ставь");
    const done = active({ steps: { counter: true, webmaster: true, code: false, data: false }, values });
    expect(snippet(done)).toBe(values.counter_code);
    expect(developerTask(active())).toBeNull();
    // Issue #1778, п. 6: Google ждет того же кода, на сайт заходят один раз. Без кода Яндекса задание дает карточка Google
    const google = '<meta name="google-site-verification" content="g1" />';
    const both = developerTask({ ...s, values: { ...values, google_tag: google } })!;
    expect(both).toContain([google, values.verification_tag, values.counter_code].join("\n"));
    expect(both).toContain(`есть строка ${google}`);
    expect(both).toContain("пароли от Яндекса, Google и Echo AI");
    expect(text).not.toContain("Google");
    expect(snippet(active({ steps: { counter: true, webmaster: true, code: true, data: true }, values: { ...values, google_tag: google } }))).toBeNull();
    for (const c of ["wordpress", "repo", "tilda", "bitrix", "static", "other"] as const) expect(codeSteps(c).length).toBeGreaterThan(1);
  });

  it("старая версия согласия: прежний список не переносится", () => {
    expect(startActions(active({ consent: { ...consent, version: "v0", actions: ["install_repo", "counter_new"] } }), ["webmaster_add"])).toEqual(["webmaster_add"]);
    expect(startActions(active({ consent: { ...consent, actions: ["counter_new", "install_repo"] } }), [])).toEqual(["install_repo"]);
  });

  it("ответ сервера: чужая ссылка отбрасывается, незнакомое состояние не считается успехом", () => {
    expect(normalizeSiteSetup({ site: null })).toBeNull();
    const s = normalizeSiteSetup({ site: "https://a.example", status: "что-то", offer: {}, values: {}, needs: [{ code: "approve_repo_pr", url: "javascript:alert(1)" }], journal: [{ id: "1", status: "новое", url: "https://github.com/o/r/pull/7" }], steps: { data: "да" } })!;
    expect([s.status, s.needs[0].url, s.journal[0].status, s.journal[0].url, s.steps.data, s.journal[0].can_undo]).toEqual(["off", null, "unknown", "https://github.com/o/r/pull/7", false, false]);
  });

  it("запросы к серверу: пути, тело и адрес плагина", async () => {
    const calls: [string, string, unknown][] = [];
    const fetchFn = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      calls.push([init?.method ?? "GET", String(url), init?.body ? JSON.parse(String(init.body)) : null]);
      return new Response(JSON.stringify({ site: null }), { status: 200, headers: { "Content-Type": "application/json" } });
    });
    const api = createHttpApi("https://api.example", fetchFn as unknown as typeof fetch);
    await api.getSiteSetup();
    await api.startSiteSetup("v1", ["counter_create"]);
    await api.checkSiteSetup();
    await api.stopSiteSetup();
    await api.undoSiteSetup("a/b");
    const base = "https://api.example/api/site/setup";
    expect(calls).toEqual([["GET", base, null], ["POST", base, { version: "v1", actions: ["counter_create"] }], ["POST", `${base}/check`, null], ["DELETE", base, null], ["POST", `${base}/ops/a%2Fb/undo`, null]]);
    expect(api.sitePluginUrl()).toBe("https://api.example/api/public/echo-ai-connect.zip");
  });
});
