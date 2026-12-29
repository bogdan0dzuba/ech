import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeDzen, normalizeDzenFeed } from "../api/client";
import { ApiRequestError, type Api, type DzenFeed, type DzenRepo, type DzenSetup, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { DzenAccess } from "./DzenAccess";

const NONE: DzenSetup = { site: "blog.kuhni.ru", via: "blog", tag: null, tag_seen_at: null, site_confirmed: false, subscribers: null, status: null, status_at: null, ask: null };
afterEach(cleanup);
let api: Api | undefined;
afterEach(() => { api = undefined; });
const user: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "Проект", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: null,
};

const Ready = ({ channel }: { channel: string | null }) => (useSession().state.status === "ready" ? <DzenAccess channel={channel} /> : null);

const tree = (channel: string | null, getDzenAccess: unknown) => {
  api ??= { me: vi.fn().mockResolvedValue(user) } as unknown as Api;
  api.getDzenAccess = getDzenAccess as Api["getDzenAccess"];
  return <MemoryRouter><ApiProvider api={api}><SessionProvider><Ready channel={channel} /></SessionProvider></ApiProvider></MemoryRouter>;
};

it("Telegram подключили рядом: подсказка сменилась, набранный адрес остался", async () => {
  const getDzenAccess = vi.fn().mockResolvedValueOnce({ url: null, telegram: null }).mockResolvedValue({ url: null, telegram: "kuhni" });
  const { rerender } = render(tree(null, getDzenAccess));
  await userEvent.type(await screen.findByLabelText("Адрес канала в Дзене"), "dzen.ru/kuhni");
  rerender(tree("none:", getDzenAccess));
  expect(getDzenAccess).toHaveBeenCalledTimes(1);
  rerender(tree("active:kuhni", getDzenAccess));
  await waitFor(() => expect(screen.queryByText(/Сначала подключите открытый/)).toBeNull());
  expect(screen.getByRole("link", { name: "@kuhni" })).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>("Адрес канала в Дзене").value).toBe("dzen.ru/kuhni");
});

it("Telegram сменился дважды, ответы пришли в обратном порядке: виден последний канал", async () => {
  const wait: ((v: unknown) => void)[] = [];
  const getDzenAccess = vi.fn().mockResolvedValueOnce({ url: null, telegram: "first" }).mockImplementation(() => new Promise((ok) => wait.push(ok)));
  const { rerender } = render(tree("active:first", getDzenAccess));
  await screen.findByRole("link", { name: "@first" });
  rerender(tree("active:second", getDzenAccess));
  rerender(tree("active:third", getDzenAccess));
  await waitFor(() => expect(wait).toHaveLength(2));
  await act(async () => { wait[1]({ url: null, telegram: "third" }); });
  await act(async () => { wait[0]({ url: null, telegram: "second" }); });
  expect(screen.getByRole("link", { name: "@third" })).toBeTruthy();
});

it("Telegram подключили во время первой загрузки: старый ответ совет «Сначала подключите» не возвращает", async () => {
  const wait: ((v: unknown) => void)[] = [];
  const getDzenAccess = vi.fn(() => new Promise((ok) => wait.push(ok)));
  const { rerender } = render(tree("none:", getDzenAccess));
  await waitFor(() => expect(wait).toHaveLength(1));
  rerender(tree("active:kuhni", getDzenAccess));
  await waitFor(() => expect(wait).toHaveLength(2));
  await act(async () => { wait[1]({ url: "https://dzen.ru/kuhni", telegram: "kuhni", setup: NONE }); });
  await act(async () => { wait[0]({ url: "https://dzen.ru/kuhni", telegram: null, setup: NONE }); });
  expect(screen.queryByText(/Сначала подключите открытый/)).toBeNull();
  expect(screen.getByRole("link", { name: "@kuhni" })).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>("Адрес канала в Дзене").value).toBe("https://dzen.ru/kuhni");
});

