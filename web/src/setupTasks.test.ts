// @vitest-environment node
import { describe, expect, it } from "vitest";
import { googleAiTask, gscRecordName, parseGaId, parseGscToken, repoAiTask, wordpressAiTask } from "./setupTasks";

const TOKEN = "google-site-verification=AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcde";

describe("разбор значений из Google", () => {
  it("строка подтверждения: целиком, кавычки и пробелы по краям убираются, обрывки и чужое не принимаются", () => {
    expect(parseGscToken(TOKEN)).toBe(TOKEN);
    expect(parseGscToken(`  "${TOKEN}"  `)).toBe(TOKEN);
    expect(parseGscToken("AbCdEfGhIjKlMnOpQrStUvWxYz0123456789")).toBeNull();
    expect(parseGscToken("google-site-verification=")).toBeNull();
    expect(parseGscToken("yandex-verification: 12345678901234567890")).toBeNull();
    expect(parseGscToken(`${TOKEN} rm -rf`)).toBeNull();
  });

  it("идентификатор потока: G- и буквы-цифры, регистр не важен", () => {
    expect(parseGaId(" g-ab12cd34ef ")).toBe("G-AB12CD34EF");
    expect(parseGaId("UA-1234-1")).toBeNull();
    expect(parseGaId("G-")).toBeNull();
    expect(parseGaId("123456789")).toBeNull();
  });

  it("имя записи доменного ресурса: @ у домена из двух частей, полное у поддомена", () => {
    expect(gscRecordName("lida-ai.ru", "https://lida-ai.ru")).toEqual({ full: "lida-ai.ru", short: "@", zone: "lida-ai.ru" });
    expect(gscRecordName("shop.example.ru", "https://shop.example.ru")).toEqual({ full: "shop.example.ru", short: null, zone: null });
  });
});

describe("задание по Google", () => {
  it("делать нечего: заданий нет", () => {
    expect(googleAiTask({ siteUrl: "https://lida-ai.ru", gsc: false, gscToken: null, ga4: false, gaId: null })).toBeNull();
  });

  it("обе части с вставленными значениями: точная запись, проверка, без доступа к аккаунту Google", () => {
    const t = googleAiTask({ siteUrl: "https://www.lida-ai.ru/", gsc: true, gscToken: TOKEN, ga4: true, gaId: "G-AB12CD34EF" })!;
    expect(t).toContain("Часть 1. Подтвердить домен lida-ai.ru в Google Search Console");
    expect(t).toContain("- Тип: TXT");
    expect(t).toContain("- Имя: @ (это сам домен lida-ai.ru");
    expect(t).toContain(`- Значение: ${TOKEN}`);
    expect(t).toContain(`dig +short TXT lida-ai.ru @1.1.1.1    ожидается: среди ответов "${TOKEN}"`);
    expect(t).toContain("Часть 2. Поставить тег Google Analytics 4 на сайт https://www.lida-ai.ru");
    expect(t).toContain('grep -c "G-AB12CD34EF"');
    expect(t).toContain("Доступ к аккаунту Google, пароли и ключи для этого не нужны: не запрашивай и не принимай их.");
    expect(t).toContain("запись не удаляй");
    // задание не просит ни входа, ни доступа, ни пароля
    expect(t).not.toMatch(/войди в аккаунт|дай доступ|пришли пароль|логин и пароль/i);
  });

  it("без вставленных значений: ИИ просит у владельца только несекретное", () => {
    const t = googleAiTask({ siteUrl: "https://lida-ai.ru", gsc: true, gscToken: null, ga4: false, gaId: null })!;
    expect(t).toContain("строку пришлет владелец: она начинается с google-site-verification= и не секретная");
    expect(t).not.toContain("Часть 2");
    expect(t).not.toContain("Google Analytics 4 на сайт");
    const g = googleAiTask({ siteUrl: "https://lida-ai.ru", gsc: false, gscToken: null, ga4: true, gaId: null })!;
    expect(g).toContain("Часть 1. Поставить тег Google Analytics 4");
    expect(g).toContain("идентификатор пришлет владелец: он начинается с G- и не секретный");
    expect(g).not.toContain("TXT");
  });
});

describe("задание по WordPress", () => {
  const t = wordpressAiTask("https://a.ru/");
  it("готовит сайт и заводит «Автора», пароль приложения не создает и паролей не принимает", () => {
    expect(t).toContain("https://a.ru/wp-json/");
    expect(t).toContain("роль «Автор»");
    expect(t).toContain("- создавать пароль приложения (Application Passwords): его создает сам владелец кнопкой «Разрешить доступ на сайте»");
    expect(t).toContain("не запрашивай и не принимай пароль администратора, пароли пользователей, пароли приложений");
    expect(t).toContain("Пароль этому пользователю не задавай и никому не пересылай");
    expect(t).toContain("«Редактор» или «Администратор»");
    expect(t).toContain("Отчет: версия WordPress, логин созданного пользователя (без пароля)");
    expect(t).toContain("Если тебе прислали любой пароль, не используй его и попроси владельца сменить его.");
    expect(t).toContain("Если своего входа в админку WordPress у тебя нет, пароль не проси");
    expect(t).toContain("Пароль, который форма WordPress предлагает сама, не открывай и не копируй.");
  });
});

describe("задание по репозиторию сайта", () => {
  it("минимальные права на один репозиторий, токен не принимает", () => {
    const t = repoAiTask({ repo: "owner/site", siteUrl: "https://lida-ai.ru" });
    expect(t).toContain("Only select repositories, один репозиторий: owner/site");
    expect(t).toContain("Contents: Read and write; Pull requests: Read and write; Metadata: Read-only");
    expect(t).toContain("без Workflows, Administration, Secrets, Actions, Environments");
    expect(t).toContain("Ты его не создаешь, не просишь и не принимаешь");
    expect(t).toContain("Сам токен в отчет не включай");
    expect(t).toContain("classic token (кабинет его не примет)");
    expect(repoAiTask({ repo: null, siteUrl: null })).toContain("репозиторий, из которого собирается сайт");
  });
});
