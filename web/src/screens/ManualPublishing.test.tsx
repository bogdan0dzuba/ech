import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type ManualRow, type ManualState, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { ManualPublishing, safeHttps } from "./ManualPublishing";
import { attentionErrorText } from "../admin/attentionModel";

const me = (role: "owner" | "member"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: null, email: "i@example.ru", yandex_linked: false },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: role,
  admin_sections: [],
  connections: [],
  site: null,
});
const row = (p: Partial<ManualRow> = {}): ManualRow => ({
  channel: "site", mode: "auto", status: "pending", url: null, published_at: null,
  ready: false, can_take: true, can_release: false, reason: null, ...p,
});
const st = (rows: ManualRow[], paused = false): ManualState => ({ paused, rows });

function Ready({ stopped = false }: { stopped?: boolean }) {
  const { state } = useSession();
  return state.status === "ready" ? <ManualPublishing articleId="a1" stopped={stopped} /> : null;
}
function show(role: "owner" | "member", api: Partial<Api>) {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue(me(role)), ...api } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

describe("ручная публикация статьи", () => {
  it("выпуск стоит: «автоматически» не пишем", async () => {
    const api = { me: vi.fn().mockResolvedValue(me("owner")), getManualState: vi.fn().mockResolvedValue(st([row()])) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Ready stopped /></MemoryRouter></SessionProvider></ApiProvider>);
    expect(await screen.findByText("Ждет выпуска")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/автоматически/i);
  });
  it("взять статью на ручную публикацию можно только после подтверждения", async () => {
    const takeManual = vi.fn().mockResolvedValue(undefined);
    const getManualState = vi.fn().mockResolvedValueOnce(st([row()])).mockResolvedValue(st([row({ mode: "manual", ready: true, can_take: false, can_release: true })]));
    show("owner", { getManualState, takeManual });
    await userEvent.click(await screen.findByRole("button", { name: "Опубликовать вручную" }));
    expect(takeManual).not.toHaveBeenCalled();
    expect(screen.getByText(/автоматически статья не выйдет/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, публикую сам" }));
    await waitFor(() => expect(takeManual).toHaveBeenCalledWith("a1", "site"));
    expect(await screen.findByRole("button", { name: "Скопировать текст" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Вернуть автоматике" })).toBeTruthy();
  });

  it("раздел своего сайта: статью ставит клиент, слова «автоматически» нет (Issue #811)", async () => {
    const site = { url: "https://ventprom.example", engine: "bitrix", blog_place: "path" } as Me["site"];
    show("owner", { me: vi.fn().mockResolvedValue({ ...me("owner"), site }), getManualState: vi.fn().mockResolvedValue(st([row()])) });
    expect(await screen.findByText("Ставите вы")).toBeTruthy();
    expect(screen.getByText(/Эту статью ставите на сайт вы/)).toBeTruthy();
    expect(screen.queryByText(/автоматически/i)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Опубликовать вручную" }));
    expect(screen.queryByText(/автоматически/i)).toBeNull();
  });

  it("анонс, который уходит сам, вручную взять нельзя", async () => {
    show("owner", { getManualState: vi.fn().mockResolvedValue(st([row({ channel: "vk", can_take: false })])) });
    expect(await screen.findByText("Анонс выйдет сам после статьи на сайте.")).toBeTruthy();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryByText(/Статья выйдет на сайт/)).toBeNull();
  });

  it("текст выдается сервером, копируется и показывается в поле; отметка уходит с адресом", async () => {
    const manual = row({ mode: "manual", ready: true, can_take: false, can_release: true });
    const getManualState = vi.fn().mockResolvedValue(st([manual]));
    const getManualText = vi.fn().mockResolvedValue({ channel: "site", title: "Заголовок", meta_description: "", body: "<p>Текст</p>", format: "html" });
    const markManualPublished = vi.fn().mockResolvedValue(undefined);
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    show("owner", { getManualState, getManualText, markManualPublished });
    const publish = await screen.findByRole("button", { name: "Опубликовано вручную" });
    expect((publish as HTMLButtonElement).disabled).toBe(true); // адреса нет
    await userEvent.click(screen.getByRole("button", { name: "Скопировать текст" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("<p>Текст</p>"));
    expect((await screen.findByDisplayValue("<p>Текст</p>") as HTMLTextAreaElement).readOnly).toBe(true);
    expect(screen.getByText(/Описание для поиска: нет данных/)).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Адрес вышедшей страницы"), "https://v.example/stat/");
    await userEvent.click(screen.getByRole("button", { name: "Опубликовано вручную" }));
    await waitFor(() => expect(markManualPublished).toHaveBeenCalledWith("a1", "site", "https://v.example/stat/"));
  });

  it("пауза: кнопки не работают, текст не запрашивается", async () => {
    const getManualText = vi.fn();
    show("owner", { getManualState: vi.fn().mockResolvedValue(st([row({ mode: "manual", ready: false, reason: "paused" })], true)), getManualText });
    expect(await screen.findByText(/Публикации клиента на паузе/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Скопировать текст" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Опубликовано вручную" }) as HTMLButtonElement).disabled).toBe(true);
    expect(getManualText).not.toHaveBeenCalled();
  });

  it("если пауза поставлена после загрузки, отказ сервера показан и состояние обновлено", async () => {
    const manual = row({ mode: "manual", ready: true, can_take: false });
    const getManualState = vi.fn().mockResolvedValueOnce(st([manual])).mockResolvedValue(st([{ ...manual, ready: false, reason: "paused" }], true));
    const getManualText = vi.fn().mockRejectedValue(new ApiRequestError("paused", 409));
    show("owner", { getManualState, getManualText });
    await userEvent.click(await screen.findByRole("button", { name: "Скопировать текст" }));
    expect(await screen.findByText(/Публикации на паузе. Снимите паузу/)).toBeTruthy();
    await waitFor(() => expect((screen.getByRole("button", { name: "Скопировать текст" }) as HTMLButtonElement).disabled).toBe(true));
  });

  it("нет исходного среза или идет проверка после восстановления: причина показана, кнопка выключена", async () => {
    show("owner", { getManualState: vi.fn().mockResolvedValue(st([row({ can_take: false, reason: "baseline_missing" })])) });
    expect(await screen.findByText(/еще не сняли исходные показатели/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Опубликовать вручную" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("участник видит состояние, но не кнопки действий", async () => {
    show("member", { getManualState: vi.fn().mockResolvedValue(st([row()])) });
    expect(await screen.findByText(/Если блог подключен, статья выйдет сама/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Опубликовать вручную" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Скопировать текст" })).toBeNull();
  });

  it("вышедший материал показан ссылкой только для https", async () => {
    show("owner", { getManualState: vi.fn().mockResolvedValue(st([row({ status: "published", url: "https://v.example/stat/", published_at: "2026-12-10T09:00:00Z", can_take: false })])) });
    const a = (await screen.findByRole("link", { name: "https://v.example/stat/" })) as HTMLAnchorElement;
    expect(a.rel).toContain("noopener");
    expect(screen.getByText("Вышла")).toBeTruthy();
    expect(safeHttps("javascript:alert(1)")).toBeNull();
    expect(safeHttps("http://v.example/")).toBeNull();
    expect(safeHttps(null)).toBeNull();
  });

  it("неверный адрес: ошибка понятная, кнопка остается", async () => {
    const manual = row({ mode: "manual", ready: true, can_take: false });
    const markManualPublished = vi.fn().mockRejectedValue(new ApiRequestError("foreign_host", 400));
    show("owner", { getManualState: vi.fn().mockResolvedValue(st([manual])), markManualPublished });
    await userEvent.type(await screen.findByLabelText("Адрес вышедшей страницы"), "https://other.example/x");
    await userEvent.click(screen.getByRole("button", { name: "Опубликовано вручную" }));
    expect(await screen.findByText(/Адрес должен быть на вашем сайте/)).toBeTruthy();
  });

  it("адрес канала Дзена вместо публикации: подсказка называет, что нужно", async () => {
    const manual = row({ channel: "dzen", mode: "manual", ready: true, can_take: false });
    const markManualPublished = vi.fn().mockRejectedValue(new ApiRequestError("not_material", 400));
    show("owner", { getManualState: vi.fn().mockResolvedValue(st([manual])), markManualPublished });
    await userEvent.type(await screen.findByRole("textbox"), "https://dzen.ru/my_channel");
    await userEvent.click(screen.getByRole("button", { name: "Опубликовано вручную" }));
    expect(await screen.findByText(/саму публикацию в Дзене/)).toBeTruthy();
    expect(attentionErrorText(new ApiRequestError("not_material", 400))).toMatch(/саму публикацию в Дзене/);
  });

  it("нет строк: блок не показывается", async () => {
    const { container } = render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(me("owner")), getManualState: vi.fn().mockResolvedValue(st([])) } as unknown as Api}>
        <SessionProvider><MemoryRouter><Ready /></MemoryRouter></SessionProvider>
      </ApiProvider>,
    );
    await waitFor(() => expect(container.querySelector("section")).toBeNull());
  });
});