it("первая загрузка не удалась, ответ принесла смена Telegram: сохраненный адрес в поле, ошибки нет", async () => {
  const getDzenAccess = vi.fn().mockRejectedValueOnce(new Error("сбой")).mockResolvedValue({ url: "https://dzen.ru/kuhni", telegram: "kuhni", setup: NONE });
  const { rerender } = render(tree("none:", getDzenAccess));
  await screen.findByText(/Не получилось/);
  rerender(tree("active:kuhni", getDzenAccess));
  expect((await screen.findByLabelText<HTMLInputElement>("Адрес канала в Дзене")).value).toBe("https://dzen.ru/kuhni");
  expect(screen.queryByText(/Не получилось/)).toBeNull();
});

it("Telegram подключили, пока шло сохранение: отказ не теряет новое имя канала, успех сохраняет адрес", async () => {
  let settle: { ok: (v: unknown) => void; no: (e: unknown) => void } | undefined;
  const save = () => new Promise((ok, no) => { settle = { ok, no }; });
  const getDzenAccess = vi.fn().mockResolvedValueOnce({ url: null, telegram: null }).mockResolvedValueOnce({ url: null, telegram: "kuhni" }).mockResolvedValue({ url: null, telegram: "novyj" });
  const { rerender } = render(tree("none:", getDzenAccess));
  const field = await screen.findByLabelText<HTMLInputElement>("Адрес канала в Дзене");
  api!.saveDzenAccess = vi.fn(save) as unknown as Api["saveDzenAccess"];
  await userEvent.type(field, "dzen.ru/kuhni");
  await userEvent.click(screen.getByRole("button", { name: "Сохранить адрес" }));
  expect(field.disabled).toBe(true);
  rerender(tree("active:kuhni", getDzenAccess));
  await screen.findByRole("link", { name: "@kuhni" });
  await act(async () => { settle!.no(new Error("сбой")); });
  expect(screen.getByRole("link", { name: "@kuhni" })).toBeTruthy();
  expect(field.value).toBe("dzen.ru/kuhni");
  await userEvent.click(screen.getByRole("button", { name: "Сохранить адрес" }));
  rerender(tree("active:novyj", getDzenAccess));
  await screen.findByRole("link", { name: "@novyj" });
  await act(async () => { settle!.ok({ url: "https://dzen.ru/kuhni", telegram: "kuhni", setup: NONE }); });
  expect(field.value).toBe("https://dzen.ru/kuhni");
  expect(screen.getByRole("link", { name: "@novyj" })).toBeTruthy();
});

const FEED: DzenFeed = { feed: "https://blog.kuhni.ru/dzen.xml", managed: true, plugin: false, state: "ok", items: 10, recent: 3, bad: 0, ready: true, need: { items: 10, recent: 3, subscribers: 10 } };
const LINE = '<meta name="zen-verification" content="AbCd1234">';
const DONE: DzenSetup = { ...NONE, tag: LINE, tag_seen_at: "2026-12-29T10:00:00Z", site_confirmed: true, subscribers: 12 };
const CHANNEL = { url: "https://dzen.ru/kuhni", telegram: "kuhni" };
const withFeed = (over: Partial<DzenFeed>, setup: DzenSetup = DONE) => {
  const view = tree("active:kuhni", vi.fn().mockResolvedValue({ ...CHANNEL, setup }));
  api!.getDzenFeed = vi.fn().mockResolvedValue({ ...FEED, ...over });
  api!.sitePluginUrl = () => "https://api.example/api/public/echo-ai-connect.zip";
  api!.checkDzenTag = vi.fn().mockResolvedValue({ ...CHANNEL, setup, check: { found: "absent", problem: null } });
  return view;
};
const APPLY = /вставьте адрес ленты/;

