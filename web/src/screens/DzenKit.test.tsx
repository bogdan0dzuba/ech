import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { normalizeDzenAvatar } from "../api/client";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { DzenKit } from "./DzenKit";
import { channelDescription, channelHandles, channelNames, DZEN_DESCRIPTION_MAX } from "./dzenKitText";

afterEach(cleanup);
const user: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "lida-ai.ru", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: { url: "https://lida-ai.ru/" } as Me["site"],
};
const KIT = /^Название, описание и картинка/;
const PNG = "data:image/png;base64,AAAA";
const brief = { data: { company: "Поиск клиентов для бизнеса", services: "- Базы компаний\n- Рассылки", regions: "Россия" }, updated_at: null };

function show(channel: string | null, over: Partial<Api> = {}) {
  const api = { me: vi.fn().mockResolvedValue(user), getBrief: vi.fn().mockResolvedValue(brief),
    getDzenAvatar: vi.fn().mockResolvedValue({ image: PNG, source: "site" }), ...over } as unknown as Api;
  const Ready = () => (useSession().state.status === "ready" ? <DzenKit channel={channel} /> : null);
  render(<MemoryRouter><ApiProvider api={api}><SessionProvider><Ready /></SessionProvider></ApiProvider></MemoryRouter>);
  return api;
}

it("без адреса канала оформление собрано из анкеты, приглашения нет", async () => {
  const actor = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, "writeText");
  const api = show(null);
  await actor.click(await screen.findByText(KIT));
  expect(api.getBrief).toHaveBeenCalledTimes(1);
  expect((await screen.findByLabelText<HTMLInputElement>("Название канала")).value).toBe("Lida AI");
  expect(screen.getByLabelText<HTMLTextAreaElement>("Описание").value).toBe("Поиск клиентов для бизнеса. Услуги: Базы компаний, Рассылки. Регионы: Россия.");
  expect(screen.getByText("lida_ai")).toBeTruthy();
  expect((await screen.findByRole("link", { name: "Скачать картинку" })).getAttribute("href")).toBe(PNG);
  await actor.click(screen.getByRole("button", { name: "Lida AI | Поиск клиентов для бизнеса" }));
  await actor.click(screen.getByRole("button", { name: "Скопировать: название" }));
  expect(write).toHaveBeenLastCalledWith("Lida AI | Поиск клиентов для бизнеса");
  expect(screen.queryByText("Первые 10 подписчиков")).toBeNull();
});

it("канал сохранен: ссылка, текст, QR и «Поделиться», чужой сайт за картинкой не читаем до раскрытия", async () => {
  const share = vi.fn().mockRejectedValue(new Error("отменено"));
  const actor = userEvent.setup();
  Object.defineProperty(navigator, "share", { configurable: true, value: share });
  const write = vi.spyOn(navigator.clipboard, "writeText");
  const api = show("https://dzen.ru/lida_ai");
  await screen.findByText("Первые 10 подписчиков");
  expect(api.getDzenAvatar).not.toHaveBeenCalled();
  expect(screen.getByRole("img", { name: "QR-код канала", hidden: true })).toBeTruthy();
  await actor.click(screen.getByRole("button", { name: "Скопировать ссылку: ссылка на канал" }));
  expect(write).toHaveBeenLastCalledWith("https://dzen.ru/lida_ai");
  await actor.click(screen.getByRole("button", { name: "Поделиться" }));
  expect(share).toHaveBeenCalledWith({ text: expect.stringContaining("«Lida AI» в Дзене") });
  expect(share.mock.calls[0][0].text).toContain("https://dzen.ru/lida_ai");
  Reflect.deleteProperty(navigator, "share");
});

it("анкету и картинку прочитать не вышло: название и адрес остаются", async () => {
  const fail = vi.fn().mockRejectedValue(new Error("сеть"));
  show(null, { getBrief: fail, getDzenAvatar: fail });
  await userEvent.click(await screen.findByText(KIT));
  expect((await screen.findByLabelText<HTMLInputElement>("Название канала")).value).toBe("Lida AI");
  expect(screen.getByLabelText<HTMLTextAreaElement>("Описание").value).toBe("");
  expect(await screen.findByText(/Картинку подготовить не вышло/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "«О компании»" })).toBeNull();
});

it("описание не длиннее предела и без ссылок, почты и телефонов", () => {
  const long = "Делаем кухни на заказ. ".repeat(30);
  expect(channelDescription(long, "", "Челябинск").length).toBeLessThanOrEqual(DZEN_DESCRIPTION_MAX);
  expect(channelDescription("кухни ".repeat(100), "", "").length).toBeLessThanOrEqual(DZEN_DESCRIPTION_MAX);
  expect(channelDescription("кухни ".repeat(100), "", "")).toMatch(/^Кухни .*кухни\.$/);
  expect(channelDescription("Кухни. Пишите на a@b.ru, звоните +7 (900) 123-45-67, смотрите https://x.ru/ и www.y.ru", "", ""))
    .toBe("Кухни. Пишите на, звоните, смотрите и.");
  expect(channelDescription("", "1. Замер; 2) Монтаж", "")).toBe("Услуги: Замер, Монтаж.");
  expect(channelDescription("Кухни с 2010-2026. t.me/kuhni, kuhni.ru, +375 29 123-45-67, 8 35163 2-00-00", "", "")).toBe("Кухни с 2010-2026.,,,.");
  expect(channelDescription("Кухни, 8.900.123.45.67", "", "")).not.toMatch(/\d/);
  const started = Date.now();
  channelDescription("a@".repeat(2500), "a.".repeat(2500), "");
  channelDescription("1 ".repeat(2500), "a".repeat(5000), "");
  expect(Date.now() - started).toBeLessThan(3000);
});

it("названия и короткие адреса", () => {
  expect(channelNames("Кухни Дома", "Мебель на заказ, монтаж. Работаем с 2010 года", "Кухни"))
    .toEqual(["Кухни Дома", "Кухни Дома | Мебель на заказ, монтаж", "Кухни Дома | Кухни"]);
  expect(channelNames("www.kuhni.ru", "", "")).toEqual(["Kuhni"]);
  expect(channelNames("kuhni.com.ru", "", "")).toEqual(["Kuhni"]);
  expect(channelNames("К".repeat(80), "Мебель", "")).toEqual(["К".repeat(80)]);
  expect(channelNames("ВентПром", "ВентПром, вентиляция для складов", "")).toEqual(["ВентПром", "ВентПром | Вентиляция для складов"]);
  expect(channelHandles("Кухни Дома", "https://kd.ru/")).toEqual(["kuhni_doma", "kuhnidoma", "kd_blog"]);
  expect(channelHandles("Проект", "https://xn--e1afmkfd.xn--p1ai/")).toEqual(["proekt", "proekt_blog"]);
  expect(channelHandles("—", null)).toEqual([]);
});

it("вместо картинки только PNG строкой data:", () => {
  expect(() => normalizeDzenAvatar({ image: "https://x/1.png" })).toThrow();
  expect(normalizeDzenAvatar({ image: PNG, source: "?" })).toEqual({ image: PNG, source: "letters" });
});
