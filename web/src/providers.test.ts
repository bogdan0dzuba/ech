import { describe, expect, it } from "vitest";
import { CHECKED_ON, isProviderId, PROVIDER_IDS, PROVIDERS, providerHasSteps, resolveStep, SELECTEL_LEGACY_HELP, SELECTEL_LEGACY_WARNING } from "./providers";

/** Ссылки справок только из исследования #498 от 15.12.2026 (клиентские страницы справки, не API и не сторонние источники). */
const ALLOWED = new Set([
  "https://beget.com/ru/kb/manual/dns",
  "https://timeweb.com/ru/docs/domeny/resursnye-zapisi-domena-dns-zapisi/nastrojka-dns-zapisej/cname/",
  "https://timeweb.com/ru/docs/domeny/resursnye-zapisi-domena-dns-zapisi/nastrojka-dns-zapisej/txt/",
  "https://timeweb.cloud/docs/domains/dns-records-management",
  "https://help.reg.ru/support/dns-servery-i-nastroyka-zony/nastroyka-resursnykh-zapisey-dns/nastroyka-resursnykh-zapisey-v-lichnom-kabinete",
  "https://help.reg.ru/support/dns-servery-i-nastroyka-zony/nastroyka-resursnykh-zapisey-dns/nastroyka-resursnykh-zapisey-na-hostinge",
  "https://docs.selectel.ru/dns-hosting/about-dns/",
  "https://docs.selectel.ru/dns-hosting/records/add-record/",
  "https://www.nic.ru/help/nastrojka-resursnyh-zapisej-na-vds-hostinge_11468.html",
  "https://www.yandex.ru/support/yandex-360/business/admin/ru/domains/dns/",
  "https://developers.cloudflare.com/dns/manage-dns-records/how-to/create-dns-records/",
]);

const everyText = () =>
  PROVIDER_IDS.flatMap((id) => {
    const p = PROVIDERS[id];
    return [p.name, p.choice ?? "", p.unconfirmed ?? "", ...p.cautions, ...p.variants.flatMap((v) => [v.label, ...v.steps, ...v.help.map((h) => h.title)])];
  });

