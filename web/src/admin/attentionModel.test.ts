import { describe, expect, it } from "vitest";
import { publicationStatusView } from "./attentionModel";

describe("метка строки «Ждет решения» (решение 813)", () => {
  it("строка Тильды ждет страницу, а не слияние PR; причина словами", () => {
    const v = publicationStatusView({ status: "awaiting", reason: "tilda_page_not_live_6h" });
    expect(v.label).toBe("Ждет страницы Тильды");
    expect(v.label).not.toMatch(/PR/);
    expect(v.reason).toMatch(/6 часов/);
    expect(v.reason).not.toMatch(/tilda_page/);
  });
  it("failed через 48 часов: причина словами, метка про страницу", () => {
    const v = publicationStatusView({ status: "failed", reason: "tilda_page_not_live_48h" });
    expect(v.tone).toBe("crit");
    expect(v.label).toMatch(/страница Тильды/);
    expect(v.reason).toMatch(/48 часов/);
  });
  it("строка блога на поддомене ждет страницу, а не слияние PR (Issue #620)", () => {
    for (const [reason, text] of [["blog_not_live_48h", /проверьте доставку/], ["blog_mismatch_48h", /не совпали/], ["blog_target_gone", /блог выключен/]] as const) {
      const v = publicationStatusView({ status: "awaiting", reason });
      expect(v.label).toBe("Ждет страницы блога");
      expect(v.reason).toMatch(text);
    }
  });
  it("у репозитория причина названа словами", () => {
    expect(publicationStatusView({ status: "awaiting", reason: "pr_open_7d" })).toMatchObject({ label: "Ждет слияния изменения на сайте", reason: "запрос на изменение сайта клиента ждет слияния 7 дней" });
    // незнакомый код строкой не показываем (он в подсказке), свободный текст ошибки остается (Issue #905)
    expect(publicationStatusView({ status: "awaiting", reason: "pr_open" }).reason).toBe("причина не расшифрована");
    expect(publicationStatusView({ status: "failed", reason: "telegram: пост не принят к отправке" }).reason).toBe("Telegram: пост не принят к отправке");
    expect(publicationStatusView({ status: "failed", reason: "dead_link_stop: https://site.ru/a" }).reason).toMatch(/^страница, на которую ссылается статья.*: https:\/\/site\.ru\/a$/);
    // имя класса ошибки и коды-приставки человеку не показываем (Issue #1778)
    const reason = (r: string) => publicationStatusView({ status: "failed", reason: r }).reason;
    expect(reason("Rejected: telegram: пост не принят к отправке")).toBe("Telegram: пост не принят к отправке");
    expect(reason("follow_failing: Unknown: площадка не ответила")).toBe("проверить запрос на изменение сайта не удается: площадка не ответила");
    expect(reason("restore_window: published_without_awaiting")).toBe("после восстановления из копии: неясно, создан ли запрос на изменение сайта");
    // строки, которые после восстановления базы решает человек (Issue #1328, #426)
    expect(reason("restore_window: no_adapter")).toContain("площадка не подключена: проверьте, вышла ли публикация");
    expect(reason("restore_window: manual")).toContain("проверьте, не выложил ли клиент материал сам");
    expect(reason("TimeoutError")).toBe("причина не расшифрована");
    expect(reason("Unknown")).toBe("причина не расшифрована");
    expect(reason("ReadTimeout")).toBe("причина не расшифрована");
    expect(reason("NotSentFree: площадка занята")).toBe("площадка занята");
    expect(reason("ambiguous: две записи")).toBe("на площадке нашлось несколько похожих записей: две записи");
    expect(reason("target_changed_since_attempt")).toContain("сменилось место публикации");
    expect(reason("human:failed")).toBe("отмечено человеком: не выйдет");
    // чужие файлы publisher.py находит только после слияния: экран не говорит, что изменение еще ждет
    for (const r of ["pr_files_foreign", "merged_held_48h"]) {
      const v = publicationStatusView({ status: "awaiting", reason: r });
      expect(v.label).toBe("Изменение слито, ждет проверки");
      expect(v.reason).toContain("слито");
    }
    expect(reason("pr_files_foreign")).toBe("изменение на сайте слито, и в нем кроме статьи есть другие файлы: проверьте, что слито");
    expect(reason("pr_files_foreign_7d")).toContain("слежение остановлено");
    expect(publicationStatusView({ status: "failed", reason: "x" }).label).toBe("Не вышла");
  });
});