it("все готово: шаги заявки, предупреждение об отказе, перенос из Telegram свернут", async () => {
  const { container } = render(withFeed({}));
  expect(await screen.findByText(APPLY)).toBeTruthy();
  expect(screen.getByText(/нет ли в них призывов купить, скидок и акций/).textContent).toMatch(/сначала напишите нам, заявку не подавайте/);
  expect(screen.getByText(/после отказа новую Дзен примет только через полгода/)).toBeTruthy();
  await waitFor(() => expect(container.querySelector("[data-dzen-telegram]")!.hasAttribute("open")).toBe(false));
});

it.each<[string, Partial<DzenFeed>, DzenSetup, RegExp]>([
  ["статей и подписчиков мало", { items: 9, ready: false }, { ...DONE, subscribers: 6 }, /осталось: выпустить еще 1 статью, набрать 4 подписчика\./],
  ["новых статей мало", { recent: 1, ready: false }, DONE, /осталось: выпустить еще 2 статьи\./],
  ["статьи с ошибкой", { bad: 2, ready: false }, DONE, /С ошибкой: 2/],
  ["сайт не подтвержден", {}, { ...DONE, site_confirmed: false }, /осталось: подтвердить сайт в Дзене\./],
  ["подписчики не указаны", {}, { ...DONE, subscribers: null }, /осталось: указать число подписчиков\./],
  ["сайт не ответил", { state: "no_data", ready: false }, DONE, /неизвестно/],
  ["ленты в блоге еще нет", { state: "not_found", ready: false }, DONE, /кладет ее в блог сам/],
  ["кириллический адрес", { state: "cyrillic", ready: false }, NONE, /кириллическом адресе/],
  ["блог не подключен", { state: "blog_wait", ready: false }, NONE, /закончите подключение блога/],
  ["сайта нет", { state: "no_site", feed: null, ready: false }, { ...NONE, site: null, via: null }, /Сначала укажите сайт/],
])("%s: заявку не предлагаем, перенос из Telegram открыт", async (_, over, setup, text) => {
  const { container } = render(withFeed(over, setup));
  expect(await screen.findByText(text)).toBeTruthy();
  expect(screen.queryByText(APPLY)).toBeNull();
  expect(container.querySelector("[data-dzen-telegram]")!.hasAttribute("open")).toBe(true);
});

it("свой сайт без ленты: готовое задание с адресом ленты этого сайта", async () => {
  render(withFeed({ state: "not_found", managed: false, feed: "https://kuhni.ru/dzen.xml", ready: false }));
  await screen.findByRole("button", { name: "Скопировать задание" });
  expect(document.querySelector("[data-ai-task] pre")!.textContent).toContain("https://kuhni.ru/dzen.xml");
});

it("WordPress без ленты: обновить плагин, а не нанимать разработчика", async () => {
  render(withFeed({ state: "not_found", managed: false, plugin: true, feed: "https://kuhni.ru/dzen.xml", ready: false }));
  expect((await screen.findByRole("link", { name: "Скачать плагин" })).getAttribute("href")).toMatch(/\/api\/public\/echo-ai-connect\.zip$/);
  expect(screen.queryByRole("button", { name: "Скопировать задание" })).toBeNull();
});

it("метатег: клиент вставил строку, Echo AI поставил, осталось нажать «Проверить» в Дзене", async () => {
  render(withFeed({}, { ...NONE, site: "kuhni.ru", via: "plugin" }));
  const seen = { ...NONE, site: "kuhni.ru", via: "plugin" as const, tag: LINE, tag_seen_at: "2026-12-29T10:00:00Z" };
  api!.saveDzenTag = vi.fn().mockResolvedValue({ ...CHANNEL, setup: seen, check: { found: "seen", problem: null } });
  api!.saveDzenSteps = vi.fn().mockResolvedValue({ ...CHANNEL, setup: { ...seen, site_confirmed: true } });
  await userEvent.click(await screen.findByLabelText("Строка метатега"));
  await userEvent.paste(` ${LINE} `);
  await userEvent.click(screen.getByRole("button", { name: "Поставить на сайт" }));
  expect(await screen.findByText(/Метатег стоит на главной странице kuhni.ru/)).toBeTruthy();
  expect(api!.saveDzenTag).toHaveBeenCalledWith(LINE, "kuhni.ru");
  expect(api!.checkDzenTag).not.toHaveBeenCalled(); // проверка уже была в ответе на сохранение
  await userEvent.click(screen.getByRole("button", { name: "Дзен подтвердил сайт" }));
  expect(await screen.findByText(/Дзен подтвердил сайт kuhni.ru/)).toBeTruthy();
  expect(api!.saveDzenSteps).toHaveBeenCalledWith({ site_confirmed: true, site: "kuhni.ru" });
});

