import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Connection, type GoogleDiscoverResponse, type Me } from "../api/types";
import { SessionProvider, useMe, useSession } from "../auth/session";
import { LEGAL } from "../config";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import { GoogleCard, GoogleStep, initialPick, resetGoogleDiscoverCache, useGoogleDiscover } from "./GoogleAccess";

const site = { url: "https://ventprom.example", engine: "wordpress" as const, metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null as string | null, ga4_property_id: null as string | null };
const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site,
  google_available: true,
};
const conn = (c: Partial<Connection> = {}): Connection => ({ provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: "2026-12-08T12:00:00Z", ...c });
const withConn = (c: Partial<Connection> = {}, over: Partial<Me> = {}): Me => ({ ...base, connections: [conn(c)], ...over });

const discover = (over: Partial<GoogleDiscoverResponse> = {}): GoogleDiscoverResponse => ({
  search_console: {
    status: "ok",
    items: [
      { site_url: "sc-domain:ventprom.example", permission: "siteOwner", verified: true, suggested: true, fits: true, selected: false },
      { site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: false },
      { site_url: "https://unverified.example/", permission: "siteUnverifiedUser", verified: false, suggested: false, fits: false, selected: false },
    ],
  },
  analytics: {
    status: "ok",
    items: [
      { property_id: "111", name: "ВентПром, сайт", account: "ВентПром", streams: [{ measurement_id: "G-1", uri: "https://ventprom.example" }], suggested: true, fits: true, in_other_project: null, selected: false },
      { property_id: "222", name: "Другой", account: "Иной", streams: null, suggested: false, fits: null, in_other_project: null, selected: false },
    ],
  },
  ...over,
});

const assign = vi.fn();
function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return <>{children}</>;
}
async function show(ui: React.ReactNode, me: Me, over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn().mockResolvedValue(me),
    startGoogleConnect: vi.fn().mockResolvedValue("https://accounts.google.com/o/oauth2/v2/auth?c=1"),
    discoverGoogle: vi.fn().mockResolvedValue(discover()),
    saveGoogleSite: vi.fn().mockResolvedValue(me.site),
    revokeGoogle: vi.fn().mockResolvedValue({ google_revoked: true }),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready>
            <span>готово</span>
            {ui}
          </Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  await screen.findByText("готово");
  return api;
}

beforeEach(() => {
  resetGoogleDiscoverCache();
  sessionStorage.clear();
  assign.mockReset();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});

