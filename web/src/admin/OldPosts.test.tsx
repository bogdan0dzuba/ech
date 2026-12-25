import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoOldEdit, demoOldPosts } from "../api/mockOldPosts";
import { ApiRequestError, type Api, type SiteEditState } from "../api/types";
import OldPostsPanel from "./OldPosts";

const offer = demoOldEdit({ id: "p1", status: "proposed", can_approve: true, can_reject: true, can_rollback: false });

function show(first: SiteEditState, over: Record<string, unknown> = {}) {
  const own = { getOldPosts: vi.fn(async () => first), proposeOldPost: vi.fn(async () => demoOldPosts({ edits: [offer] })), actOldPost: vi.fn(async () => demoOldPosts()), ...over };
  const clientOldPosts = vi.fn(() => own);
  render(<MemoryRouter><ApiProvider api={{ clientOldPosts } as unknown as Api}><OldPostsPanel clientId="c1" /></ApiProvider></MemoryRouter>);
  return { own, clientOldPosts };
}
const fill = (label: RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("Старые записи WordPress в карточке клиента", () => {
  it("адрес и новое значение дают предпросмотр, согласие относится к показанному", async () => {
    const { own, clientOldPosts } = show(demoOldPosts({ edits: [] }));
    const button = (await screen.findByRole("button", { name: "Показать предпросмотр" })) as HTMLButtonElement;
    expect(clientOldPosts).toHaveBeenCalledWith("c1");
    expect(button.disabled).toBe(true);
    fill(/Адрес записи/, "https://example.ru/kak-vybrat-kuhnyu/");
    fill(/Что менять/, "excerpt");
    fill(/Новое значение \(до 500/, "Размеры на одном листе");
    fireEvent.click(button);
    await waitFor(() => expect(own.proposeOldPost).toHaveBeenCalledWith({ url: "https://example.ru/kak-vybrat-kuhnyu/", field: "excerpt", value: "Размеры на одном листе" }));
    expect((await screen.findByTestId("edit-before")).textContent).toBe("Кухни");
    fireEvent.click(screen.getByRole("button", { name: "Согласовать и записать на сайт" }));
    await waitFor(() => expect(own.actOldPost).toHaveBeenCalledWith(offer, "approve"));
    fireEvent.click(await screen.findByRole("button", { name: "Откатить" }));
    await waitFor(() => expect(own.actOldPost).toHaveBeenLastCalledWith(expect.objectContaining({ id: "o1" }), "rollback"));
  });

  it.each([
    [{ available: false, reason: "no_access" }, "Нет действующего доступа к WordPress"],
    [{ old: { open: false, enabled: true, allowed: true } }, "Администратор сайта ставит отметку в плагине"],
    [{ old: { open: true, enabled: false, allowed: false } }, "Правка старых записей у клиента выключена"],
    [{ old: { open: true, enabled: true, allowed: false } }, "Правка старых записей у клиента выключена"],
  ] as [Partial<SiteEditState>, string][])("чего не хватает, видно до предпросмотра: %o", async (over, text) => {
    show(demoOldPosts({ edits: [offer], ...over }));
    expect((await screen.findByRole("status")).textContent).toContain(text);
    expect(screen.queryByRole("button", { name: "Показать предпросмотр" })).toBeNull();
  });

  it("отказ сервера понятен, введенное не теряется, список перечитан", async () => {
    const { own } = show(demoOldPosts({ edits: [] }), { proposeOldPost: vi.fn(async () => { throw new ApiRequestError("no_right", 409); }) });
    await screen.findByRole("button", { name: "Показать предпросмотр" });
    fill(/Адрес записи/, "https://example.ru/a/");
    fill(/Новое значение/, "Новый");
    fireEvent.click(screen.getByRole("button", { name: "Показать предпросмотр" }));
    expect(await screen.findByText(/администратор сайта не поставил отметку в плагине/)).toBeTruthy();
    expect((screen.getByLabelText(/Новое значение/) as HTMLTextAreaElement).value).toBe("Новый");
    expect(own.getOldPosts).toHaveBeenCalledTimes(2);
  });

  it("внутренняя ссылка: вместо текста адрес страницы, в предпросмотре видны слова ссылки и куда она ведет", async () => {
    const link = { url: "https://example.ru/dostavka/", title: "Доставка", words: "доставка кухни", before: "В цену входит ", after: " по городу.", line: false };
    const offered = demoOldEdit({ id: "p2", field: "link", link, before: "В цену входит доставка кухни по городу.", after: "В цену входит доставка кухни по городу.", status: "proposed", can_approve: true, can_reject: true, can_rollback: false });
    const { own } = show(demoOldPosts({ edits: [] }), { proposeOldPost: vi.fn(async () => demoOldPosts({ edits: [offered] })) });
    await screen.findByRole("button", { name: "Показать предпросмотр" });
    fill(/Адрес записи/, "https://example.ru/a/");
    fill(/Новое значение/, "Заголовок");
    fill(/Что менять/, "link");
    expect((screen.getByLabelText(/Куда ведет ссылка/) as HTMLInputElement).value).toBe(""); // заголовок адресом не станет
    fill(/Куда ведет ссылка/, link.url);
    fireEvent.click(screen.getByRole("button", { name: "Показать предпросмотр" }));
    await waitFor(() => expect(own.proposeOldPost).toHaveBeenCalledWith({ url: "https://example.ru/a/", field: "link", value: link.url }));
    const after = await screen.findByTestId("edit-after");
    expect([after.textContent, after.querySelector("strong")?.textContent]).toEqual([offered.after, link.words]);
    expect(screen.getByText("Ссылка ведет на «Доставка»: https://example.ru/dostavka/")).toBeTruthy();
    expect((screen.getByLabelText(/Куда ведет ссылка/) as HTMLInputElement).value).toBe(link.url); // место не подошло: можно спросить еще раз
  });

  it("ссылка новым абзацем: абзац над ней не склеен со ссылкой, слова «Читайте также» видны", async () => {
    const link = { url: "https://example.ru/dostavka/", title: "Доставка", words: "Доставка", before: "Кухню собираем за день.", after: ".", line: true };
    show(demoOldPosts({ edits: [demoOldEdit({ field: "link", link, before: link.before, after: "Читайте также: Доставка.", status: "proposed" })] }));
    const after = await screen.findByTestId("edit-after");
    expect([...after.querySelectorAll("p")].map((x) => x.textContent)).toEqual([link.before, "Читайте также: Доставка."]);
    expect(after.querySelector("strong")?.textContent).toBe(link.words);
  });

  it("разметка в прежнем значении: сказано, где исправить", async () => {
    show(demoOldPosts({ edits: [] }), { proposeOldPost: vi.fn(async () => { throw new ApiRequestError("has_markup", 409); }) });
    await screen.findByRole("button", { name: "Показать предпросмотр" });
    fill(/Адрес записи/, "https://example.ru/a/");
    fill(/Новое значение/, "Новый");
    fireEvent.click(screen.getByRole("button", { name: "Показать предпросмотр" }));
    expect(await screen.findByText(/Исправьте поле в админке сайта/)).toBeTruthy();
  });

  it("не WordPress: раздела нет", async () => {
    const { own } = show(demoOldPosts({ available: false, reason: "not_wordpress" }));
    await waitFor(() => expect(own.getOldPosts).toHaveBeenCalled());
    expect(screen.queryByText("Старые записи WordPress")).toBeNull();
  });
});
