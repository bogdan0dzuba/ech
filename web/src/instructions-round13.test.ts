// Раунд 13 замечаний Codex по подключению клиента (Issue 1206), пункты 23-27: тексты инструкций для клиента.
import { describe, expect, it } from "vitest";
import { agentConnectPrompt, developerSpec, selfSteps, type ConnectContext } from "./connectPrompts";

const guides = import.meta.glob("./guides/*.md", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const guide = (id: string) => guides[`./guides/${id}.md`];

const ctx: ConnectContext = {
  siteUrl: "https://site.example", blogUrl: null, engine: "other", generator: null, method: "subdomain",
  cabinetUrl: "https://app.example/connect",
};

describe("инструкции подключения, раунд 13", () => {
  it("23: тип и число записей домена берутся из кабинета, CNAME не предполагается", () => {
    for (const text of [agentConnectPrompt(ctx), developerSpec(ctx), selfSteps(ctx).join("\n")]) {
      expect(text).not.toContain("CNAME");
      expect(text).toContain("одну или две");
    }
    expect(developerSpec({ ...ctx, method: null, engine: null })).not.toContain("CNAME");
  });

  it("24: ссылку «Блог» советуют ставить только после открытия страницы", () => {
    for (const id of ["blog-subdomain", "tilda", "bitrix"]) expect(guide(id)).toMatch(/после выхода первой статьи[^\n]*[Сс]сылку «Блог»|[Сс]сылку «Блог»[^\n]*после выхода первой статьи/);
  });

  it("25: в ручное поле ведут за номером ресурса из цифр, а не за G-", () => {
    expect(guide("google-ga4-find")).toContain("идентификатор ресурса. Он состоит только из цифр");
    expect(guide("google-ga4-find")).toContain("Идентификатор `G-` туда не подходит");
    expect(guide("google-ga4-find")).not.toContain("указать поток вручную");
  });

  it("26: аккаунт подключенного Яндекса не путают со входом в кабинет", () => {
    for (const id of ["metrika-find-counter", "metrika-create-counter", "metrika-install-code", "foreign-account", "webmaster-verify"]) {
      expect(guide(id)).not.toMatch(/тем же, что и в кабинете|каким входили в кабинет|войти в кабинет тем/);
      expect(guide(id)).toContain("подключен");
    }
    expect(guide("foreign-account")).toContain("Запросить доступы у клиента");
  });

  it("27: отсутствие панели отладки не ведет к созданию второго счетчика", () => {
    expect(guide("metrika-find-counter")).toContain("это еще не значит, что счетчика нет");
    expect(guide("metrika-find-counter")).not.toContain("значит счетчик на сайте не стоит");
    expect(guide("metrika-create-counter")).toContain("Сначала убедитесь, что счетчика у сайта еще нет");
    expect(guide("foreign-account")).toContain("Новый счетчик заводите, только если прежний получить не удается");
  });
});