it("чужая строка: понятный отказ, поле остается", async () => {
  render(withFeed({}, NONE));
  api!.saveDzenTag = vi.fn().mockRejectedValue(new ApiRequestError("bad_tag", 422));
  await userEvent.type(await screen.findByLabelText("Строка метатега"), "код");
  await userEvent.click(screen.getByRole("button", { name: "Поставить на сайт" }));
  expect(await screen.findByText(/не похоже на метатег Дзена/)).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>("Строка метатега").value).toBe("код");
});

it("клиент вернулся: сохраненный метатег проверяем сами и один раз", async () => {
  render(withFeed({}, { ...NONE, tag: LINE }));
  expect(await screen.findByText(/появится в течение часа, а если в блоге еще нет статей, то вместе с первой/)).toBeTruthy();
  await waitFor(() => expect(api!.checkDzenTag).toHaveBeenCalledTimes(1));
  await userEvent.click(screen.getByRole("button", { name: "Проверить сайт" }));
  await waitFor(() => expect(api!.checkDzenTag).toHaveBeenCalledTimes(2));
});

it.each([["no_plugin", /обновите плагин Echo AI Connect/], ["forbidden", /WordPress не дал нам записать/], ["failed", /сайт не ответил/], ["no_access", /доступа к WordPress у нас сейчас нет/], ["busy", /идет другая проверка/], ["paused", /временно остановлена/]])("метатег не поставлен (%s): что делать", async (problem, text) => {
  const setup = { ...NONE, via: "plugin" as const, tag: LINE };
  render(withFeed({}, setup));
  api!.checkDzenTag = vi.fn().mockResolvedValue({ ...CHANNEL, setup, check: { found: "absent", problem } });
  expect(await screen.findByText(text)).toBeTruthy();
});

it("сайт без доступа: задание с метатегом тому, кто ведет сайт", async () => {
  render(withFeed({ managed: false, feed: "https://kuhni.ru/dzen.xml" }, { ...NONE, site: "kuhni.ru", via: "manual", tag: LINE }));
  await screen.findByRole("button", { name: "Скопировать задание" });
  expect(document.querySelector("[data-ai-task] pre")!.textContent).toContain(LINE);
});

it("заявка: отправлена, принята, перенос из Telegram просим отключить", async () => {
  render(withFeed({}));
  const at = { status_at: "2026-12-30T10:00:00Z" };
  api!.saveDzenSteps = vi.fn().mockResolvedValueOnce({ ...CHANNEL, setup: { ...DONE, status: "sent", ...at } }).mockResolvedValueOnce({ ...CHANNEL, setup: { ...DONE, status: "accepted", ...at } });
  await userEvent.click(await screen.findByRole("button", { name: "Лента отправлена на проверку" }));
  expect(await screen.findByText(/До ответа перенос из Telegram не трогайте/)).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Дзен принял ленту" }));
  expect(await screen.findByText(/Новые статьи он берет с сайта сам/)).toBeTruthy();
  expect(screen.getByText(/В ленте 10 статей, ошибок нет/)).toBeTruthy();
  expect(screen.getByText(/Иначе выйдут и статья, и анонс о ней/)).toBeTruthy();
  expect(api!.saveDzenSteps).toHaveBeenLastCalledWith({ status: "accepted", site: "blog.kuhni.ru" });
});