describe("Таблица провайдеров домена (#498)", () => {
  it("есть все ключи ProbeDomain.provider, кроме unknown и no_data", () => {
    expect([...PROVIDER_IDS].sort()).toEqual(["beget", "cloudflare", "nic_ru", "regru", "regru_hosting", "selectel", "timeweb", "yandex360"]);
    expect(Object.keys(PROVIDERS).sort()).toEqual([...PROVIDER_IDS].sort());
    expect(isProviderId("beget")).toBe(true);
    expect(isProviderId("unknown")).toBe(false);
    expect(isProviderId("no_data")).toBe(false);
  });

  it("дата сверки 15.12.2026", () => {
    expect(CHECKED_ON).toBe("15.12.2026");
  });

  it.each(["beget", "timeweb", "regru", "selectel", "yandex360", "cloudflare"] as const)("%s: от 3 до 5 коротких шагов в каждом варианте", (id) => {
    for (const v of PROVIDERS[id].variants) {
      expect(v.steps.length).toBeGreaterThanOrEqual(3);
      expect(v.steps.length).toBeLessThanOrEqual(5);
      for (const s of v.steps) expect(s.length).toBeLessThan(220);
    }
  });

  it("Beget: DNS, поддомен, запись; не восстанавливать записи по умолчанию", () => {
    const t = PROVIDERS.beget.variants[0].steps.join(" ");
    expect(t).toContain("«DNS»");
    expect(t).toContain("поддомен");
    expect(PROVIDERS.beget.cautions.join(" ")).toContain("восстановление записей по умолчанию");
  });

  it("Timeweb: два варианта, выбор за клиентом; хостинг через «Редактор DNS»", () => {
    const p = PROVIDERS.timeweb;
    expect(p.choice).toBeTruthy();
    expect(p.variants.map((v) => v.id)).toEqual(["hosting", "cloud"]);
    expect(p.variants[0].steps.join(" ")).toContain("«Редактор DNS»");
  });

  it("REG.RU: управление зоной; хостинг отдельно и без выдуманного пути", () => {
    expect(PROVIDERS.regru.variants[0].steps.join(" ")).toContain("«Управление зоной»");
    const h = PROVIDERS.regru_hosting;
    expect(h.variants[0].steps).toEqual([]);
    expect(h.unconfirmed).toBeTruthy();
    expect(h.cautions.join(" ")).toContain("Не смешивайте");
  });

  it("Selectel: DNS-хостинг, доменные зоны, не заменять значения", () => {
    expect(PROVIDERS.selectel.variants[0].steps.join(" ")).toContain("«Доменные зоны»");
    expect(PROVIDERS.selectel.cautions.join(" ")).toContain("не заменяйте");
    expect(SELECTEL_LEGACY_WARNING).toBe("Старые серверы Selectel отключены с 01.12.2026, проверьте, у кого сейчас домен.");
    expect(ALLOWED.has(SELECTEL_LEGACY_HELP.url)).toBe(true);
  });

  it("RU-CENTER и Яндекс 360: непроверенное помечено", () => {
    expect(PROVIDERS.nic_ru.unconfirmed).toContain("Путь не подтвержден");
    expect(PROVIDERS.nic_ru.variants[0].steps).toEqual([]);
    expect(PROVIDERS.yandex360.unconfirmed).toBeTruthy();
    expect(PROVIDERS.yandex360.variants[0].steps.join(" ")).toContain("«Домены»");
  });

  it("Cloudflare: DNS, Records, режим «только DNS»", () => {
    const t = PROVIDERS.cloudflare.variants[0].steps.join(" ");
    expect(t).toContain("Records");
    expect(t).toContain("только DNS");
  });

  it("шаги не содержат слов про таблицу и возврат в кабинет: их добавляет экран", () => {
    for (const id of PROVIDER_IDS) for (const v of PROVIDERS[id].variants) for (const s of v.steps) expect(s).not.toMatch(/таблиц|вернитесь|в кабинет Echo/i);
  });

  it("режимы шагов: полный отсылает к таблице, обзорный нет", () => {
    for (const id of PROVIDER_IDS) {
      for (const v of PROVIDERS[id].variants) {
        for (const s of v.steps) {
          expect(resolveStep(s, "preview")).not.toMatch(/таблиц|вернитесь|\{v\}/i);
          expect(resolveStep(s, "full")).not.toContain("{v}");
        }
      }
    }
    expect(resolveStep("Значения {v}.", "full")).toContain("таблицы с записями для блога");
    expect(resolveStep("Значения {v}.", "preview")).toContain("покажет кабинет Echo AI на шаге блога");
  });

  it("шаги есть у шести провайдеров; у REG.RU хостинга и RU-CENTER нет", () => {
    expect(PROVIDER_IDS.filter(providerHasSteps).sort()).toEqual(["beget", "cloudflare", "regru", "selectel", "timeweb", "yandex360"]);
  });

  it("ссылки справок только из исследования, https", () => {
    const links = PROVIDER_IDS.flatMap((id) => PROVIDERS[id].variants.flatMap((v) => v.help));
    expect(links.length).toBeGreaterThanOrEqual(8);
    for (const l of links) {
      expect(l.url.startsWith("https://")).toBe(true);
      expect(ALLOWED.has(l.url)).toBe(true);
    }
  });

  it("тексты: без буквы е с двумя точками, без просьб о паролях и ключах, без слов CMS, CNAME, TXT", () => {
    for (const t of everyText()) {
      expect(t).not.toMatch(/\u0451|\u0401/);
      expect(t).not.toMatch(/CNAME|TXT|CMS/);
      expect(t).not.toMatch(/(введите|сообщите|пришлите|передайте|отправьте)[^.]*(парол|ключ|токен)/i);
    }
  });
});
