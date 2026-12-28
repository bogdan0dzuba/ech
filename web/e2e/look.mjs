// Единый вид страниц кабинета (docs/DESIGN-SYSTEM.md, «Единый вид страниц»): одно и то же выглядит одинаково везде.
// Проверка идет по страницам сотрудника; карточки статьи и отчета аудита сюда не входят. Новую страницу добавь в список.
const SITE = [
  "/overview", "/analytics", "/analytics?tab=pages", "/analytics?tab=indexing", "/analytics?tab=months", "/analytics/months/2027-01", "/ai",
  "/articles", "/strategy", "/published", "/connect", "/settings", "/brief", "/notifications",
  "/health", "/plan", "/edit", "/audit", "/help", "/guides/wordpress",
];
const ADMIN = [
  "/admin/clients", "/admin/clients?tab=all", "/admin/clients?tab=wait", "/admin/clients/c2", "/sites",
  "/admin/settings", "/admin/site-audit", "/admin/team", "/admin/leads", "/admin/audit",
  "/admin/ai-keys", "/admin/ai-probe", "/admin/telegram-bot", "/admin/security",
];

const FINANCE = [
  "/admin/finance",
  ...["transactions", "profitability", "tariffs", "more", "accounts", "dds", "clients", "business", "reconciliation", "organizations", "import", "settings", "lead-credit"].map((p) => `/admin/finance/${p}`),
];

/** Что на странице выбивается из общего вида. Выполняется в браузере. */
function oddLook() {
  const root = document.querySelector(".content");
  const bad = [];
  const seen = (el) => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const all = (sel) => [...root.querySelectorAll(sel)].filter(seen);
  const name = (el) => (el.querySelector("h2, h3")?.textContent || el.textContent || el.className).trim().slice(0, 40);
  const block = ".card, .sec, .state, .set-group, .table-wrap";

  const titles = all("h1").length;
  if (titles !== 1) bad.push(`заголовков страницы ${titles}, нужен один`);

  // блоки друг под другом: промежуток 16 px
  for (const el of all(block)) {
    const next = el.nextElementSibling;
    if (el.parentElement.closest(block) || !next?.matches(block) || !seen(next)) continue;
    const [a, b] = [el.getBoundingClientRect(), next.getBoundingClientRect()];
    if (b.left >= a.right || b.right <= a.left) continue; // соседи в одном ряду
    const gap = Math.round(b.top - a.bottom);
    if (gap !== 16) bad.push(`между «${name(el)}» и «${name(next)}» ${gap} px, нужно 16`);
  }
  // ничего не вылезает за рамку блока; то, что прокручивается внутри, не считается
  const scrolls = (el, stop) => { for (let e = el; e; e = e === stop ? null : e.parentElement) if (getComputedStyle(e).overflowX !== "visible") return true; return false; };
  for (const el of all(block)) {
    if (el.parentElement.closest(block)) continue;
    const r = el.getBoundingClientRect();
    const out = [...el.querySelectorAll("a, button, input, select, textarea, .badge, p, td, dd")].filter(seen).find((x) => {
      const e = x.getBoundingClientRect();
      return (Math.max(e.right, e.left + x.scrollWidth) > r.right + 1 || e.left < r.left - 1) && !x.closest(".sr-only, .pop, [role='tooltip']") && !scrolls(x, el);
    });
    if (out) bad.push(`«${name(out)}» вылезает за рамку блока «${name(el)}»`);
  }
  // название блока одного размера
  for (const h of all(".card > h2, .card > .panel-title h2, .sec-head h2, .set-title, .state h3")) {
    const size = getComputedStyle(h).fontSize;
    if (size !== "18px" && !h.closest(".hm-need")) bad.push(`название «${h.textContent.trim().slice(0, 40)}» ${size}, нужно 18px`);
  }
  // выбранное значение фильтра одного цвета: светло-синий фон, синий текст
  for (const b of all(".seg button[aria-pressed='true'], .chip[aria-pressed='true'], .btn[aria-pressed='true'], .btn[aria-selected='true']")) {
    const s = getComputedStyle(b);
    const look = `${s.backgroundColor} / ${s.color}`;
    if (look !== "rgb(237, 243, 255) / rgb(36, 81, 220)") bad.push(`выбранный фильтр «${b.textContent.trim()}» другого цвета: ${look}`);
  }
  // соседний блок не сжал текст в столбик по букве в строке
  for (const el of all("span, p, b, h2, h3, td, dd, label")) {
    const r = el.getBoundingClientRect();
    if (r.width < 60 && r.height > 150 && el.textContent.trim().length > 8) { bad.push(`текст «${name(el)}» сжат в столбик`); break; }
  }
  // вступление под названием страницы короткое, служебных имен вроде ECHO_SIGNUP в тексте нет («Финансы» пока длиннее)
  if (!location.pathname.startsWith("/admin/finance/")) for (const p of all(".page-head p")) if (p.textContent.trim().length > 130) bad.push(`вступление страницы длиннее 130 знаков: «${name(p)}»`);
  const code = root.innerText.match(/\b[A-Z]{2,}(?:_[A-Z]+)+\b/);
  if (code) bad.push(`служебное имя в тексте: ${code[0]}`);
  // списки людей и событий на телефоне складываются в карточки; таблицам с числами можно прокручиваться вбок
  if (innerWidth < 600 && ["/admin/leads", "/admin/audit"].includes(location.pathname)) for (const w of all(".table-wrap")) if (w.scrollWidth > w.clientWidth + 1) bad.push(`таблица «${name(w)}» на телефоне прокручивается вбок`);
  return bad;
}