it("отказ: дата новой заявки через полгода, посты из Telegram снова нужны", async () => {
  const { container } = render(withFeed({}, { ...DONE, status: "rejected", status_at: "2026-12-30T10:00:00Z" }));
  expect((await screen.findByText(/Дзен отказал/)).textContent).toMatch(/не раньше 30\.06\.2027/);
  expect(container.querySelector("[data-dzen-telegram]")!.hasAttribute("open")).toBe(true);
});

it("отказ: раньше срока подать снова нельзя, ошибочную отметку исправляют в два нажатия", async () => {
  const setup = { ...DONE, status: "rejected" as const, status_at: new Date().toISOString() };
  render(withFeed({}, setup));
  api!.saveDzenSteps = vi.fn().mockResolvedValue({ ...CHANNEL, setup: { ...setup, status: "sent" } });
  await userEvent.click(await screen.findByRole("button", { name: "Отметили по ошибке" }));
  expect(screen.queryByRole("button", { name: "Подать заявку снова" })).toBeNull();
  expect(api!.saveDzenSteps).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Да, отказа не было" }));
  expect(api!.saveDzenSteps).toHaveBeenCalledWith({ status: "sent", site: "blog.kuhni.ru" });
  cleanup();
  render(withFeed({}, { ...setup, status_at: "2020-01-10T10:00:00Z" }));
  expect(await screen.findByRole("button", { name: "Подать заявку снова" })).toBeTruthy();
});

it("лента не прочиталась или статей стало мало: ответ Дзена отметить можно, «не подавайте» уже не говорим", async () => {
  const setup = { ...DONE, status: "sent" as const, status_at: "2026-12-30T10:00:00Z" };
  const view = withFeed({}, setup);
  vi.mocked(api!.getDzenFeed).mockRejectedValue(new Error("сбой"));
  render(view);
  expect(await screen.findByRole("button", { name: "Дзен принял ленту" })).toBeTruthy();
  cleanup();
  render(withFeed({ recent: 1, ready: false }, setup));
  expect(await screen.findByRole("button", { name: "Дзен отказал" })).toBeTruthy();
  expect(screen.queryByText(/не подавайте/)).toBeNull();
});

it("сайт закрыт от нашей проверки: клиент сам отмечает, что Дзен его подтвердил", async () => {
  const setup: DzenSetup = { ...NONE, via: "manual", tag: LINE };
  render(withFeed({}, setup));
  api!.checkDzenTag = vi.fn().mockResolvedValue({ ...CHANNEL, setup, check: { found: "no_data", problem: null } });
  api!.saveDzenSteps = vi.fn().mockResolvedValue({ ...CHANNEL, setup: { ...setup, site_confirmed: true } });
  expect(await screen.findByText(/Прочитать главную страницу сайта не вышло/)).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Дзен уже подтвердил сайт" }));
  expect(await screen.findByText(/Дзен подтвердил сайт blog.kuhni.ru/)).toBeTruthy();
});

it("блог без статей еще не открывается: метатег появится с первой статьей, а не «сайт не читается»", async () => {
  const setup = { ...NONE, tag: LINE };
  render(withFeed({}, setup));
  api!.checkDzenTag = vi.fn().mockResolvedValue({ ...CHANNEL, setup, check: { found: "no_data", problem: null } });
  await waitFor(() => expect(api!.checkDzenTag).toHaveBeenCalled());
  expect(await screen.findByText(/если в блоге еще нет статей, то вместе с первой/)).toBeTruthy();
  expect(screen.queryByText(/Прочитать главную страницу/)).toBeNull();
});