describe("карточка Google в настройках", () => {
  it("Google не настроен на сервере и не подключен: карточки нет, кнопки и «скоро» нет", async () => {
    await show(<GoogleCard />, { ...base, google_available: false });
    expect(screen.queryByRole("button", { name: /Подключить Google/ })).toBeNull();
    expect(screen.queryByText(/Google/)).toBeNull();
    expect(screen.queryByText(/скоро/i)).toBeNull();
  });

  it("настроен, не подключен: кнопка есть, нажатие уводит на адрес Google от сервера", async () => {
    const api = await show(<GoogleCard />, base);
    expect(screen.getByText("Не подключено")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Подключить Google" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?c=1"));
    expect(api.startGoogleConnect).toHaveBeenCalled();
  });

  it("503 not_configured: понятный текст, перехода нет", async () => {
    await show(<GoogleCard />, base, { startGoogleConnect: vi.fn().mockRejectedValue(new ApiRequestError("not_configured", 503)) });
    await userEvent.click(screen.getByRole("button", { name: "Подключить Google" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Подключение Google сейчас недоступно"));
    expect(assign).not.toHaveBeenCalled();
  });

  it("подключено полностью: оба права, выбор, нет кнопки «Подключить»", async () => {
    await show(<GoogleCard />, withConn({}, { site: { ...site, gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "111" } }));
    expect(screen.getByText("Подключено")).toBeTruthy();
    expect(screen.getByText("Search Console: доступ выдан")).toBeTruthy();
    expect(screen.getByText("GA4: доступ выдан")).toBeTruthy();
    expect(screen.getByText(/Сайт Search Console: ventprom\.example\. Ресурс GA4: №111/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Подключить Google" })).toBeNull();
    expect(screen.getByRole("link", { name: "Выбрать сайт" }).getAttribute("href")).toBe("/connect?step=google");
  });

  it("карточка «Настройки»: без выбранного GA4 пояснения об экране проверки нет; GA4 выбран и доступ отозван: сервер попросит GA4, пояснение есть (Issue #557, решение 802)", async () => {
    await show(<GoogleCard />, base);
    expect(screen.getByRole("button", { name: "Подключить Google" })).toBeTruthy();
    expect(screen.queryByText(/не прошло проверку Google/)).toBeNull();
    cleanup();
    await show(<GoogleCard />, withConn({ status: "revoked" }, { site: { ...site, ga4_property_id: "111" } }));
    expect(screen.getByRole("button", { name: /Подключить Google/ })).toBeTruthy();
    expect(screen.getByText(/не прошло проверку Google/)).toBeTruthy();
    cleanup();
    // сервер GA4 не просит: экрана о проверке не будет, хотя ресурс выбран раньше (выбор Кати 24.12.2026)
    await show(<GoogleCard />, withConn({ status: "revoked" }, { google_offered: ["gsc"], google_site_add: true, site: { ...site, ga4_property_id: "111" } }));
    expect(screen.getByText(/сами добавим его и подтвердим/)).toBeTruthy();
    expect(screen.queryByText(/не прошло проверку Google/)).toBeNull();
    cleanup();
    // action_required: пояснение уже в плашке «Подключить Google заново» над экраном (ReconnectBanner.test.tsx), в карточке не повторяем
    await show(<GoogleCard />, withConn({ status: "action_required", reason: "refresh_rejected" }, { site: { ...site, ga4_property_id: "111" } }));
    expect(screen.getByRole("button", { name: "Подключить Google заново" })).toBeTruthy();
    expect(screen.queryByText(/не прошло проверку Google/)).toBeNull();
  });

  it("выдан только Search Console: это полное подключение, GA4 «по желанию», без «частично» и без совета подключить заново (решение 802)", async () => {
    await show(<GoogleCard />, withConn({ scopes: [GSC_SCOPE] }));
    expect(screen.getByText("Search Console: доступ выдан")).toBeTruthy();
    expect(screen.getByText("GA4: не подключен (только если счетчик уже стоит на сайте)")).toBeTruthy();
    expect(screen.queryByText(/Выдан доступ только к Search Console/)).toBeNull();
    expect(screen.queryByText(/отметьте оба права/)).toBeNull();
  });

  it("выдан только GA4: честно, что Search Console не подключен, и совет добавить его", async () => {
    await show(<GoogleCard />, withConn({ scopes: [GA4_SCOPE] }));
    expect(screen.getByText(/Выдан доступ только к GA4\. Search Console не подключен/)).toBeTruthy();
  });

  it("подключить заново в настройках: просим и GA4 всегда (решение владельца 19.12)", async () => {
    const api = await show(<GoogleCard />, withConn({ status: "action_required", reason: "refresh_rejected", scopes: [GSC_SCOPE] }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить Google заново" }));
    await waitFor(() => expect(api.startGoogleConnect).toHaveBeenCalledWith({ ga4: true }));
    cleanup();
    const api2 = await show(<GoogleCard />, withConn({ status: "action_required", reason: "refresh_rejected", scopes: [GSC_SCOPE, GA4_SCOPE] }));
    await userEvent.click(screen.getByRole("button", { name: "Подключить Google заново" }));
    await waitFor(() => expect(api2.startGoogleConnect).toHaveBeenCalledWith({ ga4: true }));
  });

  it("нужно действие: причина и кнопка «Подключить Google заново»", async () => {
    await show(<GoogleCard />, withConn({ status: "action_required", reason: "refresh_rejected" }));
    expect(screen.getByText("Нужно действие")).toBeTruthy();
    expect(screen.getByText(/отозвали в аккаунте Google/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Подключить Google заново" })).toBeTruthy();
  });

  it("отключение с подтверждением: Google подтвердил отзыв, совета нет", async () => {
    const api = await show(<GoogleCard />, withConn());
    await userEvent.click(screen.getByRole("button", { name: "Отключить Google" }));
    expect(api.revokeGoogle).not.toHaveBeenCalled();
    // Issue #502: экран подтверждения говорит, что удалится
    expect(screen.getByText(/выбор сайта Search Console и ресурса GA4 и собранные числа Google/)).toBeTruthy();
    expect(screen.getByText(/сайт и ресурс нужно будет выбрать заново, числа соберутся после выбора/)).toBeTruthy();
    expect(screen.getByText(/Данные Яндекса и других сайтов в вашем аккаунте не изменятся/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(api.revokeGoogle).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(/Google не подтвердил/)).toBeNull();
  });

  it("google_revoked: false: совет проверить доступы в аккаунте Google, не «все отозвано»", async () => {
    const api = await show(<GoogleCard />, withConn(), { revokeGoogle: vi.fn().mockResolvedValue({ google_revoked: false }) });
    // после отключения сервер отдает отозванное подключение
    api.me.mockResolvedValue({ ...base, connections: [conn({ status: "revoked", scopes: [] })] });
    await userEvent.click(screen.getByRole("button", { name: "Отключить Google" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    await screen.findByText(/Google не подтвердил отзыв доступа/);
    expect(screen.getByText(/Проверьте доступы в аккаунте Google/)).toBeTruthy();
    expect(screen.getByRole("link", { name: /Открыть доступы в аккаунте Google/ }).getAttribute("href")).toBe("https://myaccount.google.com/permissions");
  });

  it("google_shared: разрешение оставлено ради другого сайта, убрать его не советуем", async () => {
    const api = await show(<GoogleCard />, withConn(), { revokeGoogle: vi.fn().mockResolvedValue({ google_revoked: false, google_shared: true }) });
    api.me.mockResolvedValue({ ...base, connections: [conn({ status: "revoked", scopes: [] })] });
    await userEvent.click(screen.getByRole("button", { name: "Отключить Google" }));
    expect(screen.getByText(/может быть нужно другому сайту, оставим его, чтобы тот сайт не отключился/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    await screen.findByText(/без него другой сайт мог бы отключиться/);
    expect(screen.queryByText(/Google не подтвердил|уберите его вручную/)).toBeNull();
  });

  it("503 storage_unavailable при отключении: подключение не менялось, подтверждение остается", async () => {
    await show(<GoogleCard />, withConn(), { revokeGoogle: vi.fn().mockRejectedValue(new ApiRequestError("storage_unavailable", 503)) });
    await userEvent.click(screen.getByRole("button", { name: "Отключить Google" }));
    await userEvent.click(screen.getByRole("button", { name: "Да, отключить" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Подключение не изменилось"));
  });

  it("участник видит состояние, но не кнопки", async () => {
    await show(<GoogleCard />, withConn({}, { membership_role: "member" }));
    expect(screen.getByText("Подключено")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Отключить Google" })).toBeNull();
    expect(screen.getByText(/только владелец клиента/)).toBeTruthy();
  });

  it("подключено, а сервер Google выключил: подключение видно и его можно отключить, подключить заново нельзя", async () => {
    await show(<GoogleCard />, withConn({ status: "action_required" }, { google_available: false }));
    expect(screen.getByRole("button", { name: "Отключить Google" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Подключить Google/ })).toBeNull();
  });
});

describe("карточка Google: сервер предлагает только Search Console (ECHO_GOOGLE_SCOPES=gsc)", () => {
  const gscOnly = (c: Partial<Connection> = {}, over: Partial<Me> = {}) => withConn({ scopes: [GSC_SCOPE], ...c }, { google_offered: ["gsc"], ...over });

  it("выдан Search Console: о GA4 ни слова, без «не выдан», без совета подключить заново и «оба права»", async () => {
    await show(<GoogleCard />, gscOnly());
    expect(screen.getByText("Search Console: доступ выдан")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Google: Search Console" })).toBeTruthy();
    expect(document.body.textContent).not.toContain("GA4: ");
    expect(screen.queryByText(/GA4 сейчас не подключаем/)).toBeNull();
    expect(screen.queryByText(/доступ не выдан/)).toBeNull();
    expect(screen.queryByText(/оба права/)).toBeNull();
    expect(screen.queryByText(/Выдан доступ только/)).toBeNull();
    expect(screen.queryByRole("button", { name: /Подключить Google/ })).toBeNull();
  });

  it("не предлагается GA4, но выдан раньше: «доступ выдан», без «сейчас не подключаем»", async () => {
    await show(<GoogleCard />, withConn({ scopes: [GSC_SCOPE, GA4_SCOPE] }, { google_offered: ["gsc"] }));
    expect(screen.getByText("Search Console: доступ выдан")).toBeTruthy();
    expect(screen.getByText("GA4: доступ выдан")).toBeTruthy();
    expect(screen.queryByText(/GA4 сейчас не подключаем/)).toBeNull();
    expect(screen.queryByText(/пока не подключаем/)).toBeNull();
  });

  it("предлагаются оба, выдан только Search Console: GA4 «по желанию», совета подключить заново нет", async () => {
    await show(<GoogleCard />, withConn({ scopes: [GSC_SCOPE] }, { google_offered: ["gsc", "ga4"] }));
    expect(screen.getByText("GA4: не подключен (только если счетчик уже стоит на сайте)")).toBeTruthy();
    expect(screen.queryByText(/отметьте оба права/)).toBeNull();
    expect(screen.queryByText(/GA4 сейчас не подключаем/)).toBeNull();
  });

  it("нужно действие при одном сервисе: причина без «Search Console и GA4» и без «оба права»", async () => {
    await show(<GoogleCard />, gscOnly({ status: "action_required", reason: "scopes_missing" }));
    expect(screen.getByText(/право на чтение Search Console/)).toBeTruthy();
    expect(screen.queryByText(/хотя бы одно из двух/)).toBeNull();
  });

  it("Google выключен на сервере, «нужно действие»: в плашке нет «Подключите заново» рядом с «заново подключить нельзя»", async () => {
    await show(<GoogleCard />, withConn({ status: "action_required", reason: "refresh_rejected" }, { google_available: false, google_offered: [] }));
    expect(screen.queryByText(/Подключите заново/)).toBeNull();
    expect(screen.getByText(/заново подключить пока нельзя/)).toBeTruthy();
  });

  it("Google выключен на сервере, у клиента «нужно действие»: сказано, что заново подключить нельзя и что отключить можно", async () => {
    await show(<GoogleCard />, withConn({ status: "action_required" }, { google_available: false, google_offered: [] }));
    expect(screen.getByText(/заново подключить пока нельзя. Отключить Google можно кнопкой ниже/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Отключить Google" })).toBeTruthy();
  });
});

describe("выбор подходящего заранее", () => {
  const id = (x: { k: string }) => x.k;
  it("сохраненный выбор, если он есть в списке; одно подходящее; иначе пусто", () => {
    const items = [{ k: "a", s: true }, { k: "b", s: true }, { k: "c", s: false }];
    expect(initialPick(items, "c", (x) => x.k, () => true, (x) => x.s)).toBe("c");
    expect(initialPick(items, null, (x) => x.k, () => true, (x) => x.s)).toBeNull(); // два подходящих: не угадываем
    expect(initialPick(items, "zzz", (x) => x.k, () => true, (x) => x.s)).toBe("zzz"); // сохраненного нет в списке: не снимаем молча
    expect(initialPick([items[0], items[2]], null, id, () => true, (x) => x.s)).toBe("a");
    expect(initialPick([items[0]], null, id, () => false, (x) => x.s)).toBeNull(); // неподтвержденный не выбираем
  });
});

describe("шаг мастера «Google»", () => {
  const next = vi.fn();
  const back = vi.fn();
  beforeEach(() => {
    next.mockReset();
    back.mockReset();
  });
  // Поиск живет в мастере, а не в шаге (как в ConnectWizard): здесь тот же порядок.
  function Wizard({ g }: { g: boolean }) {
    const me = useMe();
    const discover = useGoogleDiscover(me.connections.some((c) => c.provider === "google" && c.status === "connected"), me.site?.url ?? null);
    const { refresh } = useSession();
    const [on, setOn] = useState(true);
    return (
      <>
        <button onClick={() => setOn((v) => !v)}>переключить шаг</button>
        <button onClick={() => void refresh()}>перечитать</button>
        {on && g && <GoogleStep discover={discover} onNext={next} onBack={back} />}
      </>
    );
  }
  const step = () => <Wizard g />;
  // GA4 необязателен (решение 802): блок выбора GA4 открывается согласием клиента
  // с решения владельца 19.12 отдельного согласия на GA4 нет: блок GA4 открыт всегда, шаг только ждет его появления
  const consent = async () => void (await screen.findByText(/Дополнительно: Google Analytics 4/));

  it("шаг мастера: пояснение об экране «не прошло проверку» рядом с подключением, GA4 просится всегда (Issue #557, решение владельца 19.12)", async () => {
    await show(step(), base);
    expect(screen.getByRole("button", { name: "Подключить Google" })).toBeTruthy();
    expect(screen.getByText(/С доступом к GA4 Google может показать экран/).textContent).toMatch(/«Дополнительные настройки» и ссылку перехода к Echo AI/);
  });

  describe("сайту подходят два ресурса GA4", () => {
    const ga = (id: string) => ({ property_id: id, name: `Ресурс ${id}`, account: "ВентПром", streams: [{ measurement_id: `G-${id}`, uri: "https://ventprom.example" }], suggested: true, fits: true, in_other_project: null, selected: false });
    const two = () => ({ discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "ok", items: [ga("111"), ga("222")] } })) });
    const none = () => within(document.querySelector("[data-ga4-extra]") as HTMLElement).getByRole("radio", { name: "Не выбирать" }) as HTMLInputElement;

    it("не выбрано ничего: сказано, что подключится только Search Console, «Все верно» нет", async () => {
      const api = await show(step(), withConn(), two());
      await screen.findByText(/подходит несколько ресурсов GA4.*Сейчас сохранится только Search Console/);
      expect(none().checked).toBe(false);
      expect(screen.queryByRole("button", { name: "Все верно" })).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: "Сохранить только Search Console" }));
      expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: "sc-domain:ventprom.example" });
    });

    it("выбран ресурс или «Не выбирать»: напоминание уходит", async () => {
      const api = await show(step(), withConn(), two());
      await screen.findByText(/подходит несколько ресурсов GA4/);
      await userEvent.click(none());
      expect(none().checked).toBe(true);
      expect(screen.queryByText(/подходит несколько ресурсов GA4/)).toBeNull();
      await userEvent.click(screen.getByRole("radio", { name: /Ресурс 222/ }));
      await userEvent.click(screen.getByRole("button", { name: "Сохранить и дальше" }));
      expect(api.saveGoogleSite).toHaveBeenCalledWith(expect.objectContaining({ ga4_property_id: "222" }));
    });

    it("ушли с шага и вернулись: выбор на месте; сменился доступ: выбор прежнего аккаунта не переносится", async () => {
      const api = await show(step(), withConn(), two());
      await userEvent.click(await screen.findByRole("radio", { name: /Ресурс 222/ }));
      await userEvent.click(screen.getByText("переключить шаг"));
      await userEvent.click(screen.getByText("переключить шаг"));
      expect(((await screen.findByRole("radio", { name: /Ресурс 222/ })) as HTMLInputElement).checked).toBe(true);
      api.me.mockResolvedValue(withConn({ updated_at: "2026-12-22T12:00:00Z" }));
      await userEvent.click(screen.getByText("перечитать"));
      await waitFor(() => expect((screen.getByRole("radio", { name: /Ресурс 222/ }) as HTMLInputElement).checked).toBe(false));
    });
  });

  describe("GA4 у клиента с уже выбранным Search Console (#1046)", () => {
    const old = (over: Partial<Me["site"]> = {}) => withConn({}, { google_offered: ["gsc"], site: { ...site, gsc_site_url: "sc-domain:ventprom.example", ...over } });
    const radio = () => screen.findByRole("radio", { name: /ВентПром, сайт/ }) as Promise<HTMLInputElement>;
    const none = () => within(document.querySelector("[data-ga4-extra]") as HTMLElement).getByRole("radio", { name: "Не выбирать" }) as HTMLInputElement;

    it("единственный подходящий ресурс отмечен сам и сохраняется кнопкой", async () => {
      const api = await show(step(), old());
      expect((await radio()).checked).toBe(true);
      expect(api.saveGoogleSite).not.toHaveBeenCalled();
      await userEvent.click(screen.getByRole("button", { name: "Сохранить и дальше" }));
      expect(api.saveGoogleSite).toHaveBeenCalledWith(expect.objectContaining({ ga4_property_id: "111" }));
    });

    it("человек отказывался: ресурс сам не отмечается и не отправляется", async () => {
      const api = await show(step(), old({ ga4_declined: true }));
      expect((await radio()).checked).toBe(false);
      expect(none().checked).toBe(true);
      await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
      expect(api.saveGoogleSite).not.toHaveBeenCalled();
    });

    it("«Не выбирать» поверх отмеченного заранее: отказ уходит на сервер", async () => {
      const api = await show(step(), old());
      await radio();
      await userEvent.click(none());
      await userEvent.click(screen.getByRole("button", { name: "Сохранить и дальше" }));
      expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), ga4_property_id: null });
    });

    it("«Не выбирать» без подходящих ресурсов тоже запоминается", async () => {
      const unread = { ...discover().analytics.items[1] };
      const api = await show(step(), old(), { discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "ok", items: [unread] } })) });
      await userEvent.click(await screen.findByRole("radio", { name: /Другой/ }));
      await userEvent.click(none());
      await userEvent.click(screen.getByRole("button", { name: "Сохранить и дальше" }));
      expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), ga4_property_id: null });
    });

    it("«Снять выбор» у сохраненного: после перечитывания ресурс не отмечается снова", async () => {
      const [fit] = discover().analytics.items;
      const stale = { ...discover().analytics.items[1], property_id: "333", name: "Чужой", fits: false, streams: [] };
      const api = await show(step(), old({ ga4_property_id: "333" }), {
        saveGoogleSite: vi.fn().mockResolvedValue({}),
        discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "ok", items: [fit, stale] } })),
      });
      api.me.mockResolvedValue(old({ ga4_declined: true }));
      await userEvent.click(await screen.findByRole("button", { name: "Снять выбор" }));
      await waitFor(() => expect(none().checked).toBe(true));
      expect((await radio()).checked).toBe(false);
    });
  });

  it("не подключен: объяснение, что шаг необязательный, и кнопка подключения; поиска нет", async () => {
    const api = await show(step(), base);
    expect(screen.getByText("По желанию")).toBeTruthy();
    expect(screen.getByText("Доступ только на чтение, это не вход в кабинет.")).toBeTruthy();
    // Подробности о данных Google под раскрытием, ссылка на политику видна сразу.
    expect(screen.getByText("Подробнее").closest("details")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Политика конфиденциальности" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Подключить Google" }));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(api.discoverGoogle).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Пропустить, подключу позже" }));
    expect(next).toHaveBeenCalled();
  });

  it("Google подключен, сайт не выбран: «Search Console не подключен» не пишем (№1206, замечание 53)", async () => {
    await show(step(), withConn({ scopes: [GSC_SCOPE] }));
    await waitFor(() => expect(document.querySelector("[data-google-now]")!.textContent).toMatch(/^Сейчас: Search Console подключен, сайт не выбран/));
  });
  it("Google подключен, сайт добавляет карточка «Сайт в Google»: так и пишем, а без права пишем «не подключен»", async () => {
    await show(step(), withConn({ scopes: [GSC_SCOPE] }, { google_site_add: true }), { discoverGoogle: vi.fn().mockResolvedValue(discover({ search_console: { status: "none", items: [] } })), getGoogleSiteAdd: vi.fn().mockResolvedValue({ status: "active", need: "install_code", busy: false, can_start: false, tag: null, site: null, channel: "other", by_link: false, version: "v1", checked_at: null }) });
    await waitFor(() => expect(document.querySelector("[data-google-now]")!.textContent).toMatch(/^Сейчас: Search Console подключен, сайт пока не добавлен/));
    cleanup();
    await show(step(), withConn({ scopes: [GA4_SCOPE] }));
    expect(document.querySelector("[data-google-now]")!.textContent).toMatch(/^Сейчас: Search Console не подключен/);
  });

  it("GA4 в блоке «Дополнительно»: объяснено, почему не всем, новый счетчик ставить не просим (решение 802), согласия не нужно (решение владельца 19.12)", async () => {
    const d = discover({ analytics: { status: "none", items: [] } });
    await show(step(), withConn({}, { site: { ...base.site!, gsc_site_url: "sc-domain:ventprom.example" } }), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect(document.querySelector("[data-ga4-extra]")!.textContent).toMatch(/Дополнительно: Google Analytics 4/);
    expect(document.querySelector("[data-ga4-what]")!.textContent).toMatch(/счетчик посещаемости Google, как Яндекс Метрика\. Для продвижения он не обязателен/);
    expect(document.querySelector("[data-ga4-why]")!.textContent).toMatch(/трансграничной передачей персональных данных/);
    expect(document.querySelector("[data-ga4-why]")!.textContent).toMatch(/решаете вы/);
    expect(document.querySelector("[data-google-now]")!.textContent).toBe("Сейчас: Search Console подключен, GA4 не подключен (по желанию).");
    await consent();
    await screen.findByText(/В GA4 на этом аккаунте Google ресурсов нет\. Ставить новый счетчик мы не предлагаем/);
    expect(document.querySelector('[data-step="ga4-create"]')).toBeNull();
    expect(document.querySelector('[data-step="ga4-tag"]')).toBeNull();
    expect(screen.queryByText(/поставьте тег/)).toBeNull();
  });

  it("сбой поиска GA4 виден сразу, без согласия (решение владельца 19.12), и «Повторить поиск» доступен", async () => {
    const own = { site: { ...base.site!, gsc_site_url: "sc-domain:ventprom.example" } };
    await show(step(), withConn({}, own), { discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "error", error: "app_unavailable", items: [] } })) });
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await screen.findByText(/на нашей стороне/);
    expect(screen.getByRole("button", { name: "Повторить поиск" })).toBeTruthy();
    expect(screen.queryByText(/создайте ресурс/)).toBeNull();
  });

  it("GA4 «не выдано» в ответе поиска: совета «ничего делать не надо» рядом с «подключите заново» нет", async () => {
    const own = { site: { ...base.site!, gsc_site_url: "sc-domain:ventprom.example" } };
    await show(step(), withConn({}, own), { discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "not_granted", items: [] } })) });
    await consent();
    await screen.findByText(/Доступ к GA4 вы не выдали/);
    expect(document.querySelector("[data-ga4-skip]")).toBeNull();
  });

  it("шаг: «Подключить Google заново» всегда просит и GA4 (решение владельца 19.12)", async () => {
    const broken: Partial<Connection> = { status: "action_required", reason: "refresh_rejected", scopes: [GSC_SCOPE, GA4_SCOPE] };
    const api = await show(step(), withConn(broken));
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Google заново" }));
    await waitFor(() => expect(api.startGoogleConnect).toHaveBeenCalledWith({ ga4: true }));
    cleanup();
    const api2 = await show(step(), withConn(broken));
    await consent();
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Google заново" }));
    await waitFor(() => expect(api2.startGoogleConnect).toHaveBeenCalledWith({ ga4: true }));
    cleanup();
    const api3 = await show(step(), withConn(broken, { site: { ...base.site!, ga4_property_id: "999" } }));
    await userEvent.click(await screen.findByRole("button", { name: "Подключить Google заново" }));
    await waitFor(() => expect(api3.startGoogleConnect).toHaveBeenCalledWith({ ga4: true }));
  });

  it("решение владельца 19.12: галочки согласия на GA4 нет, «Подключить Google» сразу просит и GA4, выбор GA4 открыт после подключения", async () => {
    const api = await show(step(), base);
    await consent();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.getByText("При подключении Google выше мы попросим и доступ к GA4.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Подключить Google" }));
    await waitFor(() => expect(api.startGoogleConnect).toHaveBeenCalledWith({ ga4: true }));
    cleanup();
    await show(step(), withConn({ scopes: [GSC_SCOPE, GA4_SCOPE] }));
    expect(await screen.findByRole("group", { name: "Ресурс в GA4" })).toBeTruthy();
  });

  it("ресурс GA4 занят другим проектом: «ничего делать не надо» и «создайте» не показываются", async () => {
    const own = { site: { ...base.site!, gsc_site_url: "sc-domain:ventprom.example" } };
    const d = discover({ analytics: { status: "ok", items: [{ property_id: "111", name: "ВентПром, сайт", account: "А", streams: [{ measurement_id: "G-1", uri: "https://ventprom.example" }], suggested: true, fits: true, in_other_project: { name: "Лида" }, selected: false }] } });
    await show(step(), withConn({}, own), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    await screen.findByText(/уже подключен в проекте «Лида»/);
    expect(document.querySelector("[data-ga4-skip]")).toBeNull();
  });

  it("ресурсы GA4 не проверены: после согласия подсказка выбрать из списка, совета создавать новый нет", async () => {
    const own = { site: { ...base.site!, gsc_site_url: "sc-domain:ventprom.example" } };
    const d = discover({ analytics: { status: "ok", items: [{ property_id: "222", name: "Другой", account: "", streams: null, fits: null, in_other_project: null, selected: false }] } });
    await show(step(), withConn({}, own), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    await screen.findByText(/Новый ресурс не создавайте/);
    expect(screen.queryByText(/создайте ресурс/)).toBeNull();
  });

  it("ничего не выбрано и Google еще не подключен: объяснение есть, строки «Сейчас» нет", async () => {
    await show(step(), base);
    expect(document.querySelector("[data-ga4-what]")).not.toBeNull();
    expect(document.querySelector("[data-google-now]")).toBeNull();
  });
  it("подходящий сайт выбран заранее, GA4 нет; чужие скрыты за ссылкой, непроверенный GA4 выбирается отдельной группой без предвыбора", async () => {
    await show(step(), withConn());
    await consent();
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect((screen.getByRole("radio", { name: /^ventprom\.example.*Сайт подтвержден/ }) as HTMLInputElement).checked).toBe(true);
    // GA4 (решение владельца 19.12): подходящий уже установленный ресурс выбран заранее, как Search Console
    expect((screen.getByRole("radio", { name: /ВентПром, сайт/ }) as HTMLInputElement).checked).toBe(true);
    // По умолчанию чужого нет ни в виде выбора, ни в виде текста.
    expect(screen.queryByText(/old\.example/)).toBeNull();
    expect(screen.queryByText(/unverified\.example/)).toBeNull();
    expect(screen.getAllByRole("radio", { name: "Не выбирать" })).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Показать другие ресурсы этого аккаунта (2)" })).toBeTruthy(); // Search Console
    // GA4 «Другой» (адрес не читали): не спрятан, выбирается и проверяется сервером при сохранении (Issue #704); предвыбран только подходящий
    const tryable = screen.getByRole("radio", { name: /Другой/ }) as HTMLInputElement;
    expect(tryable.disabled).toBe(false);
    expect(tryable.checked).toBe(false);
    expect(screen.getByText("Ресурсы, у которых адрес сайта мы не проверили")).toBeTruthy();
  });

  it("ссылка раскрывает остальное без выбора: «относятся к другому сайту»; у GA4 чужого нет в списке выбора", async () => {
    await show(step(), withConn());
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    const radiosBefore = screen.getAllByRole("radio").length;
    await userEvent.click(screen.getByRole("button", { name: "Показать другие ресурсы этого аккаунта (2)" }));
    expect(screen.getByText(/old\.example/)).toBeTruthy();
    expect(screen.getByText(/unverified\.example/)).toBeTruthy();
    expect(screen.getByText(/Не выбираются: относятся к другому сайту/)).toBeTruthy();
    expect(screen.getAllByRole("radio")).toHaveLength(radiosBefore); // новых выборов не появилось
    await userEvent.click(screen.getByRole("button", { name: "Скрыть другие ресурсы" }));
    expect(screen.queryByText(/old\.example/)).toBeNull();
  });

  it("ресурс GA4 из чужого сайта по данным потоков остается за ссылкой и не выбирается, непроверенный рядом выбирается (Issue #704)", async () => {
    const d = discover({ analytics: { status: "ok", items: [
      { property_id: "111", name: "ВентПром, сайт", account: "ВентПром", streams: [{ measurement_id: "G-1", uri: "https://ventprom.example" }], suggested: true, fits: true, in_other_project: null, selected: false },
      { property_id: "333", name: "Чужой сайт", account: "Иной", streams: [{ measurement_id: "G-3", uri: "https://other.example" }], suggested: false, fits: false, in_other_project: null, selected: false },
      { property_id: "444", name: "Непроверенный", account: "Иной", streams: null, suggested: false, fits: null, in_other_project: null, selected: false },
    ] } });
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    await screen.findByRole("radio", { name: /Непроверенный/ });
    expect(screen.queryByRole("radio", { name: /Чужой сайт/ })).toBeNull();
    expect(screen.queryByText(/Чужой сайт/)).toBeNull();
  });

  it("аккаунт с больше чем 20 ресурсами: 25-й не прочитан, его выбирают из списка, сервер проверяет при сохранении (Issue #704)", async () => {
    const items = Array.from({ length: 25 }, (_, i) => {
      const n = i + 1;
      return n <= 20
        ? { property_id: String(1000 + n), name: `Чужой ${n}`, account: "A", streams: [{ measurement_id: `G-X${n}AAAA`, uri: `https://other${n}.example` }], suggested: false, fits: false as boolean | null, in_other_project: null, selected: false }
        : { property_id: String(1000 + n), name: n === 25 ? "Ресурс нашего сайта" : `Не прочитан ${n}`, account: "A", streams: null, suggested: false, fits: null as boolean | null, in_other_project: null, selected: false };
    });
    const d = discover({ analytics: { status: "ok", items } });
    const api = await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    const ours = (await screen.findByRole("radio", { name: /Ресурс нашего сайта/ })) as HTMLInputElement;
    expect(ours.checked).toBe(false); // без предвыбора: «Все верно» не нажимается вслепую
    await userEvent.click(ours);
    expect(ours.checked).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: /Сохранить и дальше|Все верно|Дальше/ }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalled());
    expect(api.saveGoogleSite.mock.calls[0][0]).toMatchObject({ ga4_property_id: "1025" });
  });

  it("номер ресурса можно ввести вручную: только цифры, отправляется как есть, ошибка сервера показывается и выбор не сохраняется (Issue #704)", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("resource_mismatch", 422));
    const api = await show(step(), withConn(), { saveGoogleSite: save });
    await consent();
    const input = (await screen.findByLabelText(/Номер нужного ресурса/)) as HTMLInputElement;
    await userEvent.type(input, "12ab");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText(/только из цифр/)).toBeTruthy();
    await userEvent.clear(input);
    await userEvent.type(input, "properties/424242");
    expect(screen.getByText(/Выбран ресурс № 424242: проверим при сохранении/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: /Сохранить и дальше|Дальше/ }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalled());
    expect(save.mock.calls[0][0]).toMatchObject({ ga4_property_id: "424242" });
    await screen.findByText(/Этот ресурс не подходит: он относится к другому сайту или его нет среди ресурсов/);
    expect(next).not.toHaveBeenCalled();
  });

  it("введенный номер испорчен правкой: выбор возвращается к сохраненному, невалидное не уходит на сервер", async () => {
    const api = await show(step(), withConn());
    await consent();
    const input = (await screen.findByLabelText(/Номер нужного ресурса/)) as HTMLInputElement;
    await userEvent.type(input, "555");
    await userEvent.type(input, "x");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    // выбрано ничего нового: подходящий ресурс остался предвыбранным, кнопка «Все верно» сохраняет его, а не 555
    await userEvent.click(screen.getByRole("button", { name: /Все верно|Сохранить и дальше|Дальше/ }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalled());
    expect(JSON.stringify(api.saveGoogleSite.mock.calls[0][0])).not.toContain("555");
  });

  it("выбор, которого на экране больше нет (после «Проверить снова» ресурс стал чужим): не остается невидимо в силе (приемка PR 732, О1)", async () => {
    const ga = (fits: boolean | null) => discover({ analytics: { status: "ok", items: [{ property_id: "222", name: "Другой", account: "Иной", streams: fits === null ? null : [{ measurement_id: "G-2", uri: "https://other.example" }], suggested: false, fits, in_other_project: null, selected: false }] } });
    const discoverGoogle = vi.fn().mockResolvedValueOnce(ga(null)).mockResolvedValue(ga(false));
    const api = await show(step(), withConn(), { discoverGoogle });
    await consent();
    await userEvent.click(await screen.findByRole("radio", { name: /Другой/ }));
    await userEvent.click(screen.getByRole("button", { name: "Проверить снова" }));
    await waitFor(() => expect(screen.queryByRole("radio", { name: /Другой/ })).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: /Сохранить и дальше|Все верно|Дальше/ }));
    await waitFor(() => expect(next).toHaveBeenCalled());
    expect(api.saveGoogleSite.mock.calls.map((c) => JSON.stringify(c[0])).join()).not.toContain("222");
  });

  it("список ресурсов обрезан (100): сохраненный по номеру ресурс не называется отсутствующим (приемка PR 732, О2)", async () => {
    const items = Array.from({ length: 100 }, (_, i) => ({ property_id: String(1000 + i), name: `Чужой ${i}`, account: "A", streams: [{ measurement_id: `G-X${i}AAAA`, uri: `https://other${i}.example` }], suggested: false, fits: false as boolean | null, in_other_project: null, selected: false }));
    const me = withConn({}, { site: { ...site, ga4_property_id: "424242" } });
    // Search Console без подходящего сайта: «не тот аккаунт Google» все равно не утверждаем, ресурс GA4 у клиента выбран
    const sc = { status: "ok" as const, items: [{ site_url: "https://old.example/", permission: "siteOwner" as const, verified: true, suggested: false, fits: false, selected: false }] };
    await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(discover({ search_console: sc, analytics: { status: "ok", items } })) });
    await screen.findByText(/Ресурс в GA4/);
    expect(screen.queryByText(/на этом доступе Google такого нет/)).toBeNull();
    // выбор виден и снимается явно; призывов «выберите» и «добавьте по шагам ниже» нет (приемка PR 732 на 170ef12, О1)
    expect(document.querySelector("[data-cut-saved]")?.textContent).toContain("№424242");
    expect(document.querySelector("[data-cut-saved]")?.textContent).toContain("мы показываем первые 100 ресурсов");
    expect(screen.queryByText(/Google отдает/)).toBeNull(); // предел наш, не Google
    expect(screen.queryByText(/Автоматически подобрать ресурс/)).toBeNull();
    expect(screen.queryByText(/Подходящего ресурса нет: добавьте его по шагам ниже/)).toBeNull();
    expect([...document.querySelectorAll("[data-step]")].map((e) => e.getAttribute("data-step"))).not.toContain("ga4-unchecked");
    expect(document.querySelector("[data-check-account]")).toBeNull();
  });

  it("список обрезан (100): 20 чужих и 80 непроверенных, сохранен номер вне списка: он виден, а группа непроверенных не зовет выбрать заново, «Снять выбор» работает", async () => {
    const items = Array.from({ length: 100 }, (_, i) => i < 20
      ? { property_id: String(1000 + i), name: `Чужой ${i}`, account: "A", streams: [{ measurement_id: `G-X${i}AAAA`, uri: `https://other${i}.example` }], suggested: false, fits: false as boolean | null, in_other_project: null, selected: false }
      : { property_id: String(1000 + i), name: `Не прочитан ${i}`, account: "A", streams: null, suggested: false, fits: null as boolean | null, in_other_project: null, selected: false });
    const me = withConn({}, { site: { ...site, ga4_property_id: "424242" } });
    const api = await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "ok", items } })) });
    await screen.findByText(/Ресурс в GA4/);
    const row = document.querySelector("[data-cut-saved]") as HTMLElement;
    expect(row.textContent).toContain("№424242");
    expect(screen.queryByText(/Автоматически подобрать ресурс/)).toBeNull();
    await userEvent.click(within(row).getByRole("button", { name: "Снять выбор" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), ga4_property_id: null }));
  });

  it("сохраненный непроверенный ресурс остается выбранным и выбираемым, без «не удалось проверить» и «другого аккаунта» (приемка PR 732, О3)", async () => {
    const d = discover({
      search_console: { status: "ok", items: [{ site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: false }] },
      analytics: { status: "ok", items: [
        { property_id: "1025", name: "Наш ресурс", account: "A", streams: null, suggested: false, fits: null, in_other_project: null, selected: true },
        { property_id: "1001", name: "Чужой", account: "A", streams: [{ measurement_id: "G-X1AAAA", uri: "https://other.example" }], suggested: false, fits: false, in_other_project: null, selected: false },
      ] },
    });
    const me = withConn({}, { site: { ...site, ga4_property_id: "1025" } });
    await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(d) });
    const r = (await screen.findByRole("radio", { name: /Наш ресурс/ })) as HTMLInputElement;
    expect(r.checked).toBe(true);
    expect(r.disabled).toBe(false);
    expect(screen.queryByText(/Не выбирается: не удалось проверить/)).toBeNull();
    expect(document.querySelector("[data-check-account]")).toBeNull();
    expect(screen.queryByText(/Сейчас подключен один аккаунт Google/)).toBeNull();
  });

  it("введенный и затем испорченный номер возвращает выбор по умолчанию: у GA4 это подходящий ресурс (приемка PR 732, О4; решение владельца 19.12)", async () => {
    await show(step(), withConn());
    await consent();
    const input = (await screen.findByLabelText(/Номер нужного ресурса/)) as HTMLInputElement;
    const fit = () => screen.getByRole("radio", { name: /ВентПром, сайт/ }) as HTMLInputElement;
    expect(fit().checked).toBe(true);
    await userEvent.type(input, "555");
    expect(fit().checked).toBe(false);
    await userEvent.type(input, "x");
    expect(fit().checked).toBe(true);
    expect(screen.getByRole("button", { name: "Все верно" })).toBeTruthy(); // Search Console предвыбран
  });

  it("введенный номер, а после «Проверить снова» поля номера больше нет: номер не уходит на сервер (вторая приемка PR 732, О1)", async () => {
    const ga = (fits: boolean | null) => discover({ analytics: { status: "ok", items: [{ property_id: "222", name: "Другой", account: "Иной", streams: fits === null ? null : [{ measurement_id: "G-2", uri: "https://other.example" }], suggested: false, fits, in_other_project: null, selected: false }] } });
    const discoverGoogle = vi.fn().mockResolvedValueOnce(ga(null)).mockResolvedValue(ga(false));
    const api = await show(step(), withConn(), { discoverGoogle });
    await consent();
    await userEvent.type(await screen.findByLabelText(/Номер нужного ресурса/), "777");
    await userEvent.click(screen.getByRole("button", { name: "Проверить снова" }));
    await waitFor(() => expect(screen.queryByLabelText(/Номер нужного ресурса/)).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: /Сохранить и дальше|Все верно|Дальше/ }));
    await waitFor(() => expect(next).toHaveBeenCalled());
    expect(api.saveGoogleSite.mock.calls.map((c) => JSON.stringify(c[0])).join()).not.toContain("777");
  });

  it("клиент снял непроверенный ресурс и вернулся на шаг: устаревший флаг selected не возвращает его предвыбором (вторая приемка PR 732, О2)", async () => {
    const d = discover({ search_console: { status: "ok", items: [] }, analytics: { status: "ok", items: [
      { property_id: "1025", name: "Наш", account: "A", streams: null, suggested: false, fits: null, in_other_project: null, selected: true },
      { property_id: "1026", name: "Второй", account: "A", streams: null, suggested: false, fits: null, in_other_project: null, selected: false },
    ] } });
    // сохраненного выбора в проекте уже нет (me.site.ga4_property_id = null), а ответ поиска из памяти страницы еще помнит selected
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    const r = (await screen.findByRole("radio", { name: /Наш/ })) as HTMLInputElement;
    expect(r.checked).toBe(false);
    expect(r.disabled).toBe(false); // остается выбираемым, в группе непроверенных
    expect(r.closest("[data-tryable]")).not.toBeNull();
    expect(screen.queryByRole("button", { name: "Все верно" })).toBeNull();
  });

  it("единственный непроверенный ресурс с устаревшим флагом selected: выбирается, поле номера есть, «другого аккаунта» нет (вторая дельта-приемка PR 732, Д1)", async () => {
    const d = discover({ search_console: { status: "ok", items: [{ site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: false }] }, analytics: { status: "ok", items: [
      { property_id: "1025", name: "Наш", account: "A", streams: null, suggested: false, fits: null, in_other_project: null, selected: true },
    ] } });
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    const r = (await screen.findByRole("radio", { name: /Наш/ })) as HTMLInputElement;
    expect(r.disabled).toBe(false);
    expect(screen.getByLabelText(/Номер нужного ресурса/)).toBeTruthy();
    expect(screen.queryByText(/Не выбирается: не удалось проверить/)).toBeNull();
    expect(screen.queryByText(/Сейчас подключен один аккаунт Google/)).toBeNull();
  });

  it("выдан только Search Console, сервер предлагает только GA4: под GA4 нет совета «подключите заново», сказано «только вместо Search Console» (Issue #561)", async () => {
    const d = discover({ analytics: { status: "not_granted", items: [] } });
    const me = withConn({ scopes: [GSC_SCOPE] }, { google_offered: ["ga4"] });
    await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    await screen.findByText(/Доступ к GA4 вы не выдали/);
    expect(screen.getAllByText(/только вместо Search Console/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/подключите Google заново и отметьте/)).toBeNull();
  });

  it("устаревший selected у единственного непроверенного ресурса: под GA4 «Новый пока не создавайте», а не «добавьте по шагам ниже» (третья дельта-приемка PR 732, Д2)", async () => {
    const d = discover({ search_console: { status: "ok", items: [{ site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: false }] }, analytics: { status: "ok", items: [
      { property_id: "1025", name: "Наш", account: "A", streams: null, suggested: false, fits: null, in_other_project: null, selected: true },
    ] } });
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    await screen.findByRole("radio", { name: /Наш/ });
    expect(screen.queryByText(/Подходящего ресурса нет: добавьте его по шагам ниже/)).toBeNull();
    expect([...document.querySelectorAll("[data-step]")].map((e) => e.getAttribute("data-step"))).toContain("ga4-unchecked");
  });

  it("группа непроверенных пропала и вернулась: введенный раньше номер в поле не всплывает", async () => {
    const ga = (items: GoogleDiscoverResponse["analytics"]["items"]) => discover({ search_console: { status: "ok", items: [{ site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: false }] }, analytics: { status: "ok", items } });
    const unchecked = { property_id: "222", name: "Другой", account: "Иной", streams: null, suggested: false, fits: null, in_other_project: null, selected: false };
    const fit = { property_id: "111", name: "ВентПром, сайт", account: "ВентПром", streams: [{ measurement_id: "G-1", uri: "https://ventprom.example" }], suggested: true, fits: true, in_other_project: null, selected: false };
    const discoverGoogle = vi.fn().mockResolvedValueOnce(ga([fit, unchecked])).mockResolvedValueOnce(ga([fit])).mockResolvedValue(ga([fit, unchecked]));
    await show(step(), withConn(), { discoverGoogle });
    await consent();
    await userEvent.type(await screen.findByLabelText(/Номер нужного ресурса/), "777");
    await userEvent.click(screen.getAllByRole("button", { name: "Проверить снова" })[0]);
    await waitFor(() => expect(screen.queryByLabelText(/Номер нужного ресурса/)).toBeNull());
    await userEvent.click(screen.getAllByRole("button", { name: "Проверить снова" })[0]);
    const again = (await screen.findByLabelText(/Номер нужного ресурса/)) as HTMLInputElement;
    expect(again.value).toBe("");
  });

  it("пробелы вокруг номера отбрасываются", async () => {
    await show(step(), withConn());
    await consent();
    const input = (await screen.findByLabelText(/Номер нужного ресурса/)) as HTMLInputElement;
    await userEvent.type(input, "  42 ");
    expect(screen.getByText(/Выбран ресурс № 42: проверим при сохранении/)).toBeTruthy();
  });

  it("выдан только GA4, сервер предлагает Search Console: под Search Console нет совета «подключите заново», сказано «только вместо GA4» (Issue #561)", async () => {
    const d = discover({ search_console: { status: "not_granted", items: [] } });
    const me = withConn({ scopes: [GA4_SCOPE] }, { google_offered: ["gsc"] });
    await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await screen.findByText(/Доступ к Search Console вы не выдали/);
    expect(screen.getAllByText(/только вместо GA4/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/подключите Google заново и отметьте/)).toBeNull();
  });

  it("ведущий ноль и лишний текст в номере не принимаются", async () => {
    const { manualPropertyId } = await import("./GoogleAccess");
    expect(manualPropertyId("0424242")).toBeNull();
    expect(manualPropertyId("№ 424242")).toBe("424242");
    expect(manualPropertyId("properties/9")).toBe("9");
    expect(manualPropertyId("1; drop")).toBeNull();
    expect(manualPropertyId("123456789012345678901")).toBeNull(); // 21 знак
    expect(manualPropertyId("")).toBeNull();
  });

  it("подходящий, но неподтвержденный сайт Search Console виден и не выбирается; предвыбора нет", async () => {
    const d = discover({ search_console: { status: "ok", items: [{ site_url: "sc-domain:ventprom.example", permission: "siteUnverifiedUser", verified: false, suggested: true, fits: true, selected: false }] } });
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    const r = await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect((r as HTMLInputElement).disabled).toBe(true);
    expect((r as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/Выбрать нельзя, пока сайт не подтвержден в Search Console/)).toBeTruthy();
  });

  it("ресурс GA4 в другом проекте: показан с названием проекта и не выбирается, предвыбора нет", async () => {
    const d = discover({
      analytics: { status: "ok", items: [{ property_id: "111", name: "ВентПром, сайт", account: "А", streams: [{ measurement_id: "G-1", uri: "https://ventprom.example" }], suggested: true, fits: true, in_other_project: { name: "Лида" }, selected: false }] },
    });
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    const r = await screen.findByRole("radio", { name: /ВентПром, сайт/ });
    expect((r as HTMLInputElement).disabled).toBe(true);
    expect((r as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/уже подключен в проекте «Лида»/)).toBeTruthy();
  });

  it("подходящих нет: понятное сообщение, подключение не блокируется, остальное за ссылкой", async () => {
    const d = discover({ search_console: { status: "ok", items: [{ site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: false }] }, analytics: { status: "ok", items: [{ property_id: "222", name: "Другой", account: "", streams: null, fits: null, in_other_project: null, selected: false }] } });
    const api = await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await consent();
    // ресурс GA4 есть, но адрес сайта в нем не прочитан: это «нет данных», создавать новый не предлагаем (приемка PR 687, О1)
    await screen.findByText(/Автоматически подобрать ресурс для сайта не удалось. Новый пока не создавайте/);
    expect(screen.getByText(/Подходящего сайта нет: добавьте его по шагам ниже/)).toBeTruthy();
    expect([...document.querySelectorAll("[data-step]")].map((e) => e.getAttribute("data-step"))).toEqual(["gsc-add", "gsc-verify", "ga4-unchecked", "check"]);
    // ресурс GA4 не проверен: «не тот аккаунт Google» не утверждаем (ресурс мог быть нашим)
    expect(document.querySelector("[data-check-account]")).toBeNull();
    expect(document.querySelectorAll("[data-ai-task]")).toHaveLength(1);
    // выбирается только непроверенный ресурс GA4 и «Не выбирать»; чужой сайт Search Console за ссылкой
    expect(screen.getAllByRole("radio").map((r) => r.getAttribute("name"))).toEqual(["Ресурс в GA4", "Ресурс в GA4"]);
    expect(screen.getAllByRole("button", { name: /Показать другие ресурсы этого аккаунта \(1\)/ })).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(api.saveGoogleSite).not.toHaveBeenCalled();
    expect(next).toHaveBeenCalledWith(false);
  });

  it("ранее выбранный сайт Search Console не относится к сайту: не снимается молча, отмечен, предложена замена", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "https://old.example/", ga4_declined: true } });
    const d = discover({ search_console: { status: "ok", items: [
      { site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: true },
      { site_url: "sc-domain:ventprom.example", permission: "siteOwner", verified: true, suggested: true, fits: true, selected: false },
    ] } });
    const api = await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await screen.findByText(/old\.example/);
    expect(screen.getByText(/не относится к вашему сайту/)).toBeTruthy();
    // Без действия клиента ничего не сохраняется и выбор не снимается.
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(api.saveGoogleSite).not.toHaveBeenCalled();
  });

  it("замена неподходящего выбора на единственный подходящий: по кнопке, сохраняется только после нажатия", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "https://old.example/", ga4_declined: true } });
    const d = discover({ search_console: { status: "ok", items: [
      { site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: true },
      { site_url: "sc-domain:ventprom.example", permission: "siteOwner", verified: true, suggested: true, fits: true, selected: false },
    ] } });
    const api = await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await userEvent.click(await screen.findByRole("button", { name: "Заменить на него" }));
    expect(api.saveGoogleSite).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и дальше" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: "sc-domain:ventprom.example" }));
  });

  it("ранее выбранный неподходящий и подходящих нет: подсказка добавить нужный ресурс, замены нет", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "https://old.example/" } });
    const d = discover({ search_console: { status: "ok", items: [{ site_url: "https://old.example/", permission: "siteOwner", verified: true, suggested: false, fits: false, selected: true }] } });
    await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(d) });
    await screen.findByText(/не относится к вашему сайту/);
    expect(screen.getByText(/добавьте и подтвердите нужный сайт в Search Console/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Заменить на него" })).toBeNull();
  });

  it("единственный подходящий предвыбран, но не сохранен до «Все верно»", async () => {
    const api = await show(step(), withConn());
    const btn = await screen.findByRole("button", { name: "Все верно" });
    expect(api.saveGoogleSite).not.toHaveBeenCalled();
    await userEvent.click(btn);
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledTimes(1));
  });

  it("сохраняет оба выбора одним запросом и идет дальше", async () => {
    const api = await show(step(), withConn());
    await consent();
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    // оба подходящих выбраны заранее (решение владельца 19.12): одно действие «Все верно»; флаг ga4_consent для совместимости
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "111", ga4_consent: true }));
    await waitFor(() => expect(next).toHaveBeenCalled());
  });

  it("можно выбрать один из двух: ресурс GA4 снят, сайт Search Console выбран", async () => {
    const api = await show(step(), withConn());
    await consent();
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    const ga = within(screen.getByRole("group", { name: "Ресурс в GA4" }));
    await userEvent.click(screen.getByRole("radio", { name: /ВентПром, сайт/ }));
    await userEvent.click(ga.getByRole("radio", { name: "Не выбирать" }));
    await userEvent.click(screen.getByRole("button", { name: /Сохранить и дальше|Все верно/ }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: null }));
  });

  it("снять выбор: сохраненный неподходящий сайт снимается явной кнопкой и уходит null", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "https://old.example/", ga4_property_id: "222" } });
    const api = await show(step(), me);
    await screen.findByText(/не относится к вашему сайту/);
    await userEvent.click(screen.getByRole("button", { name: "Снять выбор" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: null }));
  });

  it("снять выбор: сохраненный подходящий сайт заменяется на «Не выбирать» и уходит null", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "111" } });
    const api = await show(step(), me);
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect((screen.getByRole("radio", { name: /^ventprom\.example/ }) as HTMLInputElement).checked).toBe(true);
    const sc = within(screen.getByRole("group", { name: "Сайт в Search Console" }));
    await userEvent.click(sc.getByRole("radio", { name: "Не выбирать" }));
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и дальше" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: null }));
  });

  it("от GA4 отказались: заново не предлагается выбранным (снятое не возвращается)", async () => {
    const api = await show(step(), withConn({}, { site: { ...site, gsc_site_url: "sc-domain:ventprom.example", ga4_declined: true } }));
    await consent();
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect((screen.getByRole("radio", { name: /ВентПром, сайт/ }) as HTMLInputElement).checked).toBe(false);
    expect(within(screen.getByRole("group", { name: "Ресурс в GA4" })).getByRole("radio", { name: "Не выбирать" })).toHaveProperty("checked", true);
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(api.saveGoogleSite).not.toHaveBeenCalled();
  });

  it("без изменений запрос не уходит: «Дальше» просто идет дальше", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "111" } });
    const api = await show(step(), me);
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(api.saveGoogleSite).not.toHaveBeenCalled();
    expect(next).toHaveBeenCalled();
  });

  it("not_granted: пояснение вместо списка, сохраненный выбор этого сервиса не трогается", async () => {
    const api = await show(step(), withConn({ scopes: [GSC_SCOPE] }, { site: { ...site, ga4_property_id: "999" } }), {
      discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "not_granted", items: [] } })),
    });
    await screen.findByText(/Доступ к GA4 вы не выдали/);
    expect(screen.queryByRole("checkbox")).toBeNull(); // согласия на GA4 нет (решение владельца 19.12)
    expect(screen.getByText("№999")).toBeTruthy();
    await userEvent.click(screen.getByRole("radio", { name: /^ventprom\.example/ }));
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и дальше" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: "sc-domain:ventprom.example" }));
  });

  it("not_offered для GA4: блока GA4 нет, ошибки тоже, без «Повторить поиск», без призыва переподключиться; Search Console сохраняется", async () => {
    const me = withConn({ scopes: [GSC_SCOPE] }, { google_offered: ["gsc"] });
    const api = await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "not_offered", items: [] } })) });
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    // сервер GA4 не предлагает, права и выбора нет: не говорим о нем вовсе (выбор Кати 24.12.2026)
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByText(/GA4/)).toBeNull();
    expect(screen.queryByText(/bad_response/)).toBeNull();
    expect(screen.queryByText(/Не удалось получить данные/)).toBeNull();
    expect(screen.queryByText(/Доступ к GA4 вы не выдали/)).toBeNull();
    expect(screen.queryByText(/оба права/)).toBeNull();
    expect(screen.queryByText(/Выдан доступ только/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Повторить поиск" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Подключить Google заново/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: "sc-domain:ventprom.example" }));
    expect(next).toHaveBeenCalledWith(true);
  });

  it("сервер просит только Search Console, сайтов на аккаунте нет: «другой аккаунт Google» предлагаем, GA4 не называем (решение 1531)", async () => {
    await show(step(), withConn({ scopes: [GSC_SCOPE] }, { google_offered: ["gsc"] }), { discoverGoogle: vi.fn().mockResolvedValue(discover({ search_console: { status: "none", items: [] }, analytics: { status: "not_offered", items: [] } })) });
    await screen.findByRole("button", { name: "Подключить другой аккаунт Google" });
    expect(screen.queryByText(/GA4/)).toBeNull();
  });

  it("GA4 выдан раньше, сервер его больше не просит: у кнопки сказано, что новое подключение его отнимет (решение 1531)", async () => {
    const lost = (over: Partial<Me>) => withConn({ status: "action_required", reason: "refresh_rejected", scopes: [GSC_SCOPE, GA4_SCOPE] }, { site: { ...site, ga4_property_id: "111" }, ...over });
    await show(step(), lost({ google_offered: ["gsc"] }));
    expect(screen.getByRole("button", { name: "Подключить Google заново" })).toBeTruthy();
    expect(screen.getByText(/его числа перестанут обновляться/)).toBeTruthy();
    cleanup();
    await show(step(), lost({ google_offered: ["gsc", "ga4"] }));
    expect(screen.queryByText(/его числа перестанут обновляться/)).toBeNull();
  });

  it("not_offered для GA4 при сохраненном ранее ресурсе: выбор виден и его можно снять явно", async () => {
    const me = withConn({ scopes: [GSC_SCOPE] }, { google_offered: ["gsc"], site: { ...site, ga4_property_id: "999" } });
    const api = await show(step(), me, { discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "not_offered", items: [] } })) });
    await screen.findByText(/GA4 сейчас не подключаем/);
    expect(screen.getByText("№999")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Снять выбор" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), ga4_property_id: null }));
  });

  it("not_offered для Search Console: текст про сервис, который есть (GA4)", async () => {
    await show(step(), withConn({ scopes: [GA4_SCOPE] }, { google_offered: ["ga4"] }), { discoverGoogle: vi.fn().mockResolvedValue(discover({ search_console: { status: "not_offered", items: [] } })) });
    await screen.findByText(/Пока подключаем только GA4, Search Console появится позже/);
  });

  it("сохранять нечего: onNext(false), чтобы экран не писал «Сохранено»", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "sc-domain:ventprom.example", ga4_property_id: "111" } });
    await show(step(), me);
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(next).toHaveBeenCalledWith(false);
  });

  function Remount({ onClickLabel }: { onClickLabel: string }) {
    const [k, setK] = useState(0);
    return (
      <>
        <button onClick={() => setK((v) => v + 1)}>{onClickLabel}</button>
        <Wizard key={k} g />
      </>
    );
  }

  it("повторный вход в шаг в пределах 15 секунд: прежний список без нового запроса и без сбоя (Issue #576)", async () => {
    const discoverGoogle = vi.fn().mockResolvedValueOnce(discover()).mockRejectedValueOnce(new ApiRequestError("rate_limited", 429));
    await show(<Remount onClickLabel="зайти заново" />, withConn(), { discoverGoogle });
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await userEvent.click(screen.getByRole("button", { name: "зайти заново" }));
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect(screen.queryByText("Не удалось найти сайты и ресурсы")).toBeNull();
    expect(screen.queryByText(/Подождите несколько секунд и повторите/)).toBeNull();
    expect(discoverGoogle).toHaveBeenCalledTimes(1);
  });

  it("повторный вход позже 15 секунд и 429: показан прежний список с подсказкой, а не сбой", async () => {
    const discoverGoogle = vi.fn().mockResolvedValueOnce(discover()).mockRejectedValueOnce(new ApiRequestError("rate_limited", 429));
    await show(<Remount onClickLabel="зайти заново" />, withConn(), { discoverGoogle });
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    const real = Date.now();
    const spy = vi.spyOn(Date, "now").mockReturnValue(real + 20_000);
    try {
      await userEvent.click(screen.getByRole("button", { name: "зайти заново" }));
      await screen.findByText(/Подождите несколько секунд и повторите/);
      expect(screen.getByRole("radio", { name: /^ventprom\.example/ })).toBeTruthy();
      expect(screen.queryByText("Не удалось найти сайты и ресурсы")).toBeNull();
      expect(discoverGoogle).toHaveBeenCalledTimes(2);
    } finally {
      spy.mockRestore();
    }
  });

  it("сбой одного сервиса не прячет другой; сбой нашего приложения не просит переподключать", async () => {
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(discover({ analytics: { status: "error", error: "app_unavailable", items: [] } })) });
    await consent();
    await screen.findByText(/на нашей стороне/);
    expect(screen.getByRole("radio", { name: /^ventprom\.example/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Повторить поиск" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Подключить Google заново/ })).toBeNull();
  });

  it("none: пусто честно, без выдуманных предложений", async () => {
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockResolvedValue(discover({ search_console: { status: "none", items: [] } })) });
    await screen.findByText(/сайтов нет/);
  });

  it("выбранный раньше сайт пропал из списка нового доступа: предупреждение, не молчаливая подмена", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "https://gone.example/" } });
    await show(step(), me);
    await screen.findByText(/на этом доступе Google такого нет/);
  });

  it("сохраненного сайта нет в списке: «Дальше» его не стирает, снять можно только явно", async () => {
    const me = withConn({}, { site: { ...site, gsc_site_url: "https://gone.example/", ga4_declined: true } });
    const api = await show(step(), me);
    await screen.findByText(/на этом доступе Google такого нет/);
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(api.saveGoogleSite).not.toHaveBeenCalled();
    expect(next).toHaveBeenCalled();
  });

  it("422 host_mismatch при сохранении: понятный текст, дальше не идем", async () => {
    await show(step(), withConn(), { saveGoogleSite: vi.fn().mockRejectedValue(new ApiRequestError("host_mismatch", 422)) });
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("не совпадает с адресом вашего сайта"));
    expect(next).not.toHaveBeenCalled();
  });

  it("повторный вход в шаг не повторяет поиск: список остается, сервер лимит не трогаем", async () => {
    const api = await show(step(), withConn());
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await userEvent.click(screen.getByRole("button", { name: "переключить шаг" }));
    await userEvent.click(screen.getByRole("button", { name: "переключить шаг" }));
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    expect(api.discoverGoogle).toHaveBeenCalledTimes(1);
  });

  it("429 при повторе поиска: прежний список остается, текст «подождите несколько секунд и повторите»", async () => {
    const discoverGoogle = vi.fn().mockResolvedValueOnce(discover({ search_console: { status: "error", error: "unavailable", items: [] } })).mockRejectedValueOnce(new ApiRequestError("rate_limited", 429));
    await show(step(), withConn(), { discoverGoogle });
    await consent();
    await userEvent.click(await screen.findByRole("button", { name: "Повторить поиск" }));
    await screen.findByText(/Подождите несколько секунд и повторите/);
    expect(screen.queryByText("Не удалось найти сайты и ресурсы")).toBeNull();
    expect(screen.getByRole("radio", { name: /ВентПром, сайт/ })).toBeTruthy();
    expect(discoverGoogle).toHaveBeenCalledTimes(2);
  });

  it("429 на первом поиске (прежнего списка нет): повторяем сами один раз, ошибки не видно; список после повтора (Issue #695)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const discoverGoogle = vi.fn().mockRejectedValueOnce(new ApiRequestError("rate_limited", 429)).mockResolvedValue(discover());
      await show(step(), withConn(), { discoverGoogle });
      await waitFor(() => expect(discoverGoogle).toHaveBeenCalledTimes(1));
      expect(screen.queryByText("Не удалось найти сайты и ресурсы")).toBeNull();
      expect(screen.queryByText(/Подождите несколько секунд/)).toBeNull();
      await vi.advanceTimersByTimeAsync(16500);
      await screen.findByRole("radio", { name: /^ventprom\.example/ }); // GA4 списком только по согласию (решение 802)
      expect(discoverGoogle).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("429 и после повтора: понятный текст, а не «не удалось найти» без пояснения, без бесконечных повторов", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const discoverGoogle = vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429));
      await show(step(), withConn(), { discoverGoogle });
      await waitFor(() => expect(discoverGoogle).toHaveBeenCalledTimes(1));
      await vi.advanceTimersByTimeAsync(16500);
      await screen.findByText(/Подождите несколько секунд и повторите/);
      await vi.advanceTimersByTimeAsync(60000);
      expect(discoverGoogle).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("смена адреса сайта сбрасывает список: старые отметки не показываем, поиск идет заново", async () => {
    const me2 = withConn({}, { site: { ...site, url: "https://other.example" } });
    const disc2 = discover({ analytics: { status: "none", items: [] }, search_console: { status: "ok", items: [{ site_url: "sc-domain:other.example", permission: "siteOwner", verified: true, suggested: true, selected: false }] } });
    const discoverGoogle = vi.fn().mockResolvedValueOnce(discover()).mockResolvedValueOnce(disc2);
    const me = vi.fn().mockResolvedValueOnce(withConn()).mockResolvedValue(me2);
    await show(step(), withConn(), { discoverGoogle, me });
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await userEvent.click(screen.getByRole("button", { name: "перечитать" }));
    const r = await screen.findByRole("radio", { name: /other\.example/ });
    expect((r as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByRole("radio", { name: /^ventprom\.example/ })).toBeNull();
    expect(discoverGoogle).toHaveBeenCalledTimes(2);
  });

  it("смена адреса и 429: старый список не показываем, подсказка подождать и «Повторить поиск»", async () => {
    const me2 = withConn({}, { site: { ...site, url: "https://other.example" } });
    const discoverGoogle = vi.fn().mockResolvedValueOnce(discover()).mockRejectedValueOnce(new ApiRequestError("rate_limited", 429));
    const me = vi.fn().mockResolvedValueOnce(withConn()).mockResolvedValue(me2);
    await show(step(), withConn(), { discoverGoogle, me });
    await screen.findByRole("radio", { name: /^ventprom\.example/ });
    await userEvent.click(screen.getByRole("button", { name: "перечитать" }));
    await screen.findByText(/Подождите несколько секунд и повторите/);
    expect(screen.queryByRole("radio", { name: /^ventprom\.example/ })).toBeNull();
    expect(screen.getByRole("button", { name: /Повторить/ })).toBeTruthy();
  });

  it("reconnect_needed на повторе поиска при показанном списке: кнопка «Подключить Google заново»", async () => {
    const discoverGoogle = vi.fn().mockResolvedValueOnce(discover({ search_console: { status: "error", error: "unavailable", items: [] } })).mockRejectedValueOnce(new ApiRequestError("reconnect_needed", 409));
    await show(step(), withConn(), { discoverGoogle });
    await userEvent.click(await screen.findByRole("button", { name: "Повторить поиск" }));
    await screen.findByRole("button", { name: "Подключить Google заново" });
  });

  it("409 reconnect_needed при поиске: предлагаем подключить заново", async () => {
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockRejectedValue(new ApiRequestError("reconnect_needed", 409)) });
    await screen.findByText(/нужно выдать заново/);
    expect(screen.getAllByRole("button", { name: "Подключить Google заново" }).length).toBeGreaterThan(0);
  });

  it("подходящего сайта нет, ресурс GA4 выбран: «другой аккаунт Google» просит и GA4, рядом пояснение об экране проверки (Issue #557)", async () => {
    const empty = discover({ search_console: { status: "ok", items: [] }, analytics: { status: "ok", items: [] } });
    await show(step(), withConn({}, { site: { ...site, ga4_property_id: "111" } }), { discoverGoogle: vi.fn().mockResolvedValue(empty) });
    await screen.findByRole("button", { name: /другой аккаунт Google/ });
    expect(screen.getByText(/не прошло проверку Google/)).toBeTruthy();
  });

  it("409 reconnect_needed: кнопка просит и GA4, рядом пояснение об экране проверки, с выбранным ресурсом и без (Issue #557, решение владельца 19.12)", async () => {
    await show(step(), withConn({}, { site: { ...site, ga4_property_id: "111" } }), { discoverGoogle: vi.fn().mockRejectedValue(new ApiRequestError("reconnect_needed", 409)) });
    await screen.findByText(/нужно выдать заново/);
    expect(screen.getByText(/не прошло проверку Google/)).toBeTruthy();
    cleanup();
    await show(step(), withConn(), { discoverGoogle: vi.fn().mockRejectedValue(new ApiRequestError("reconnect_needed", 409)) });
    await screen.findByText(/нужно выдать заново/);
    expect(screen.getByText(/не прошло проверку Google/)).toBeTruthy();
  });
});

