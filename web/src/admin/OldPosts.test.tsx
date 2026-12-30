import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { demoOldEdit, demoOldPosts, demoOldText, demoOldTexts } from "../api/mockOldPosts";
import { ApiRequestError, type Api, type SiteEditState } from "../api/types";
import OldPostsPanel from "./OldPosts";

const offer = demoOldEdit({ id: "p1", status: "proposed", can_approve: true, can_reject: true, can_rollback: false });

function show(first: SiteEditState, over: Record<string, unknown> = {}) {
  const own = { getOldPosts: vi.fn(async () => first), proposeOldPost: vi.fn(async () => demoOldPosts({ edits: [offer] })), actOldPost: vi.fn(async () => demoOldPosts()), readOldPost: vi.fn(async () => demoOldText), oldPostText: vi.fn(async () => demoOldTexts), ...over };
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

  const goal = "https://example.ru/kak-vybrat/";
  const lost = { words: 210, headings: ["С чего начать", "Сколько стоит"], linked: 2, visits: 3 };
  const leaving = demoOldEdit({ id: "p7", field: "merge", retire: { url: goal, title: "Как выбрать", ...lost }, before: "Статья «Кухни», слов: 210", after: "Адрес ведет на «Как выбрать»", status: "proposed", verified_at: null, can_approve: true, can_reject: true, can_rollback: false });

  it("объединить: нужен адрес сильной, до согласия видно, что теряем", async () => {
    const { own } = show(demoOldPosts({ edits: [] }), { proposeOldPost: vi.fn(async () => demoOldPosts({ edits: [leaving] })) });
    const button = (await screen.findByRole("button", { name: "Показать предпросмотр" })) as HTMLButtonElement;
    fill(/Адрес записи/, "https://example.ru/a/");
    fill(/Новое значение/, "Заголовок");
    fill(/Что менять/, "merge");
    expect((screen.getByLabelText(/Куда поведет адрес/) as HTMLInputElement).value).toBe("");
    expect(button.disabled).toBe(true);
    expect(screen.getByText(/Полезное из слабой сначала перенесите в сильную/)).toBeTruthy();
    fill(/Куда поведет адрес/, goal);
    fireEvent.click(button);
    await waitFor(() => expect(own.proposeOldPost).toHaveBeenCalledWith({ url: "https://example.ru/a/", field: "merge", value: goal }));
    expect(await screen.findByText("Разделы: С чего начать; Сколько стоит. Визитов из поиска за 28 дней: 3. Ссылаются страниц сайта: 2, ссылки продолжат работать.")).toBeTruthy();
    expect(screen.getByText(`Адрес ведет на «Как выбрать»: ${goal}`)).toBeTruthy();
    expect(screen.queryByLabelText(/Подтверждаю: статья уходит в корзину/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Согласовать и записать на сайт" }));
    await waitFor(() => expect(own.actOldPost).toHaveBeenCalledWith(leaving, "approve"));
  });

  it("корзина: одного согласия мало, подтверждение отдельное и доходит до сервера", async () => {
    const trash = { ...leaving, id: "p8", field: "trash" as const, retire: { url: "", title: "", ...lost, visits: null } };
    const { own } = show(demoOldPosts({ edits: [] }), { proposeOldPost: vi.fn(async () => demoOldPosts({ edits: [trash] })) });
    await screen.findByRole("button", { name: "Показать предпросмотр" });
    fill(/Адрес записи/, "https://example.ru/a/");
    fill(/Что менять/, "trash");
    fireEvent.click(screen.getByRole("button", { name: "Показать предпросмотр" }));
    await waitFor(() => expect(own.proposeOldPost).toHaveBeenCalledWith({ url: "https://example.ru/a/", field: "trash", value: "" }));
    expect((await screen.findByText(/Их ссылки сломаются: лучше объединить/)).textContent).not.toContain("Визитов");
    const agree = screen.getByRole("button", { name: "Убрать в корзину" }) as HTMLButtonElement;
    expect(agree.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/Подтверждаю: статья уходит в корзину/));
    expect(agree.disabled).toBe(false);
    fireEvent.click(agree);
    await waitFor(() => expect(own.actOldPost).toHaveBeenCalledWith(trash, "approve", true));
  });

  it.each([["retire_permission", /владелец проекта еще не разрешил/], ["retire_tick", /«Сохранить отметку»/]])("объединять нельзя (%s): причина до предпросмотра, остальное работает", async (code, words) => {
    show(demoOldPosts({ edits: [], old: { open: true, enabled: true, allowed: true, auto: true, text: true, retire: code, current: false } }));
    const button = (await screen.findByRole("button", { name: "Показать предпросмотр" })) as HTMLButtonElement;
    fill(/Адрес записи/, "https://example.ru/a/");
    for (const what of ["merge", "trash"]) {
      fill(/Что менять/, what);
      expect(screen.getByRole("status").textContent).toMatch(words);
      expect(button.disabled).toBe(true);
    }
    fill(/Что менять/, "title");
    fill(/Новое значение/, "Новый");
    expect(button.disabled).toBe(false);
  });

  const rewritten = demoOldEdit({ id: "p3", field: "text", before: "Прежний текст, слов: 27", after: "Новый текст, слов: 58", status: "proposed", verified_at: null, can_approve: true, can_reject: true, can_rollback: false });
  const chooseText = async () => {
    await screen.findByRole("button", { name: "Показать предпросмотр" });
    fill(/Адрес записи/, demoOldText.url);
    fill(/Что менять/, "text");
  };

  it("новый текст: сначала прежний, потом свой, до согласия оба рядом", async () => {
    let ready: (v: typeof demoOldTexts) => void = () => undefined;
    const { own } = show(demoOldPosts({ edits: [] }), { proposeOldPost: vi.fn(async () => demoOldPosts({ edits: [rewritten] })), oldPostText: vi.fn(() => new Promise((r) => { ready = r; })) });
    await chooseText();
    fireEvent.click(screen.getByRole("button", { name: "Прочитать статью" }));
    expect((await screen.findByRole("region", { name: "Сейчас на сайте" })).textContent).toContain("Вставка 2: видео (www.youtube.com)");
    expect(own.readOldPost).toHaveBeenCalledWith(demoOldText.url);
    const button = screen.getByRole("button", { name: "Показать предпросмотр" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Взять прежний текст за основу" }));
    const draft = screen.getByLabelText(/Новый текст статьи/) as HTMLTextAreaElement;
    expect(draft.value).toContain("\n\n{{вставка 2}}\n\n");
    fill(/Новый текст статьи/, "Мой текст");
    fireEvent.click(screen.getByRole("button", { name: "Взять прежний текст за основу" }));
    expect(draft.value).toBe("Мой текст"); // написанное без вопроса не затираем
    fireEvent.click(button);
    await waitFor(() => expect(own.proposeOldPost).toHaveBeenCalledWith({ url: demoOldText.url, field: "text", value: "Мой текст" }));
    const agree = (await screen.findByRole("button", { name: "Согласовать и записать на сайт" })) as HTMLButtonElement;
    expect(agree.disabled).toBe(true); // тексты еще не показаны
    ready(demoOldTexts);
    expect((await screen.findByRole("region", { name: "Прежний текст" })).textContent).toContain("кухни на любой вкус");
    expect(screen.getByRole("region", { name: "Новый текст" }).textContent).toContain("Какие размеры снять");
    expect(screen.getByText("В новом тексте не будет: картинка (example.ru).")).toBeTruthy();
    expect(screen.getByText("Встанет в конец статьи: форма.")).toBeTruthy();
    expect(own.oldPostText).toHaveBeenCalledWith("p3");
    await waitFor(() => expect(agree.disabled).toBe(false));
    fireEvent.click(agree);
    await waitFor(() => expect(own.actOldPost).toHaveBeenCalledWith(rewritten, "approve"));
    expect((screen.getByLabelText(/Новый текст статьи/) as HTMLTextAreaElement).value).toBe("Мой текст"); // поправить и показать снова можно
  });

  it("набранный текст не пропадает молча: уход и закрытие спрашивают, после предпросмотра нет", async () => {
    const own = { getOldPosts: vi.fn(async () => demoOldPosts({ edits: [] })), proposeOldPost: vi.fn(async () => demoOldPosts({ edits: [rewritten] })), readOldPost: vi.fn(async () => demoOldText), oldPostText: vi.fn(async () => demoOldTexts) };
    const guard: { current: (() => boolean) | null } = { current: null };
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const leave = () => { const e = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented; };
    try {
      const { unmount } = render(<MemoryRouter><ApiProvider api={{ clientOldPosts: () => own } as unknown as Api}><OldPostsPanel clientId="c1" guard={guard} /></ApiProvider></MemoryRouter>);
      await chooseText();
      fireEvent.click(screen.getByRole("button", { name: "Прочитать статью" }));
      await screen.findByLabelText(/Новый текст статьи/, { selector: "textarea" });
      expect([guard.current?.(), leave(), confirm.mock.calls.length]).toEqual([true, false, 0]);
      fireEvent.change(screen.getByLabelText(/Новый текст статьи/, { selector: "textarea" }), { target: { value: "Мой текст" } });
      expect([guard.current?.(), leave(), confirm.mock.calls.length]).toEqual([false, true, 1]);
      fireEvent.click(screen.getByRole("button", { name: "Показать предпросмотр" }));
      await screen.findByTestId("edit-texts");
      expect([guard.current?.(), leave(), confirm.mock.calls.length]).toEqual([true, false, 1]);
      unmount();
      expect(guard.current).toBeNull();
    } finally { confirm.mockRestore(); }
  });

  it("тексты не показались: согласовать нельзя", async () => {
    show(demoOldPosts({ edits: [rewritten] }), { oldPostText: vi.fn(async () => { throw new ApiRequestError("storage_unavailable", 503); }) });
    expect(await screen.findByText("Не удалось показать тексты")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Согласовать и записать на сайт" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("сделанную правку открывают по нажатию, другой адрес требует прочитать заново", async () => {
    const { own } = show(demoOldPosts({ edits: [{ ...rewritten, status: "verified", can_approve: false, can_reject: false, can_rollback: true }] }));
    await chooseText();
    expect(own.oldPostText).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Показать прежний и новый текст" }));
    expect(await screen.findByTestId("edit-texts")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Прочитать статью" }));
    await screen.findByLabelText(/Новый текст статьи/);
    fill(/Адрес записи/, "https://example.ru/b/");
    expect(screen.getByRole("button", { name: "Прочитать статью" })).toBeTruthy();
  });

  it("владелец не разрешил новый текст: заголовок править можно, статью нет", async () => {
    show(demoOldPosts({ edits: [], old: { open: true, enabled: true, allowed: true, auto: true, text: false, retire: "retire_permission", current: false } }));
    await chooseText();
    expect((await screen.findByRole("status")).textContent).toContain("еще не разрешил");
    expect((screen.getByRole("button", { name: "Прочитать статью" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("разметка сайта показана словами и не исполняется", async () => {
    const evil = { ...demoOldTexts, before: [{ kind: "p" as const, text: "<img src=x onerror=alert(1)>", n: 0 }] };
    show(demoOldPosts({ edits: [rewritten] }), { oldPostText: vi.fn(async () => evil) });
    const side = await screen.findByRole("region", { name: "Прежний текст" });
    expect([side.textContent, side.querySelector("img")]).toEqual(["<img src=x onerror=alert(1)>", null]);
  });

  it("не WordPress: раздела нет", async () => {
    const { own } = show(demoOldPosts({ available: false, reason: "not_wordpress" }));
    await waitFor(() => expect(own.getOldPosts).toHaveBeenCalled());
    expect(screen.queryByText("Старые записи WordPress")).toBeNull();
  });
});