it("другая строка не подошла: набранное остается, отмена возвращает прежнюю", async () => {
  render(withFeed({}, { ...NONE, tag: LINE }));
  api!.saveDzenTag = vi.fn().mockRejectedValue(new ApiRequestError("bad_tag", 422));
  await userEvent.click(await screen.findByRole("button", { name: "Вставить другую строку" }));
  await userEvent.type(screen.getByLabelText("Строка метатега"), "код");
  await userEvent.click(screen.getByRole("button", { name: "Поставить на сайт" }));
  expect(await screen.findByText(/не похоже на метатег Дзена/)).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>("Строка метатега").value).toBe("код");
  await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
  expect(await screen.findByText(/появится в течение часа/)).toBeTruthy();
});

it("запрос проверки упал: «записан на сайт» не говорим", async () => {
  render(withFeed({}, { ...NONE, via: "plugin", tag: LINE }));
  api!.checkDzenTag = vi.fn().mockRejectedValue(new Error("сбой"));
  expect(await screen.findByText(/Метатег сохранен. Нажмите «Проверить сайт»/)).toBeTruthy();
  expect(screen.queryByText(/записан на сайт/)).toBeNull();
});

it("участник проекта шаги видит, но ничего не меняет", async () => {
  api = { me: vi.fn().mockResolvedValue({ ...user, membership_role: "member" }) } as unknown as Api;
  render(withFeed({}, { ...NONE, tag: LINE }));
  expect(await screen.findByText(/Сайт подтверждает владелец проекта/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Сохранить|Поставить/ })).toBeNull();
  expect(api!.checkDzenTag).not.toHaveBeenCalled();
});

it("канал не назван: сайт не проверяем", async () => {
  const view = tree("active:kuhni", vi.fn().mockResolvedValue({ url: null, telegram: "kuhni" }));
  api!.getDzenFeed = vi.fn();
  render(view);
  expect(await screen.findByText(/Укажите адрес канала/)).toBeTruthy();
  expect(api!.getDzenFeed).not.toHaveBeenCalled();
});

it("адрес канала убрали: перенос из Telegram снова открыт", async () => {
  const { container } = render(withFeed({}));
  api!.removeDzenAccess = vi.fn().mockResolvedValue({ url: null, telegram: "kuhni" });
  await screen.findByText(APPLY);
  await userEvent.click(screen.getByRole("button", { name: "Убрать адрес" }));
  await waitFor(() => expect(container.querySelector("[data-dzen-telegram]")!.hasAttribute("open")).toBe(true));
  expect(screen.queryByText(APPLY)).toBeNull();
});

it("проверка не удалась: можно повторить", async () => {
  const view = withFeed({});
  vi.mocked(api!.getDzenFeed).mockRejectedValueOnce(new Error("сбой"));
  render(view);
  await userEvent.click(await screen.findByRole("button", { name: "Проверить ленту еще раз" }));
  expect(await screen.findByText(APPLY)).toBeTruthy();
});

it("ответ сервера: незнакомое состояние и чужая схема адреса готовности не дают", () => {
  expect(normalizeDzenFeed({ ...FEED, state: "new" })).toMatchObject({ state: "no_data", ready: false });
  expect(normalizeDzenFeed({ ...FEED, feed: "javascript:alert(1)" })).toMatchObject({ feed: null, ready: false });
  expect(normalizeDzenFeed(FEED)).toEqual(FEED);
});

it("ответ сервера о шагах: незнакомое не принимаем", () => {
  expect(normalizeDzen({ ...CHANNEL, setup: DONE })).toEqual({ ...CHANNEL, setup: DONE, repo: null });
  expect(normalizeDzen({ ...CHANNEL, setup: { ...DONE, via: "x", status: "y", subscribers: "12" }, check: { found: "z", problem: "q" } })).toEqual({
    ...CHANNEL, repo: null, setup: { ...DONE, via: null, subscribers: null }, check: { found: "no_data", problem: null } });
});

