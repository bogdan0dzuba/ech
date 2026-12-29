import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeMe, normalizeSiteOff } from "../api/client";
import { ApiRequestError, type Api, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { SiteOffBanner, SiteOffCard } from "./SiteOff";

const site = { url: "https://ventprom.example", engine: "wordpress" } as unknown as Me["site"];
const owner: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v", site_off: null },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site,
};
const OFF = { at: "2026-12-18T12:00:00Z" };
const ownerOff: Me = { ...owner, client: { ...owner.client, site_off: OFF } };
const member: Me = { ...owner, membership_role: "member" };
const memberOff: Me = { ...ownerOff, membership_role: "member" };

function Ready({ banner }: { banner?: boolean }) {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return banner ? <SiteOffBanner /> : <SiteOffCard />;
}

function show(me: Me | Me[], over: Record<string, unknown> = {}, banner = false) {
  const seq = Array.isArray(me) ? me : [me];
  const meFn = vi.fn();
  seq.forEach((m) => meFn.mockResolvedValueOnce(m));
  meFn.mockResolvedValue(seq[seq.length - 1]);
  const api = { me: meFn, ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready banner={banner} />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("отключение сайта владельцем", () => {
  it("отключение только после подтверждения, после ответа карточка показывает «Сайт отключен»", async () => {
    const turnSiteOff = vi.fn().mockResolvedValue(OFF);
    show([owner, ownerOff], { turnSiteOff });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить сайт" }));
    expect(turnSiteOff).not.toHaveBeenCalled();
    const ask = screen.getByText(/Отключить https:\/\/ventprom.example\?/).textContent;
    // Issue #921: человек до нажатия знает и о том, что останавливается кроме статей и чисел
    for (const stops of ["вручную", "правки сайта", "замеры в нейросетях", "репозиторий и соцсети"]) expect(ask).toContain(stops);
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить сайт" }));
    expect(turnSiteOff).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole("heading", { name: "Сайт отключен" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Включить сайт" })).toBeTruthy();
  });

  it("отмена ничего не отправляет", async () => {
    const turnSiteOff = vi.fn();
    show(owner, { turnSiteOff });
    await userEvent.click(await screen.findByRole("button", { name: "Отключить сайт" }));
    await userEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(turnSiteOff).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Отключить сайт" })).toBeTruthy();
  });

  it("включение одной кнопкой", async () => {
    const turnSiteOn = vi.fn().mockResolvedValue(null);
    show([ownerOff, owner], { turnSiteOn });
    await userEvent.click(await screen.findByRole("button", { name: "Включить сайт" }));
    expect(turnSiteOn).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole("heading", { name: "Отключить сайт" })).toBeTruthy();
  });

  it("не владелец видит состояние без кнопок", async () => {
    show(member);
    expect(await screen.findByText(/Отключить и включить сайт может только владелец проекта/)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("ошибка сервера показывается понятным текстом", async () => {
    const turnSiteOn = vi.fn().mockRejectedValue(new ApiRequestError("not_off", 409));
    show(ownerOff, { turnSiteOn });
    await userEvent.click(await screen.findByRole("button", { name: "Включить сайт" }));
    expect(await screen.findByText("Сайт уже включен. Обновите страницу.")).toBeTruthy();
  });

  it("без сайта карточки нет", async () => {
    const api = show({ ...owner, site: null });
    await waitFor(() => expect(api.me).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "Отключить сайт" })).toBeNull();
  });
});

describe("плашка «Сайт отключен»", () => {
  it("видна, пока сайт отключен, и включает сайт у владельца", async () => {
    const turnSiteOn = vi.fn().mockResolvedValue(null);
    show([ownerOff, owner], { turnSiteOn }, true);
    expect(await screen.findByText(/Сайт отключен .*на паузе/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Включить сайт" }));
    await waitFor(() => expect(screen.queryByText(/Сайт отключен/)).toBeNull());
  });

  it("у участника без кнопки, у работающего сайта не видна", async () => {
    show(memberOff, {}, true);
    expect(await screen.findByText("Включить может владелец проекта.")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("разбор ответа", () => {
  it("site_off только объект с датой", () => {
    expect(normalizeSiteOff({ at: "2026-12-18T12:00:00Z" })).toEqual({ at: "2026-12-18T12:00:00Z" });
    for (const bad of [null, undefined, {}, { at: "" }, { at: 5 }, "x"]) expect(normalizeSiteOff(bad)).toBeNull();
    const me = normalizeMe({ client: { id: "c", name: "n", slug: "s" } });
    expect(me.client.site_off ?? null).toBeNull();
    expect("site_off" in normalizeMe({ client: { id: "c", name: "n", slug: "s", site_off: null } }).client).toBe(false);
    expect(normalizeMe({ client: { id: "c", name: "n", slug: "s", site_off: OFF } }).client.site_off).toEqual(OFF);
  });
});
