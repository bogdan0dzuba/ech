import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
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