it("шаг 1 помогает оформить канал, приглашение видно, пока подписчиков нет десяти", async () => {
  render(withFeed({}, { ...DONE, subscribers: 6 }));
  expect(await screen.findByText(/^Название, описание и картинка/)).toBeTruthy();
  expect(await screen.findByText("Первые 10 подписчиков")).toBeTruthy();
  cleanup();
  render(withFeed({}, { ...DONE, subscribers: 10 }));
  expect(await screen.findByText(/^Название, описание и картинка/)).toBeTruthy();
  expect(screen.queryByText("Первые 10 подписчиков")).toBeNull();
});

// ---------- лента файлом в репозитории сайта (Issue #1938) ----------
const OFFER: DzenRepo = { state: "offer", reason: null, path: "public/dzen.xml", pull: null };
const withRepo = (repo: DzenRepo, over: Partial<DzenFeed> = { state: "not_found" }) => {
  const setup: DzenSetup = { ...DONE, site: "kuhni.ru", via: "manual" };
  const view = withFeed({ managed: false, feed: "https://kuhni.ru/dzen.xml", ready: false, ...over }, setup);
  api!.getDzenAccess = vi.fn().mockResolvedValue({ ...CHANNEL, setup, repo });
  api!.allowDzenRepo = vi.fn().mockResolvedValue({ ...CHANNEL, setup, repo: { ...OFFER, state: "work" } });
  api!.forbidDzenRepo = vi.fn().mockResolvedValue({ ...CHANNEL, setup, repo: OFFER });
  return view;
};
const ALLOW = { name: "Разрешить и поставить ленту" }, OFF = { name: "Выключить обновление ленты" };