describe("ссылка на политику конфиденциальности у Google", () => {
  const check = () => {
    const a = screen.getByRole("link", { name: "Политика конфиденциальности" });
    expect(a.getAttribute("href")).toBe(LEGAL.policyUrl);
    expect(a.getAttribute("href")).toBe("https://echo-ai.tech/politika-konfidencialnosti/");
    expect(a.getAttribute("target")).toBe("_blank");
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
  };
  it("в карточке Google в настройках", async () => {
    await show(<GoogleCard />, base);
    check();
  });
  it("на шаге Google в мастере подключений", async () => {
    await show(<GoogleStep discover={{ state: { status: "idle" }, picks: {} } as never} onNext={vi.fn()} onBack={vi.fn()} />, base);
    check();
  });
});

describe("шаг Google: часть сайта и код GA4 на сайте (Issue #1206, раунд 7)", () => {
  const gsc = (path: string, part = false) => ({ site_url: `https://ventprom.example/${path}`, permission: "siteOwner", verified: true, suggested: true, fits: true, part, selected: false });
  const ga = (id: string, on_site: boolean | null) => ({ property_id: id, name: `Ресурс ${id}`, account: "", streams: [{ measurement_id: `G-${id}`, uri: "https://ventprom.example" }], suggested: true, fits: true, on_site, in_other_project: null, selected: false });
  function Step({ onNext }: { onNext: () => void }) {
    return <GoogleStep onNext={onNext} onBack={vi.fn()} discover={useGoogleDiscover(true)} />;
  }
  const open = (items: ReturnType<typeof gsc>[], props: ReturnType<typeof ga>[]) =>
    show(<Step onNext={vi.fn()} />, withConn(), { discoverGoogle: vi.fn().mockResolvedValue({ search_console: { status: "ok", items }, analytics: { status: "ok", items: props } }) });
  const radio = (name: RegExp) => screen.getByRole("radio", { name }) as HTMLInputElement;

  it("весь сайт выбран заранее, раздел помечен; из двух ресурсов GA4 выбран тот, чей код на сайте", async () => {
    const api = await open([gsc("archive/", true), gsc("")], [ga("111", false), ga("222", true)]);
    expect((await screen.findByRole("radio", { name: /archive.*Только раздел сайта/ }) as HTMLInputElement).checked).toBe(false);
    expect(radio(/222.*Код стоит на сайте/).checked).toBe(true);
    expect(radio(/111.*На сайте другой код/).checked).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Все верно" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith(expect.objectContaining({ gsc_site_url: "https://ventprom.example/", ga4_property_id: "222" })));
  });

  it("открыт только раздел, а код GA4 на сайте другой: ничего не выбрано, сказано, какой доступ попросить", async () => {
    const api = await open([gsc("archive/", true)], [ga("111", false)]);
    expect(await screen.findByText(/открыт только раздел сайта/)).toBeTruthy();
    expect(screen.getByText(/работает код другого ресурса GA4/)).toBeTruthy();
    expect(radio(/archive/).checked || radio(/Ресурс 111/).checked).toBe(false);
    await userEvent.click(screen.getAllByRole("button", { name: "Проверить снова" })[0]);
    await waitFor(() => expect(api.discoverGoogle).toHaveBeenCalledTimes(2));
    await userEvent.click(radio(/archive/)); // осознанно раздел выбрать можно
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и дальше" }));
    await waitFor(() => expect(api.saveGoogleSite).toHaveBeenCalledWith({ expected: expect.anything(), gsc_site_url: "https://ventprom.example/archive/" }));
  });

  it("часть ресурсов не прочитана: не утверждаем, что нужного в списке нет", async () => {
    await open([gsc("")], [ga("111", false), { ...ga("333", null), streams: null, fits: null, suggested: false } as unknown as ReturnType<typeof ga>]);
    expect(await screen.findByText(/На сайте другой код/)).toBeTruthy();
    expect(screen.queryByText(/работает код другого ресурса GA4/)).toBeNull();
  });

  it("старый сервер без новых полей: единственный ресурс выбран заранее, как раньше", async () => {
    await open([{ ...gsc(""), part: undefined as unknown as boolean }], [ga("111", undefined as unknown as null)]);
    expect((await screen.findByRole("radio", { name: /Ресурс 111/ }) as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByText(/только раздел сайта/i)).toBeNull();
  });
});
