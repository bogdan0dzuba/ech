// Попытка сломать один экран кабинета на демо-API (навык verify). Сначала: cd web && npm run dev:mock
// node .claude/skills/verify/break.mjs "/brief?mock=fresh&mock_login=1" [подпись кнопки ...]
import { mkdtempSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";

const { chromium, devices } = createRequire(new URL("../../../web/package.json", import.meta.url))("playwright");
const [path, ...buttons] = process.argv.slice(2);
if (!path?.startsWith("/")) {
  console.error('Нужен адрес экрана, например "/brief?mock=fresh&mock_login=1"');
  process.exit(2);
}
const BASE = process.env.BASE ?? "http://127.0.0.1:5174";
const FIELDS = "input:visible:enabled:not([type=checkbox]):not([type=radio]):not([type=file]), textarea:visible:enabled";
const INPUT = {
  "странный ввод": "<img src=x onerror=alert(1)> \u202e\u0000 \"' 🙂",
  "огромный ввод": "ж".repeat(100_000),
  "пустой ввод": "   ",
};
const shots = mkdtempSync(join(tmpdir(), "verify-"));
const browser = await chromium.launch(process.env.E2E_CHANNEL ? { channel: process.env.E2E_CHANNEL } : {});
let broken = 0;

const text = (page) => page.locator("body").innerText();
async function attempt(device, options, name, value) {
  const context = await browser.newContext(options);
  const page = await context.newPage();
  const problems = [];
  page.setDefaultTimeout(5000);
  page.on("pageerror", (e) => problems.push(`ошибка страницы: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error" && !/fonts\.|ERR_(TUNNEL|NAME|CONNECTION|PROXY)/.test(m.text())) problems.push(`консоль: ${m.text()}`);
  });
  const said = [];
  page.on("dialog", (d) => {
    if (d.type() === "beforeunload") said.push("браузер предупредил о несохраненном");
    else problems.push(`окно на странице: ${d.message()}`);
    void d.accept();
  });
  try {
    await page.goto(BASE + path);
    await page.waitForLoadState("networkidle");
    const before = await text(page);
    const fields = page.locator(FIELDS);
    const count = await fields.count();
    for (let i = 0; i < count; i++) {
      await fields.nth(i).fill(["number", "date", "month"].includes(await fields.nth(i).getAttribute("type")) ? "" : value);
    }
    await page.keyboard.press("Escape");
    said.push(`полей ${count}`);
    for (const label of buttons) {
      const button = page.getByRole("button", { name: label }).first();
      if (!(await button.count())) problems.push(`нет кнопки «${label}»`);
      else if (await button.isDisabled()) said.push(`«${label}» закрыта`);
      else await button.dblclick();
    }
    await page.waitForTimeout(800);
    const after = await text(page);
    said.push(...after.split("\n").filter((line) => line.trim() && !before.includes(line)).slice(0, 8).map((line) => line.slice(0, 160)));
    if (after.trim().length < 40) problems.push("экран пуст");
    const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (wide > 1) problems.push(`прокрутка вбок ${wide} px`);
    await page.screenshot({ path: join(shots, `${device}-${name}.png`) });
    await page.reload();
    await page.waitForLoadState("networkidle");
    if ((await text(page)).trim().length < 40) problems.push("после перезагрузки экран пуст");
  } catch (e) {
    problems.push(`проба не дошла до конца: ${String(e.message).split("\n")[0]}`);
  }
  await context.close();
  broken += problems.length;
  console.log(`${problems.length ? "СЛОМАНО" : "держится"}  ${device}, ${name}\n  экран: ${said.join(" | ")}${problems.map((p) => `\n  ! ${p.slice(0, 300)}`).join("")}`);
}

await Promise.all([["компьютер", { viewport: { width: 1280, height: 900 } }], ["телефон", devices["iPhone 13"]]].map(async ([device, options]) => {
  for (const [name, value] of Object.entries(INPUT)) await attempt(device, options, name, value);
}));
await browser.close();
console.log(`Снимки: ${shots}. Верен ли ответ по смыслу, смотри сам.`);
process.exit(broken ? 1 : 0);
