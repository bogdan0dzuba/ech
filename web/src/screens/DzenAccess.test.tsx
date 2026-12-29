import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeDzenFeed } from "../api/client";
import type { Api, DzenFeed, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { DzenAccess } from "./DzenAccess";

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
  await act(async () => { wait[1]({ url: "https://dzen.ru/kuhni", telegram: "kuhni" }); });
  await act(async () => { wait[0]({ url: "https://dzen.ru/kuhni", telegram: null }); });
  expect(screen.queryByText(/Сначала подключите открытый/)).toBeNull();
  expect(screen.getByRole("link", { name: "@kuhni" })).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>("Адрес канала в Дзене").value).toBe("https://dzen.ru/kuhni");
});

it("первая загрузка не удалась, ответ принесла смена Telegram: сохраненный адрес в поле, ошибки нет", async () => {
  const getDzenAccess = vi.fn().mockRejectedValueOnce(new Error("сбой")).mockResolvedValue({ url: "https://dzen.ru/kuhni", telegram: "kuhni" });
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
  await act(async () => { settle!.ok({ url: "https://dzen.ru/kuhni", telegram: "kuhni" }); });
  expect(field.value).toBe("https://dzen.ru/kuhni");
  expect(screen.getByRole("link", { name: "@novyj" })).toBeTruthy();
});

const FEED: DzenFeed = { feed: "https://blog.kuhni.ru/dzen.xml", managed: true, plugin: false, state: "ok", items: 10, recent: 3, bad: 0, ready: true, need: { items: 10, recent: 3, subscribers: 10 } };
const withFeed = (over: Partial<DzenFeed>) => {
  const view = tree("active:kuhni", vi.fn().mockResolvedValue({ url: "https://dzen.ru/kuhni", telegram: "kuhni" }));
  api!.getDzenFeed = vi.fn().mockResolvedValue({ ...FEED, ...over });
  api!.sitePluginUrl = () => "https://api.example/api/public/echo-ai-connect.zip";
  return view;
};
const APPLY = /вставьте адрес ленты/;

it("лента готова: шаги заявки, предупреждение об отказе, перенос из Telegram свернут", async () => {
  const { container } = render(withFeed({}));
  expect(await screen.findByText(APPLY)).toBeTruthy();
  expect(screen.getByText(/нет ли в них призывов купить, скидок и акций/).textContent).toMatch(/сначала напишите нам, заявку не подавайте/);
  expect(screen.getByText(/после отказа новую заявку Дзен примет только через 6 месяцев/)).toBeTruthy();
  expect(container.querySelector("[data-dzen-telegram]")!.hasAttribute("open")).toBe(false);
});

it.each<[string, Partial<DzenFeed>, RegExp]>([
  ["статей мало", { items: 4, ready: false }, /Статей в ленте: 4, нужно 10/],
  ["статьи с ошибкой", { bad: 2, ready: false }, /С ошибкой: 2, нужно 0/],
  ["сайт не ответил", { state: "no_data", ready: false }, /неизвестно/],
  ["ленты в блоге еще нет", { state: "not_found", ready: false }, /кладет ее в блог сам/],
  ["кириллический адрес", { state: "cyrillic", ready: false }, /кириллическом адресе/],
  ["блог не подключен", { state: "blog_wait", ready: false }, /закончите подключение блога/],
  ["сайта нет", { state: "no_site", feed: null, ready: false }, /Сначала укажите сайт/],
])("%s: заявку не предлагаем, перенос из Telegram открыт", async (_, over, text) => {
  const { container } = render(withFeed(over));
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

it("WordPress с готовой лентой: метатег клиент вставляет сам в настройках плагина", async () => {
  render(withFeed({ managed: false, plugin: true, feed: "https://kuhni.ru/dzen.xml" }));
  expect(await screen.findByText(/«Echo AI Connect», «Канал в Дзене»/)).toBeTruthy();
  cleanup();
  render(withFeed({ managed: false, plugin: true, feed: "https://kuhni.ru/blog/dzen.xml" }));
  expect(await screen.findByText(/тому, кто ведет сайт: ее ставят на главную/)).toBeTruthy();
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
  await userEvent.click(await screen.findByRole("button", { name: "Проверить еще раз" }));
  expect(await screen.findByText(APPLY)).toBeTruthy();
});

it("ответ сервера: незнакомое состояние и чужая схема адреса готовности не дают", () => {
  expect(normalizeDzenFeed({ ...FEED, state: "new" })).toMatchObject({ state: "no_data", ready: false });
  expect(normalizeDzenFeed({ ...FEED, feed: "javascript:alert(1)" })).toMatchObject({ feed: null, ready: false });
  expect(normalizeDzenFeed(FEED)).toEqual(FEED);
});
