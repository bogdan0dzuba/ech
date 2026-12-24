// Следующий шаг по доступам и сообщение разработчику (Issue #1219): кто смотрит, состояния подключений, тексты.
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Connection, Me, Site, SiteProbe } from "../api/types";
import { setSkipped } from "../connections";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import { accessSteps, ConnectAccessHelp, developerCase, developerMessage, domainForMessage, viewerOf, type DeveloperCase } from "./ConnectAccessHelp";

const probe = (over: Partial<SiteProbe> = {}): SiteProbe => ({
  url: "https://a.ru", checked_at: null, status: "ok", reason: null, engine: "tilda",
  counters: { status: "found", ids: ["12345678"] }, ga4: { status: "not_in_html", ids: [] }, ...over,
});
const link = (provider: "yandex" | "google", status: Connection["status"] = "connected", scopes: string[] = []): Connection => ({
  provider, status, scopes: provider === "google" && scopes.length === 0 ? [GSC_SCOPE] : scopes, updated_at: null,
});
const site = (over: Partial<Site> = {}): Site => ({
  url: "https://a.ru", engine: "tilda", metrika_counter_id: "12345678", webmaster_host_id: "host", ...over,
});
const me = (over: Partial<Me> = {}): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "i", email: null, yandex_linked: true },
  client: { id: "c", name: "А", slug: "a" }, platform_role: "client", membership_role: "owner", admin_sections: [],
  connections: [link("yandex")], site: site(), google_available: true, google_offered: ["gsc", "ga4"], ...over,
});
const team = (over: Partial<Me> = {}) => me({ platform_role: "admin", ...over });
const text = (p: SiteProbe, m: Me) => accessSteps(p, m).join("\n");
const empty = { connections: [] as Connection[], site: site({ metrika_counter_id: null, webmaster_host_id: null }) };

describe("счетчик и сайт ведет «Настройка сайта» (№1206)", () => {
  const lead = (ask: string, self = false) => ({ note: `Сделаем сами. ${ask}`, ask, to: "/connect#site-setup", label: "", self, manual: false });
  const none = me({ site: site({ metrika_counter_id: null, webmaster_host_id: null }) });
  it("просим ее шаг один раз, выбирать руками не просим", () => {
    const l = lead("Подтвердите, что доступ дал клиент");
    expect(accessSteps(probe(), none, new Set(), { metrika: l, webmaster: l })).toEqual(["Подтвердите, что доступ дал клиент. Что сделать, написано в «Подключениях», в карточке «Настройка сайта»."]);
  });
  it("от человека ничего не нужно: шага нет; ведет только счетчик: сайт выбирают по-прежнему", () => {
    expect(accessSteps(probe(), none, new Set(), { metrika: lead("", true), webmaster: lead("", true) })).toEqual([]);
    expect(accessSteps(probe(), none, new Set(), { metrika: lead("", true), webmaster: null })).toEqual(["Выберите сайт на шаге «Яндекс Вебмастер»."]);
  });
  it("права подтвердит настройка: «Нет доступа» не пишем; пропущенное не возвращаем", () => {
    const m = me({ site: site({ webmaster_rights: "needs_confirm" }) });
    expect(accessSteps(probe(), m, new Set(), { metrika: null, webmaster: lead("Сайт не открылся для проверки") })).toEqual([expect.stringContaining("Сайт не открылся для проверки")]);
    expect(accessSteps(probe(), m).join()).toContain("Нет доступа");
    expect(accessSteps(probe(), none, new Set(["metrika", "webmaster"]), { metrika: lead("а"), webmaster: lead("б") })).toEqual([]);
  });
});

it("сайт в Google добавляем сами: на шаг зовем, выбирать сайт не просим (№1206, замечание 53)", () => {
  const m = me({ connections: [link("yandex"), link("google")] });
  expect(text(probe(), m)).toContain("Выберите сайт Search Console на шаге «Google».");
  expect(text(probe(), { ...m, google_site_add: true })).toBe("Закончите подключение на шаге «Google».");
});

