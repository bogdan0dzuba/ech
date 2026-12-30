import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me, type WordPressAccess as Access } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { WordPressSection } from "./WordPressSection";

const owner: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: { url: "https://a.ru", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null },
};
const member: Me = { ...owner, membership_role: "member" };
const empty: Access = { status: "not_connected", site_url: null, username: null, can_reconcile: false, can_retire: false, app_password_confirmed: false, reason: null, checked_at: null, updated_at: null };
const connected: Access = { ...empty, status: "connected", site_url: "https://a.ru", username: "echo-ai", app_password_confirmed: true, checked_at: "2026-12-14T10:00:00Z" };

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <WordPressSection /> : null;
}

async function show(me: Me, over: Record<string, unknown> = {}) {
  const api = { me: vi.fn().mockResolvedValue(me), getWordPressAccess: vi.fn().mockResolvedValue(empty), ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter >
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}
describe("раздел для статей", () => {
  const list = [{ id: 5, name: "Новости", count: 60 }, { id: 7, name: "Статьи", count: 43 }];
  const found: Access = { ...connected, version: "v1", section: { source: "auto", id: 7, name: "Статьи" }, sections: list };
  const select = async () => (await screen.findByLabelText("Раздел для статей")) as HTMLSelectElement;

  it("показывает найденный раздел и сохраняет другой только по кнопке", async () => {
    const save = vi.fn().mockResolvedValue({ ...found, section: { source: "manual", id: 5, name: "Новости" } });
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(found), setWordPressSection: save });
    expect((await select()).value).toBe("7");
    expect(screen.getByText(/Раздел нашли сами/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Сохранить раздел" })).toBeNull();
    await userEvent.selectOptions(await select(), "5");
    expect(save).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Сохранить раздел" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Сохранить раздел" })).toBeNull());
    expect(save).toHaveBeenCalledExactlyOnceWith(5, "v1");
    expect((await select()).value).toBe("5");
    expect(screen.queryByText(/Раздел нашли сами/)).toBeNull();
  });

  it("рубрика по умолчанию уходит как null, отказ сервера виден", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("section_unknown", 422));
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(found), setWordPressSection: save });
    await userEvent.selectOptions(await select(), "");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить раздел" }));
    await screen.findByText(/Такого раздела уже нет в списке/);
    expect(save).toHaveBeenCalledWith(null, "v1");
  });

  it("раздел не нашли: просим выбрать", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue({ ...found, section: { source: "auto", id: null, name: null } }) });
    await screen.findByText(/не нашли на сайте раздел статей\. Выберите его/);
    expect((await select()).value).toBe("");
  });

  it("раздел не нашли: можно оставить рубрику по умолчанию, и просьба уходит", async () => {
    const lost: Access = { ...found, section: { source: "auto", id: null, name: null } };
    const save = vi.fn().mockResolvedValue({ ...lost, section: { source: "manual", id: null, name: null } });
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(lost), setWordPressSection: save });
    await userEvent.selectOptions(await select(), "5");
    expect(screen.queryByRole("button", { name: "Оставить рубрику по умолчанию" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    await userEvent.click(screen.getByRole("button", { name: "Оставить рубрику по умолчанию" }));
    await waitFor(() => expect(screen.queryByText(/не нашли на сайте раздел/)).toBeNull());
    expect(save).toHaveBeenCalledExactlyOnceWith(null, "v1");
    expect(screen.queryByRole("button", { name: "Оставить рубрику по умолчанию" })).toBeNull();
  });

  it("разделы прочитать не удалось: говорим об этом, а не «не нашли»", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue({ ...found, section: { source: "auto", id: null, name: null }, sections: null }) });
    await screen.findByText(/Не удалось прочитать разделы сайта: возможно, их закрыл плагин защиты/);
    expect(screen.queryByText(/не нашли на сайте/)).toBeNull();
    expect(screen.getByRole("button", { name: "Оставить рубрику по умолчанию" })).toBeTruthy();
  });

  it("списка еще нет: ведем к «Проверить подключение», без тревоги у прежних подключений", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue({ ...found, section: { source: null, id: null, name: null }, sections: null }) });
    expect((await select()).disabled).toBe(true);
    expect(screen.getByText(/Чтобы увидеть разделы сайта, нажмите «Проверить подключение»/)).toBeTruthy();
    expect(screen.queryByText(/не нашли на сайте|Не удалось прочитать/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Оставить рубрику по умолчанию" })).toBeNull();
  });

  it("раздел удалили на сайте: предупреждаем и показываем прежнее название", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue({ ...found, section: { source: "manual", id: 9, name: "Советы" } }) });
    await screen.findByText(/Раздела «Советы» на сайте больше нет/);
    expect((await select()).selectedOptions[0]!.textContent).toBe("Советы");
  });

  it("участник видит раздел без выбора", async () => {
    await show(member, { getWordPressAccess: vi.fn().mockResolvedValue(found) });
    await screen.findByText("Раздел для статей:");
    expect(screen.getByText(/Статьи/)).toBeTruthy();
    expect(screen.queryByLabelText("Раздел для статей")).toBeNull();
  });

  it("доступ заменили в другом окне: просим обновить страницу", async () => {
    await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(found), setWordPressSection: vi.fn().mockRejectedValue(new ApiRequestError("connection_changed", 409)) });
    await userEvent.selectOptions(await select(), "5");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить раздел" }));
    await screen.findByText(/с тех пор заменили\. Обновите страницу/);
  });

  it("прежний сервер без раздела: блока нет", async () => {
    const api = await show(owner, { getWordPressAccess: vi.fn().mockResolvedValue(connected) });
    await waitFor(() => expect(api.getWordPressAccess).toHaveBeenCalled());
    expect(screen.queryByLabelText("Раздел для статей")).toBeNull();
  });
});