it("сайт из GitHub: владелец читает условия и разрешает поставить ленту", async () => {
  render(withRepo(OFFER));
  expect(await screen.findByText(/Добавим в репозиторий один файл, public\/dzen\.xml/)).toBeTruthy();
  expect(screen.getByText(/Если основная ветка защищена, их принимаете вы/)).toBeTruthy();
  expect(screen.getByText("Поставить ленту без нас")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", ALLOW));
  expect(api!.allowDzenRepo).toHaveBeenCalledWith("2026-12-29.1", "kuhni.ru");
  expect(await screen.findByText(/Готовим файл ленты/)).toBeTruthy();
  await userEvent.click(screen.getByRole("button", OFF));
  expect(await screen.findByRole("button", ALLOW)).toBeTruthy();
});

it.each<[string, Partial<DzenRepo>, Partial<DzenFeed>, RegExp, boolean]>([
  ["запрос ждет владельца", { state: "wait", pull: "https://github.com/acme/site/pull/7" }, { state: "not_found" }, /примите его на GitHub/, false],
  ["файл слит, сайт собирается", { state: "placed" }, { state: "not_found" }, /Ждем, когда сайт соберется/, false],
  ["лента на сайте", { state: "placed" }, { state: "ok" }, /Ленту обновляет Echo AI: файл public/, false],
  ["сайт не показывает файл", { state: "placed", reason: "not_live" }, { state: "not_found" }, /больше двух суток/, false],
  ["доступ сломан, лента жива", { state: "placed", reason: "no_access" }, { state: "ok" }, /Доступ к репозиторию не работает/, false],
  ["проект на паузе", { state: "work", reason: "paused" }, { state: "not_found" }, /Обслуживание проекта приостановлено/, false],
  ["ждем проверок GitHub", { state: "work", reason: "checks" }, { state: "not_found" }, /пройдут проверки вашего репозитория/, false],
  ["выключили, файл стоит", { state: "off" }, { state: "ok" }, /больше не обновляется/, true],
  ["нет папки", { state: "stopped", reason: "no_folder" }, { state: "not_found" }, /нет папки public/, true],
  ["статей еще нет", { state: "work", reason: "no_articles" }, { state: "not_found" }, /когда выйдет первая статья/, false],
  ["файл изменили", { state: "stopped", reason: "changed" }, { state: "ok" }, /изменили без нас/, true],
  ["незнакомая причина", { state: "stopped", reason: "new" }, { state: "ok" }, /Лента остановлена/, true],
])("лента в репозитории, %s", async (_, repo, over, text, again) => {
  render(withRepo({ ...OFFER, ...repo }, { items: 3, ...over }));
  expect(await screen.findByText(text)).toBeTruthy();
  expect(!!screen.queryByRole("button", ALLOW)).toBe(again);
  expect(!!screen.queryByRole("button", OFF)).toBe(!again);
  expect(!!screen.queryByText(/Ленту мы обновляем сами/)).toBe(!again); // остановленную сами не обновляем
  if (repo.pull) expect(screen.getByRole("link", { name: "открыть запрос" }).getAttribute("href")).toBe(repo.pull);
});

it.each<[string, DzenRepo, Partial<DzenFeed>, boolean]>([
  ["нет папки для файлов", { ...OFFER, state: "stopped", reason: "no_folder" }, { state: "not_found" }, true],
  ["своя лента сломана", OFFER, { state: "broken" }, false],
])("сами пока не поставим (%s): задание тому, кто ведет сайт", async (_, repo, over, again) => {
  render(withRepo(repo, over));
  expect(await screen.findByRole("button", { name: "Скопировать задание" })).toBeTruthy();
  expect(screen.queryByText("Поставить ленту без нас")).toBeNull();
  expect(!!screen.queryByRole("button", ALLOW)).toBe(again);
});

it("своя лента уже работает: ничего не предлагаем", async () => {
  render(withRepo(OFFER, { state: "ok", ready: true }));
  await screen.findByText(APPLY);
  expect(screen.queryByRole("button", ALLOW)).toBeNull();
});

it("участник условия видит, но разрешить не может", async () => {
  api = { me: vi.fn().mockResolvedValue({ ...user, membership_role: "member" }) } as unknown as Api;
  render(withRepo(OFFER));
  expect(await screen.findByText(/Добавим в репозиторий один файл/)).toBeTruthy();
  expect(screen.queryByRole("button", ALLOW)).toBeNull();
});

it("клиент вошел в кабинет сотрудника: разрешает он, сотрудник может только выключить", async () => {
  const staff = () => { api = { me: vi.fn().mockResolvedValue({ ...user, decides: false }) } as unknown as Api; };
  staff();
  render(withRepo(OFFER));
  expect(await screen.findByText(/Разрешить может только клиент/)).toBeTruthy();
  expect(screen.queryByRole("button", ALLOW)).toBeNull();
  cleanup();
  staff();
  render(withRepo({ ...OFFER, state: "placed" }, { state: "ok" }));
  await userEvent.click(await screen.findByRole("button", OFF));
  expect(await screen.findByText(/Файл остался на сайте/)).toBeTruthy();
});

it("«Проверить ленту» обновляет и состояние файла", async () => {
  render(withRepo({ ...OFFER, state: "work" }));
  await screen.findByText(/Готовим файл ленты/);
  api!.getDzenAccess = vi.fn().mockResolvedValue({ ...CHANNEL, setup: { ...DONE, site: "kuhni.ru", via: "manual" }, repo: { ...OFFER, state: "placed" } });
  await userEvent.click(screen.getByRole("button", { name: "Проверить ленту еще раз" }));
  expect(await screen.findByText(/Ждем, когда сайт соберется/)).toBeTruthy();
});

it("ответ сервера о репозитории: незнакомое состояние и чужой адрес не принимаем", () => {
  const repo = (raw: unknown) => normalizeDzen({ ...CHANNEL, setup: DONE, repo: raw }).repo;
  expect(repo({ ...OFFER, version: "x" })).toEqual(OFFER);
  expect(repo({ ...OFFER, state: "new" })).toBeNull();
  expect(repo({ ...OFFER, state: "wait", pull: "https://github.com/acme/site/pull/7" })!.pull).toBe("https://github.com/acme/site/pull/7");
  expect(repo({ ...OFFER, state: "wait", pull: "https://github.com.evil.example/a/b/pull/7" })!.pull).toBeNull();
});
