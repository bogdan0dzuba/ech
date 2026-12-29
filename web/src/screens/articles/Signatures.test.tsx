import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { ApiRequestError, type Api, type ChannelSignatures } from "../../api/types";
import { CALL_ERROR } from "./PostCall";
import { SignatureDialog } from "./Signatures";

const BOT = { id: "s1", name: "Вопросы в бот", text: "Вопросы можно задать в боте @kuhni_bot" };
const SITE = { id: "s2", name: "Больше на сайте", text: "Больше примеров на сайте kuhni.ru" };
const net = (extra: Partial<ChannelSignatures> = {}): ChannelSignatures => ({ channel: "tg", on: true, to_dzen: false, templates: [BOT, SITE], rule: null, ...extra });
const RULE = { text: BOT.text, every: 3, template: "s1" };

function show(list: ChannelSignatures[], over: Partial<Api> = {}, props: Partial<Parameters<typeof SignatureDialog>[0]> = {}) {
  const api = { getSignatures: vi.fn(async () => list), saveSignature: vi.fn(async () => list), stopSignature: vi.fn(async () => list), deleteSignature: vi.fn(async () => list), ...over };
  const onClose = vi.fn(), onSaved = vi.fn();
  render(<ApiProvider api={api as unknown as Api}><MemoryRouter><SignatureDialog onClose={onClose} onSaved={onSaved} {...props} /></MemoryRouter></ApiProvider>);
  return { api, onClose, onSaved };
}
const field = (name: string) => screen.findByLabelText(name) as Promise<HTMLInputElement>;
const on = () => [...document.querySelectorAll(".sign-plan li[data-on=true]")].map((x) => Number(x.textContent));