describe("Кто смотрит", () => {
  it("клиент-владелец и сотрудник сопровождения", () => {
    expect(viewerOf(me())).toBe("owner");
    expect(viewerOf(team())).toBe("team");
    expect(viewerOf(me({ platform_role: "super_admin" }))).toBe("team");
  });

  it("сотруднику не предлагают писать нам", () => {
    const hint = () => screen.getByText(/Мы его никуда не отправляем/).textContent;
    const { rerender } = render(<ConnectAccessHelp probe={probe()} me={me(empty)} />);
    expect(hint()).toContain("напишите нам");
    rerender(<ConnectAccessHelp probe={probe()} me={team(empty)} />);
    expect(hint()).not.toContain("напишите нам");
  });
});

describe("Следующий шаг", () => {
  it("подключения нет: сотруднику запросить доступы ссылкой, а не писать разработчику", () => {
    const steps = text(probe(), team(empty));
    expect(steps).toContain("Запросите доступы у клиента ссылкой");
    expect(steps).toContain("«Запросить доступы»");
    expect(steps).not.toContain("разработчик");
  });

  it("подключения нет: клиент подключает сам или отправляет ссылку тому, у кого доступ", () => {
    const steps = text(probe(), me(empty));
    expect(steps).toContain("Подключите Яндекс на экране «Подключения»");
    expect(steps).toContain("отправьте ему ссылку");
  });

  it("сайт не сохранен, Яндекса нет: сначала адрес, потом подключение", () => {
    const none = { connections: [] as Connection[] };
    for (const m of [me({ ...none, site: null }), me({ ...none, site: site({ url: "https://other.ru" }) })]) {
      expect(accessSteps(probe(), m)).toEqual(["Сохраните адрес сайта, затем подключите Яндекс на следующих шагах."]);
    }
    expect(text(probe(), team({ ...none, site: null }))).toContain("запросите доступы у клиента ссылкой");
  });

  it("сайт не сохранен, а Яндекс уже подключен входом: подключить его не просим", () => {
    for (const m of [me({ site: null }), me({ site: site({ url: "https://other.ru" }) }), team({ site: null })]) {
      const steps = text(probe(), m);
      expect(steps).toContain("Яндекс уже подключен");
      expect(steps).not.toContain("подключите Яндекс");
      expect(steps).not.toContain("затем запросите");
    }
    expect(text(probe(), me({ site: null, connections: [link("yandex", "revoked")] }))).toContain("Доступ к Яндексу отозван");
  });

  it("Яндекс подключен, а ресурсов нет: ссылка подключение не заменит, поэтому ее не советуем", () => {
    for (const m of [me({ site: null }), team({ site: null })]) {
      const steps = text(probe(), m);
      expect(steps).toContain("выдать доступ подключенному Яндекс ID");
      expect(steps).not.toContain("отправьте");
      expect(steps).not.toContain("запросите");
    }
  });

  it("www и путь в сохраненном адресе не делают сайт чужим", () => {
    expect(accessSteps(probe(), me({ site: site({ url: "https://www.a.ru/x" }) }))).toEqual([]);
  });

  it.each(["revoked", "action_required", "error"] as const)("Яндекс %s: подключить заново, а не к разработчику", (status) => {
    const own = text(probe(), me({ connections: [link("yandex", status)] }));
    expect(own).toContain(status === "revoked" ? "Доступ к Яндексу отозван" : "Доступ к Яндексу перестал работать");
    expect(own).toContain("Подключите заново");
    expect(own).not.toContain("разработчик");
    expect(text(probe(), team({ connections: [link("yandex", status)] }))).toContain("ссылкой еще раз");
  });

  it("права Вебмастера: пока не подтверждены, это шаг при любом состоянии, кроме ok", () => {
    expect(text(probe(), me({ site: site({ webmaster_rights: "needs_confirm" }) }))).toContain("Проверить права");
    expect(text(probe(), me({ site: site({ webmaster_rights: "checking" }) }))).toContain("Яндекс проверяет права");
    expect(text(probe(), me({ site: site({ webmaster_rights: "unavailable" }) }))).toContain("на шаге «Вебмастер».");
    expect(text(probe(), me({ site: site({ webmaster_rights: "host_missing", webmaster_host_id: null }) }))).toContain("Этого сайта нет в Вебмастере");
    expect(accessSteps(probe(), me({ site: site({ webmaster_rights: "host_missing", webmaster_host_id: null }) }))).toHaveLength(1);
    expect(accessSteps(probe(), me({ site: site({ webmaster_rights: "ok" }) }))).toEqual([]);
  });

  it("выбранный ресурс Google без права это шаг, не «действий не требуется»", () => {
    const gsc = site({ gsc_site_url: "https://a.ru/" });
    expect(text(probe(), me({ site: gsc, connections: [link("yandex"), link("google", "connected", [GA4_SCOPE])] }))).toContain("Search Console выбран, но доступ к нему не выдан");
    const ga = site({ ga4_property_id: "123" });
    expect(text(probe(), me({ site: ga, connections: [link("yandex"), link("google", "connected", [GSC_SCOPE])] }))).toContain("Google Analytics 4 выбран, но доступ к нему не выдан");
    expect(developerCase(probe(), me({ site: ga, connections: [link("yandex"), link("google", "connected", [GSC_SCOPE])] }))).toBeNull();
    // сервер сервис не предлагает: переподключение его не даст, шага нет
    expect(text(probe(), me({ site: ga, google_offered: ["gsc"], connections: [link("yandex"), link("google", "connected", [GSC_SCOPE])] }))).not.toContain("Google Analytics 4");
  });

  it("доступ по ссылке клиента: вход по ссылке, а не «подключите заново»", () => {
    const byLink = (provider: "yandex" | "google", status: Connection["status"], scopes: string[] = []): Connection => ({ ...link(provider, status, scopes), delegated: true });
    for (const m of [me({ connections: [byLink("yandex", "action_required")] }), team({ connections: [byLink("yandex", "action_required")] })]) {
      expect(text(probe(), m)).toContain("по ссылке клиента перестал работать. Попросите клиента войти еще раз по прежней ссылке");
      expect(text(probe(), m)).not.toContain("заново на экране");
    }
    const off = text(probe(), me({ site: null, connections: [byLink("yandex", "revoked")] }));
    expect(off).toContain("Прежняя ссылка его не вернет, отправьте клиенту новую");
    expect(off).not.toContain("заново на экране");
    const google = text(probe(), me({ connections: [link("yandex"), byLink("google", "action_required")] }));
    expect(google).toContain("Доступ к Google по ссылке клиента");
    const locked = text(probe(), me({ site: site({ ga4_property_id: "123" }), connections: [link("yandex"), byLink("google", "connected", [GSC_SCOPE])] }));
    expect(locked).toContain("сначала отключите Google в «Настройках» (числа Google и выбор ресурсов сотрутся), затем отправьте клиенту новую ссылку");
    expect(locked).not.toContain("подключите Google заново");
  });

  it("без права на оба сервиса Google совет один", () => {
    const both = site({ gsc_site_url: "https://a.ru/", ga4_property_id: "123" });
    const steps = accessSteps(probe(), me({ site: both, connections: [link("yandex"), link("google", "connected", ["openid"])] }));
    expect(steps).toHaveLength(1);
    expect(steps[0]).toContain("Search Console и Google Analytics 4 выбраны, но доступ к ним не выдан");
    expect(steps[0]).toContain("Чтобы добавить их");
  });

  it("выбранный ресурс без права, которого сервер не предлагает: шага нет, но «подключены» не пишем", () => {
    const m = me({ site: site({ ga4_property_id: "123" }), google_offered: ["gsc"], connections: [link("yandex"), link("google", "connected", [GSC_SCOPE])] });
    window.localStorage.clear();
    setSkipped("c", "google", true);
    expect(accessSteps(probe(), m, new Set(["google"]))).toEqual([]);
    render(<ConnectAccessHelp probe={probe()} me={m} />);
    expect(screen.getByText(/Обязательных шагов нет/)).toBeTruthy();
    expect(screen.queryByText(/действий не требуется/)).toBeNull();
    window.localStorage.clear();
  });

  it("пропущенное на «Подключениях» шагом не называем", () => {
    const m = me({ site: site({ metrika_counter_id: null, webmaster_host_id: null }), connections: [link("yandex"), link("google")] });
    const none = { status: "not_in_html" as const, ids: [] };
    expect(accessSteps(probe({ counters: none, ga4: none }), m, new Set(["metrika", "webmaster", "google"]))).toEqual([]);
    expect(accessSteps(probe(), m, new Set(["metrika"]))).toHaveLength(2);
  });

  it("счетчик на сайте есть, а в проекте не выбран: возможен аккаунт прежнего подрядчика", () => {
    const m = me({ site: site({ metrika_counter_id: null }) });
    expect(text(probe(), m)).toContain("у прежнего подрядчика");
    expect(developerCase(probe(), m)).toBe("contractor");
    // Вставка выключена: о чужом аккаунте она не говорит. Работает хотя бы одна: говорит.
    expect(developerCase(probe({ counters: { status: "found", ids: ["1", "2"], inactive: ["1", "2"] } }), m)).toBe("analytics");
    expect(developerCase(probe({ counters: { status: "found", ids: ["1", "2"], inactive: ["1"] } }), m)).toBe("contractor");
  });

  it("ни одного счетчика: сказано только при «не нашли», не при «не определили» и «нет данных»", () => {
    const none = { status: "not_in_html" as const, ids: [] };
    const m = me({ site: site({ metrika_counter_id: null }) });
    expect(text(probe({ counters: none, ga4: none }), m)).toContain("счетчики не нашли");
    expect(developerCase(probe({ counters: none, ga4: none }), m)).toBe("no_counter");
    expect(developerCase(probe({ counters: none, ga4: none }), m, true)).toBeNull(); // счетчик создает настройка сайта
    for (const status of ["not_determined", "no_data"] as const) {
      const p = probe({ counters: { status, ids: [] }, ga4: none });
      expect(text(p, m)).not.toContain("не нашли");
      expect(developerCase(p, m)).toBe("analytics");
    }
    expect(text(probe({ counters: none, ga4: undefined }), m)).not.toContain("не нашли");
  });

  it("Google и GA4 не обязательны: без них действий не требуется", () => {
    expect(accessSteps(probe(), me())).toEqual([]);
    expect(accessSteps(probe(), me({ connections: [link("yandex"), link("google", "revoked")] }))).toEqual([]);
    expect(accessSteps(probe(), me({ connections: [link("yandex"), link("google", "not_connected")] }))).toEqual([]);
    // подключен только Search Console, ресурс GA4 не выбран
    expect(accessSteps(probe(), me({ connections: [link("yandex"), link("google")], site: site({ gsc_site_url: "https://a.ru/", ga4_property_id: null }) }))).toEqual([]);
    // права на Search Console не выданы: ради выбора сайта не держим
    expect(accessSteps(probe(), me({ connections: [link("yandex"), link("google", "connected", [GA4_SCOPE])] }))).toEqual([]);
  });

  it("сломанный Google виден и при выключенном на сервере", () => {
    for (const status of ["action_required", "error"] as const) {
      expect(text(probe(), me({ google_available: false, connections: [link("yandex"), link("google", status)] }))).toContain("Подключение Google требует действия");
      expect(text(probe(), me({ connections: [link("yandex"), link("google", status)] }))).toContain("Доступ к Google перестал работать");
    }
  });

  it("Google подключен без сайта Search Console или сломан: шаг есть", () => {
    expect(text(probe(), me({ connections: [link("yandex"), link("google")] }))).toContain("Выберите сайт Search Console");
    expect(text(probe(), me({ connections: [link("yandex"), link("google", "action_required")] }))).toContain("Доступ к Google перестал работать");
  });
});

