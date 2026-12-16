import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { BlogPlaceCard } from "./BlogPlace";

// «Настройки» у сайта не на WordPress (решение 768): ответ «где выходят статьи», карточка поддомена только по ответу.

const me = (over: Partial<Me> = {}, site: Partial<NonNullable<Me["site"]>> = {}): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "Лида", slug: "l" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: { url: "https://lida-ai.ru", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null, blog_place: null, blog_url: null, ...site },
  ...over,
});

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <BlogPlaceCard /> : null;
}

function show(m: Me, over: Record<string, unknown> = {}) {
  const api = { me: vi.fn(async () => m), getProbe: vi.fn().mockResolvedValue(null), getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null, suggested_host: "blog.lida-ai.ru", issues: [], records: null, ownership: { verified: false }, dns: { status: null, problems: [] } }), saveBlogPlace: vi.fn(), ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("«Где выходят статьи» в настройках", () => {
  it("без ответа: вопрос, карточки поддомена нет", async () => {
    const api = show(me());
    await screen.findByRole("group", { name: "Где будут выходить статьи?" });
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
    expect(api.getBlog).not.toHaveBeenCalled();
  });
  it("раздел сайта: итог с адресом, карточки поддомена нет", async () => {
    show(me({}, { blog_place: "path", blog_url: "https://lida-ai.ru/blog/" }));
    expect((await screen.findByText(/Статьи выходят:/)).textContent).toContain("https://lida-ai.ru/blog/");
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
  });
  it("раздел сайта, а блог на поддомене включен: карточка блога видна, чтобы его выключить (решение 768)", async () => {
    show(me({}, { blog_place: "path", blog_url: "https://lida-ai.ru/blog/" }), {
      getBlog: vi.fn().mockResolvedValue({ configured: true, enabled: true, state: "ready", host: "blog.lida-ai.ru", suggested_host: null, site_url: "https://lida-ai.ru", description: "", metrika_id: null, indexable: true, issues: [], records: null, ownership: { verified: true }, dns: { status: null, problems: [] } }),
    });
    expect(await screen.findByText(/а блог на поддомене еще работает/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Выключить блог" })).toBeTruthy();
  });
  it("поддомен: карточка блога на поддомене", async () => {
    show(me({}, { blog_place: "subdomain" }));
    await screen.findByRole("heading", { name: "Блог на вашем поддомене" });
  });
  it("не владелец: вопроса нет, сказано, что выбирает владелец", async () => {
    show(me({ membership_role: "member" }));
    expect(await screen.findByText(/выбирает владелец кабинета/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Сохранить ответ" })).toBeNull();
  });
  it("ошибка сервера про адрес раздела показывается у формы, ответ не меняется", async () => {
    const api = show(me(), { saveBlogPlace: vi.fn().mockRejectedValue(new ApiRequestError("blog_url_other_site", 422)) });
    await userEvent.click(await screen.findByRole("radio", { name: /В разделе моего сайта/ }));
    const save = screen.getByRole("button", { name: "Сохранить ответ" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true); // без адреса раздела сохранить нельзя
    await userEvent.type(screen.getByLabelText("Адрес раздела, где выходят статьи"), "blog.lida-ai.ru");
    await userEvent.click(save);
    await waitFor(() => expect(api.saveBlogPlace).toHaveBeenCalledWith("path", "blog.lida-ai.ru"));
    expect((await screen.findByRole("alert")).textContent).toMatch(/Раздел должен быть на вашем сайте/);
  });
});