describe("подписи и призывы", () => {
  it("правило сети видно сразу: какая подпись, как часто, в каких постах", async () => {
    show([net({ rule: RULE })]);
    expect((await field("Название")).value).toBe(BOT.name);
    expect((await field("Добавлять автоматически")).value).toBe("3");
    expect(screen.getByText(/Сейчас сама ставится в каждый третий пост: «Вопросы в бот»/)).toBeTruthy();
    expect(screen.getByText("Подпись в 3 из 10 постов")).toBeTruthy();
    expect(on()).toEqual([3, 6, 9]);
    await userEvent.selectOptions(await field("Добавлять автоматически"), "5");
    expect(on()).toEqual([5, 10]);
    await userEvent.selectOptions(await field("Добавлять автоматически"), "0");
    expect(on()).toEqual([]);
  });

  it("новая подпись сохраняется с именем, текстом и частотой", async () => {
    const { api, onClose, onSaved } = show([net({ templates: [] })]);
    const save = await screen.findByRole("button", { name: "Сохранить" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await userEvent.type(await field("Название"), "Бот");
    await userEvent.type(await field("Текст подписи"), "Пишите в бот @kuhni_bot");
    await userEvent.selectOptions(await field("Добавлять автоматически"), "1");
    await userEvent.click(save);
    expect(api.saveSignature).toHaveBeenCalledWith("tg", { id: null, name: "Бот", text: "Пишите в бот @kuhni_bot", every: 1 });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(onSaved).toHaveBeenCalled();
  });

  it("другая подпись заменит правило, об этом сказано до сохранения", async () => {
    const { api } = show([net({ rule: RULE })]);
    await userEvent.selectOptions(await field("Сохраненные подписи"), "s2");
    expect((await field("Добавлять автоматически")).value).toBe("0"); // эта подпись сама не ставится
    expect(screen.queryByText(/Заменит правило/)).toBeNull();
    await userEvent.selectOptions(await field("Добавлять автоматически"), "5");
    expect(screen.getByText(/Заменит правило «Вопросы в бот»/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    expect(api.saveSignature).toHaveBeenCalledWith("tg", { id: "s2", name: SITE.name, text: SITE.text, every: 5 });
  });

  it("правило без имени: текст на месте, его можно сохранить под именем", async () => {
    show([net({ templates: [], rule: { text: "Прежний призыв", every: 1, template: null } })]);
    expect((await field("Текст подписи")).value).toBe("Прежний призыв");
    expect((await field("Название")).value).toBe("");
    expect((await field("Добавлять автоматически")).value).toBe("1");
  });

  it.each([["0", 1], ["1", 0]])("правило без имени, выбрали «%s»: «только вручную» его выключает", async (every, stops) => {
    const { api, onClose } = show([net({ templates: [], rule: { text: "Прежний призыв", every: 1, template: null } })]);
    await userEvent.type(await field("Название"), "Призыв");
    await userEvent.type(await field("Текст подписи"), " наш");
    await userEvent.selectOptions(await field("Добавлять автоматически"), every);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(api.saveSignature).toHaveBeenCalledWith("tg", { id: null, name: "Призыв", text: "Прежний призыв наш", every: Number(every) });
    expect(api.stopSignature).toHaveBeenCalledTimes(stops);
  });

  it("«Выключить» и «Удалить» оставляют окно открытым и показывают новое состояние", async () => {
    const { api, onClose } = show([net({ rule: RULE })], { stopSignature: vi.fn(async () => [net()]), deleteSignature: vi.fn(async () => [net({ templates: [SITE] })]) });
    await userEvent.click(await screen.findByRole("button", { name: "Выключить" }));
    expect(api.stopSignature).toHaveBeenCalledWith("tg");
    await waitFor(() => expect(screen.queryByText(/Сейчас сама ставится/)).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: "Удалить" }));
    expect(api.deleteSignature).toHaveBeenCalledWith("tg", "s1");
    await waitFor(async () => expect((await field("Название")).value).toBe(SITE.name));
    expect(onClose).not.toHaveBeenCalled();
  });

  it("другая сеть показывает свои подписи", async () => {
    show([net({ rule: RULE }), net({ channel: "vk", templates: [], on: false })]);
    const box = await field("Площадка");
    expect(within(box).getAllByRole("option").map((o) => o.textContent)).toEqual(["Telegram", "ВКонтакте (посты сейчас не выходят)"]);
    await userEvent.selectOptions(box, "vk");
    expect((await field("Название")).value).toBe("");
    expect(screen.queryByText(/Сейчас сама ставится/)).toBeNull();
    expect(document.body.textContent).not.toContain("в этой сети она нарушает закон"); // во ВКонтакте об услугах можно
  });

  it("набранное и не сохраненное переживает смену площадки и подписи", async () => {
    show([net({ channel: "site", templates: [] }), net({ channel: "vk" })]);
    await userEvent.type(await field("Название"), "Бот");
    await userEvent.type(await field("Текст подписи"), "Пишите в бот");
    await userEvent.selectOptions(await field("Добавлять автоматически"), "5");
    await userEvent.selectOptions(await field("Площадка"), "vk");
    expect((await field("Название")).value).toBe(BOT.name);
    await userEvent.click(screen.getByRole("button", { name: "+ Создать" }));
    await userEvent.type(await field("Название"), "Группа");
    await userEvent.selectOptions(await field("Сохраненные подписи"), "s2");
    await userEvent.click(screen.getByRole("button", { name: "+ Создать" }));
    expect((await field("Название")).value).toBe("Группа");
    await userEvent.selectOptions(await field("Площадка"), "site");
    expect((await field("Название")).value).toBe("Бот");
    expect((await field("Текст подписи")).value).toBe("Пишите в бот");
    expect((await field("Добавлять автоматически")).value).toBe("5");
    await userEvent.selectOptions(await field("Площадка"), "vk");
    expect((await field("Название")).value).toBe("Группа");
  });

  it.each([["call_sale"], ["call_pitch"], ["template_twice"], ["call_links"]])("отказ %s объясняется словами, текст остается", async (code) => {
    const { onClose } = show([net()], { saveSignature: vi.fn().mockRejectedValue(new ApiRequestError(code, 400)) });
    await userEvent.click(await screen.findByRole("button", { name: "Сохранить" }));
    expect((await screen.findByRole("alert")).textContent).toContain(CALL_ERROR[code]);
    expect((await field("Текст подписи")).value).toBe(BOT.text);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("сетей нет: зовем подключить; список не загрузился: сказано об этом", async () => {
    show([]);
    expect((await screen.findByRole("link", { name: "Подключите Telegram или ВКонтакте" })).getAttribute("href")).toBe("/connect");
    show([], { getSignatures: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(await screen.findByRole("alert")).toBeTruthy();
  });

  it("«Только здесь» есть у поста и только для его сети", async () => {
    const onHere = vi.fn(async () => ({}));
    show([net(), net({ channel: "vk" })], {}, { channel: "vk", onHere });
    expect((await field("Площадка")).value).toBe("vk");
    await userEvent.selectOptions(await field("Площадка"), "tg");
    expect(screen.queryByRole("button", { name: "Только здесь" })).toBeNull();
    await userEvent.selectOptions(await field("Площадка"), "vk");
    await userEvent.click(screen.getByRole("button", { name: "Только здесь" }));
    expect(onHere).toHaveBeenCalledWith(BOT.text);
  });
});
