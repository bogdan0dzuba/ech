import { beforeEach, describe, expect, it } from "vitest";
import type { Connection, Me } from "./api/types";
import { GA4_SCOPE, GSC_SCOPE } from "./google";
import { googleReturnText, pathWithReturn, rememberReturn, returnProvider, takeReturn, wizardPath, yandexReturnNotice } from "./connectReturn";

const me = (site: Partial<NonNullable<Me["site"]>> = {}, connections: Connection[] = []): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections,
  google_available: true,
  site: { url: "https://a.example", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null, ga4_property_id: null, ...site },
});
const g: Connection = { provider: "google", status: "connected", scopes: [GSC_SCOPE, GA4_SCOPE], updated_at: null };

beforeEach(() => window.sessionStorage.clear());

describe("шаг, на который возвращаемся (Issue #577)", () => {
  it("запоминается и отдается один раз", () => {
    rememberReturn("yandex", "/connect?step=metrika&guided=1");
    expect(takeReturn("yandex")).toBe("/connect?step=metrika&guided=1");
    expect(takeReturn("yandex")).toBeNull();
  });

  it("чужой поставщик: не отдается и запись снимается", () => {
    rememberReturn("yandex", "/connect?step=metrika");
    expect(takeReturn("google")).toBeNull();
    expect(takeReturn("yandex")).toBeNull();
  });

  it("запись старше 15 минут и запись из будущего не годятся", () => {
    rememberReturn("google", "/connect?step=google&guided=1");
    expect(takeReturn("google", Date.now() + 16 * 60 * 1000)).toBeNull();
    rememberReturn("google", "/connect?step=google&guided=1");
    expect(takeReturn("google", Date.now() - 60 * 1000)).toBeNull();
  });

  it("только путь мастера: чужой адрес, внешний адрес и лишние параметры не запоминаются", () => {
    for (const bad of ["https://x.example/connect?step=site", "x/connect?step=site", " /connect?step=site", "https://evil.example/", "//evil.example", "/connect?step=metrika&next=https://evil.example", "/settings", "/connect?step=unknown", "/connect?step=metrika&guided=1&x=1", "/connect?x=1", "/connect/", "/connectx", "/connect?", "/connect&step=site", "javascript:alert(1)", "", null, undefined]) {
      rememberReturn("yandex", bad as string);
      expect(takeReturn("yandex")).toBeNull();
    }
  });

  it("подделанная запись с чужим началом пути не проходит и при чтении", () => {
    window.sessionStorage.setItem("echo.connect.return.v1", JSON.stringify({ provider: "yandex", path: "https://x.example/connect?step=site", at: Date.now() }));
    expect(takeReturn("yandex")).toBeNull();
  });

  it("подделанная запись в хранилище тоже не проходит", () => {
    window.sessionStorage.setItem("echo.connect.return.v1", JSON.stringify({ provider: "yandex", path: "https://evil.example", at: Date.now() }));
    expect(takeReturn("yandex")).toBeNull();
    window.sessionStorage.setItem("echo.connect.return.v1", "не json");
    expect(takeReturn("yandex")).toBeNull();
  });

  it("wizardPath: известный шаг и guided, неизвестный шаг даст null", () => {
    expect(wizardPath("metrika", true)).toBe("/connect?step=metrika&guided=1");
    expect(wizardPath("google", false)).toBe("/connect?step=google");
    expect(wizardPath("evil", true)).toBeNull();
  });

  it("returnProvider и pathWithReturn различают Яндекс и Google и переносят только параметры возврата", () => {
    expect(returnProvider(new URLSearchParams("connected=1"))).toBe("yandex");
    expect(returnProvider(new URLSearchParams("connected=google"))).toBe("google");
    expect(returnProvider(new URLSearchParams("connect_error=denied&provider=google"))).toBe("google");
    expect(returnProvider(new URLSearchParams("connect_error=denied"))).toBe("yandex");
    expect(returnProvider(new URLSearchParams("x=1"))).toBeNull();
    expect(pathWithReturn("/connect?step=google&guided=1", new URLSearchParams("connect_error=denied&provider=google&junk=1"))).toBe("/connect?step=google&guided=1&connect_error=denied&provider=google");
  });
});

describe("плашка после подключения: выбор просим, только если его нет", () => {
  it("Яндекс на «Обзоре»: ничего не выбрано, выбрано одно, выбрано все", () => {
    expect(yandexReturnNotice(me(), "home").text).toBe("Яндекс подключен. Теперь выберите счетчик и сайт на экране «Подключения».");
    expect(yandexReturnNotice(me({ metrika_counter_id: "1" }), "home").text).toContain("Осталось выбрать сайт в Вебмастере");
    expect(yandexReturnNotice(me({ webmaster_host_id: "h" }), "home").text).toContain("Осталось выбрать счетчик Метрики");
    const all = yandexReturnNotice(me({ metrika_counter_id: "1", webmaster_host_id: "h" }), "home").text;
    expect(all).toContain("выбирать их заново не нужно");
    expect(all).not.toContain("Теперь выберите");
  });

  it("Яндекс в мастере: короткая строка, мастер сам показывает выбор", () => {
    expect(yandexReturnNotice(me(), "wizard").text).toBe("Яндекс подключен.");
  });

  it("Google на «Обзоре»: просим только невыбранное", () => {
    expect(googleReturnText(me({}, [g]), "home").text).toBe("Google подключен. Теперь выберите сайт Search Console и ресурс GA4 в мастере подключения.");
    expect(googleReturnText(me({ gsc_site_url: "sc-domain:a.example" }, [g]), "home").text).toBe("Google подключен. Теперь выберите ресурс GA4 в мастере подключения.");
    expect(googleReturnText(me({ gsc_site_url: "sc-domain:a.example", ga4_property_id: "5" }, [g]), "home").text).toContain("выбирать их заново не нужно");
  });

  it("Google в мастере: короткая строка; отказ остается отказом", () => {
    expect(googleReturnText(me({}, [g]), "wizard")).toEqual({ ok: true, text: "Google подключен." });
    const bad = googleReturnText(me({}, [{ ...g, status: "revoked" }]), "wizard");
    expect(bad.ok).toBe(false);
  });
});

describe("экран «Подключения» как место возврата (Issue #695)", () => {
  it("/connect запоминается, адрес возврата получает параметры через «?»", () => {
    rememberReturn("google", "/connect");
    expect(takeReturn("google")).toBe("/connect");
    expect(pathWithReturn("/connect", new URLSearchParams("connected=google&x=1"))).toBe("/connect?connected=google");
    expect(pathWithReturn("/connect?step=site", new URLSearchParams("connected=1"))).toBe("/connect?step=site&connected=1");
  });

  it("на самом экране «Подключения» плашка говорит «ниже», а не «на экране «Подключения»»", () => {
    expect(yandexReturnNotice(me(), "list").text).toBe("Яндекс подключен. Теперь выберите счетчик и сайт ниже.");
    expect(yandexReturnNotice(me({ metrika_counter_id: "1" }), "list").text).toBe("Яндекс подключен. Осталось выбрать сайт в Вебмастере ниже.");
    expect(googleReturnText(me({}, [g]), "list").text).toBe("Google подключен. Теперь выберите сайт Search Console и ресурс GA4 ниже.");
  });
});