async function walkPages({ page, check, go, start, noOverflow, noYo }, paths) {
  await start("admin", "/admin/clients");
  for (const path of paths) {
    await go(path);
    await page.locator(".content h1").first().waitFor();
    await page.waitForFunction(() => !document.querySelector('.content [aria-busy="true"], .content .skel'));
    await page.evaluate(() => document.fonts.ready);
    for (const text of await page.evaluate(oddLook)) check(false, `${path}: ${text}`);
    await noOverflow(path);
    await noYo(path);
  }
}

/** «План оптимизации» после проверки: замечания строками, срочное раскрыто. Пустую страницу проходит oneLookSite. */
async function planRows({ page, check, go, start, noOverflow, noYo }) {
  await start("admin", "/admin/clients");
  await go("/plan");
  await page.getByRole("button", { name: "Проверить сайт" }).click();
  const items = page.getByRole("list", { name: "Что исправить" }).getByRole("listitem");
  await items.first().waitFor();
  check(await items.first().getByText("Что сделать").isVisible(), "у срочного замечания видно, что сделать");
  check(!(await items.last().getByText("Что сделать").isVisible()), "несрочное свернуто");
  await items.last().locator("summary").click();
  check(await items.last().getByText("Что сделать").isVisible(), "несрочное раскрывается нажатием");
  for (const text of await page.evaluate(oddLook)) check(false, `план с замечаниями: ${text}`);
  await noOverflow("план с замечаниями");
  await noYo("план с замечаниями");
}

/** «Проверить» у сведений о компании: один экран с одним делом, одобрить можно только открытый текст. */
async function briefReview({ page, check, go, start, noOverflow, noYo }) {
  await start("admin", "/admin/clients");
  await go("/admin/clients/c2#brief");
  await page.getByRole("heading", { name: "Сведения о компании" }).waitFor();
  const approve = page.getByRole("button", { name: "Одобрить", exact: true });
  check((await approve.count()) === 0, "пока текст закрыт, одобрить нельзя");
  check((await page.getByRole("button", { name: /^Метка и архив/ }).count()) === 0, "остальной карточки на экране нет");
  await page.getByRole("button", { name: "Прочитать и одобрить" }).click();
  check(await page.getByLabel("Текст о компании").isVisible(), "текст открыт");
  for (const text of await page.evaluate(oddLook)) check(false, `проверка сведений: ${text}`);
  await noOverflow("проверка сведений");
  await noYo("проверка сведений");
  await approve.click();
  await page.getByText(/Уходят автору статей сами/).waitFor();
  check((await approve.count()) === 0, "одобренное второй раз не просим");
  await page.getByRole("button", { name: "Карточка клиента" }).click();
  await page.getByRole("button", { name: /^Метка и архив/ }).waitFor();
}

export const lookScenarios = {
  briefReview,
  oneLookPlan: planRows,
  oneLookSite: (h) => walkPages(h, SITE),
  oneLookAdmin: (h) => walkPages(h, ADMIN),
  oneLookFinance: (h) => walkPages(h, FINANCE),
};