describe("Сообщение разработчику", () => {
  it("домен, без паролей и без чужих данных", () => {
    const kinds: DeveloperCase[] = ["analytics", "no_counter", "contractor", "site_access", "hosting", "platform"];
    for (const kind of kinds) {
      const message = developerMessage("a.ru", kind);
      expect(message).toContain("a.ru");
      expect(message).toContain("Пароли и ключи передавать не нужно");
      expect(message).not.toContain("12345678");
    }
  });

  it("первым предлагается подходящий случай", () => {
    expect(developerCase(probe(), me(empty))).toBe("analytics");
    expect(developerCase(probe({ engine: "unknown" }), me({ site: site({ engine: "unknown" }) }))).toBe("platform");
    expect(developerCase(probe({ domain: undefined }), me())).toBe("site_access");
  });

  it("счетчик или сайт Вебмастера не выбраны: есть шаг про каждый", () => {
    expect(text(probe({ counters: { status: "not_determined", ids: [] } }), me({ site: site({ metrika_counter_id: null }) }))).toBe("Выберите счетчик на шаге «Яндекс Метрика».");
    expect(text(probe(), me({ site: site({ webmaster_host_id: null }) }))).toBe("Выберите сайт на шаге «Яндекс Вебмастер».");
  });

  it("доступ сломан или нет прав Вебмастера: письмо разработчику не подставляется", () => {
    for (const status of ["revoked", "action_required", "error"] as const) {
      expect(developerCase(probe(), me({ connections: [link("yandex", status)] }))).toBeNull();
    }
    for (const status of ["action_required", "error"] as const) {
      expect(developerCase(probe(), me({ connections: [link("yandex"), link("google", status)] }))).toBeNull();
    }
    for (const webmaster_rights of ["needs_confirm", "host_missing", "checking", "unavailable"] as const) {
      expect(developerCase(probe(), me({ site: site({ webmaster_rights }) }))).toBeNull();
    }
    expect(developerCase(probe(), me({ connections: [link("yandex"), link("google", "revoked")] }))).toBe("site_access");
    expect(developerCase(probe(), me({ google_available: false, connections: [link("yandex"), link("google", "error")] }))).toBeNull();
    const none = { status: "not_in_html" as const, ids: [] };
    const lost = me({ connections: [link("yandex", "revoked")], site: site({ metrika_counter_id: null }) });
    expect(developerCase(probe({ counters: none, ga4: none }), lost)).toBeNull();
  });

  it("не выбран только Вебмастер: просьба о доступе, а не «нет доступа к сайту»", () => {
    expect(developerCase(probe(), me({ site: site({ webmaster_host_id: null }) }))).toBe("analytics");
  });

  it("на адресе платформы про домен и хостинг не спрашиваем", () => {
    const domain = { provider: "unknown", ns: [], zone: null } as unknown as SiteProbe["domain"];
    const url = "https://client.tilda.ws";
    expect(developerCase(probe({ url, domain }), me({ site: site({ url }) }))).toBe("site_access");
  });

  it("платформа, указанная человеком, важнее пробы", () => {
    expect(developerCase(probe({ engine: "unknown" }), me({ site: site({ engine: "wordpress" }) }))).toBe("site_access");
    expect(developerCase(probe({ engine: "unknown" }), me({ site: site({ engine: "other" }) }))).toBe("platform");
    expect(developerCase(probe({ engine: "tilda" }), me({ site: site({ engine: "unknown" }) }))).toBe("site_access");
    expect(developerCase(probe({ domain: { provider: "unknown", ns: [], zone: null } as unknown as SiteProbe["domain"] }), me())).toBe("hosting");
    expect(developerCase(probe({ domain: { provider: "no_data", ns: [], zone: null } as unknown as SiteProbe["domain"] }), me())).toBe("hosting");
  });

  it("просьба о доступе называет недостающее", () => {
    const only = (over: Partial<Site>) => developerMessage("a.ru", "analytics", site(over));
    expect(only({ metrika_counter_id: null })).toContain("к Яндекс Метрике этого сайта");
    expect(only({ metrika_counter_id: null })).not.toContain("Вебмастеру");
    expect(only({ webmaster_host_id: null })).toContain("к Яндекс Вебмастеру этого сайта");
    expect(only({ metrika_counter_id: null, webmaster_host_id: null })).toContain("к Яндекс Метрике и Яндекс Вебмастеру");
    expect(only({ metrika_counter_id: null })).toContain("Search Console");
    expect(only({ metrika_counter_id: null, gsc_site_url: "https://a.ru/" })).not.toContain("Search Console");
  });

  it("кириллический домен в письме читается, рядом латинская запись; лишнее из адреса не попадает", () => {
    expect(domainForMessage("https://www.xn--80atjc.xn--p1ai/x")).toBe("окна.рф (в латинской записи xn--80atjc.xn--p1ai)");
    expect(domainForMessage("https://окна.рф")).toBe("окна.рф (в латинской записи xn--80atjc.xn--p1ai)");
    expect(domainForMessage("https://xn--e1afmkfd.xn--80akhbyknj4f")).toBe("пример.испытание (в латинской записи xn--e1afmkfd.xn--80akhbyknj4f)");
    expect(domainForMessage("https://xn--mnchen-3ya.de")).toBe("münchen.de (в латинской записи xn--mnchen-3ya.de)");
    expect(domainForMessage("https://user:secret@a.ru/x?token=1")).toBe("a.ru");
  });

  it("при сломанном доступе случай выбирает человек", async () => {
    const user = userEvent.setup();
    render(<ConnectAccessHelp probe={probe()} me={me({ connections: [link("yandex", "revoked")] })} />);
    await user.click(screen.getByText("Сообщение разработчику сайта"));
    expect(screen.queryByLabelText("Сообщение разработчику")).toBeNull();
    expect(screen.queryByRole("button", { name: "Скопировать сообщение" })).toBeNull();
    await user.selectOptions(screen.getByLabelText("Ситуация"), "contractor");
    expect((screen.getByLabelText("Сообщение разработчику") as HTMLTextAreaElement).value).toBe(developerMessage("a.ru", "contractor"));
  });

  it("копируется по нажатию, случай можно сменить, при отказе буфера есть подсказка", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    render(<ConnectAccessHelp probe={probe({ url: "https://user:secret@a.ru/x?token=1" })} me={team(empty)} />);
    expect(screen.getByRole("heading", { name: "Следующий шаг" })).toBeTruthy();
    const details = screen.getByText("Сообщение разработчику сайта").closest("details")!;
    expect(details.open).toBe(false);
    await user.click(screen.getByText("Сообщение разработчику сайта"));
    await user.selectOptions(screen.getByLabelText("Ситуация"), "hosting");
    await user.click(screen.getByRole("button", { name: "Скопировать сообщение" }));
    expect(writeText).toHaveBeenCalledWith(developerMessage("a.ru", "hosting"));
    expect(writeText.mock.calls[0][0]).not.toContain("secret");
    expect(screen.getByText("Сообщение скопировано.")).toBeTruthy();
    writeText.mockRejectedValue(new Error("denied"));
    await user.click(screen.getByRole("button", { name: "Скопировать сообщение" }));
    expect(screen.getByText(/Не удалось скопировать/)).toBeTruthy();
  });

  it("все подключено: помощь свернута и говорит, что действий нет; после отзыва шаг виден сразу", () => {
    const { rerender } = render(<ConnectAccessHelp probe={probe()} me={me()} />);
    expect(screen.getByText("Нужна помощь с доступом?").closest("details")!.open).toBe(false);
    expect(screen.getByText("Выбранные ресурсы подключены, действий не требуется.")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Следующий шаг" })).toBeNull();
    rerender(<ConnectAccessHelp probe={probe()} me={me({ connections: [link("yandex", "revoked")] })} />);
    expect(screen.queryByText("Нужна помощь с доступом?")).toBeNull();
    expect(screen.getByRole("heading", { name: "Следующий шаг" })).toBeTruthy();
  });

  it("обязательное выбрано не все, а шагов нет: «действий не требуется» не пишем", () => {
    window.localStorage.clear();
    setSkipped("c", "metrika", true);
    render(<ConnectAccessHelp probe={probe()} me={me({ site: site({ metrika_counter_id: null }) })} />);
    expect(screen.getByText(/Обязательных шагов нет/)).toBeTruthy();
    expect(screen.queryByText(/действий не требуется/)).toBeNull();
    window.localStorage.clear();
  });

  it("без сеанса советов нет, только сообщение", () => {
    render(<ConnectAccessHelp probe={probe()} />);
    expect(screen.queryByRole("heading", { name: "Следующий шаг" })).toBeNull();
    expect(screen.getByText("Сообщение разработчику сайта")).toBeTruthy();
  });
});
