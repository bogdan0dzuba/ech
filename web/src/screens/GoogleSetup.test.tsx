import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import type { Ga4Property, GoogleDiscoverResponse, GscSite } from "../api/types";
import { GoogleSetup, googleNeeds } from "./GoogleSetup";

const TOKEN = "google-site-verification=AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcde";
const sc = (items: GscSite[]): GoogleDiscoverResponse["search_console"] => (items.length ? { status: "ok", items } : { status: "none", items: [] });
const ga = (items: Ga4Property[]): GoogleDiscoverResponse["analytics"] => (items.length ? { status: "ok", items } : { status: "none", items: [] });
const unverified: GscSite = { site_url: "sc-domain:lida-ai.ru", permission: "siteUnverifiedUser", verified: false, fits: true };
const verified: GscSite = { ...unverified, permission: "siteOwner", verified: true };
const foreign: GscSite = { site_url: "https://other.ru/", permission: "siteOwner", verified: true, fits: false };
const gaFit: Ga4Property = { property_id: "1", name: "Лида", account: "А", streams: [{ measurement_id: "G-1", uri: "https://lida-ai.ru" }], fits: true, in_other_project: null };
const gaUnchecked: Ga4Property = { ...gaFit, streams: null, fits: null };
const gaForeign: Ga4Property = { ...gaFit, property_id: "2", streams: [{ measurement_id: "G-2", uri: "https://other.ru" }], fits: false };

function show(data: GoogleDiscoverResponse, onCheck = vi.fn(), checkAccount = false, ga4 = false) {
  render(
    <MemoryRouter>
      <GoogleSetup data={data} siteUrl="https://lida-ai.ru" onCheck={onCheck} checkAccount={checkAccount} ga4={ga4} />
    </MemoryRouter>,
  );
  return onCheck;
}
const steps = () => [...document.querySelectorAll("[data-step]")].map((e) => e.getAttribute("data-step"));
const stepText = (id: string) => document.querySelector(`[data-step="${id}"]`)!.textContent ?? "";

/** Видимый человеку текст: без раскрытого задания для ИИ и без карточки записи (там поля как в панели, исключение словаря guides/README). */
function plainText() {
  const root = document.querySelector("[data-google-setup]")!.cloneNode(true) as HTMLElement;
  root.querySelectorAll("details").forEach((d) => [...d.children].forEach((c) => c.tagName !== "SUMMARY" && c.remove()));
  root.querySelectorAll("[data-record]").forEach((e) => e.remove());
  return root.textContent ?? "";
}

describe("что нужно сделать в Google", () => {
  it("по ответу поиска: подтвержденный подходящий сайт и подходящий ресурс закрывают шаги, чужие и непроверенные нет", () => {
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga([gaFit]) })).toEqual({ gsc: false, gscAdded: "sc-domain:lida-ai.ru", ga4: null });
    expect(googleNeeds({ search_console: sc([unverified, foreign]), analytics: ga([gaForeign]) })).toEqual({ gsc: true, gscAdded: "sc-domain:lida-ai.ru", ga4: "missing" });
    expect(googleNeeds({ search_console: sc([]), analytics: ga([]) })).toEqual({ gsc: true, gscAdded: null, ga4: "missing" });
    expect(googleNeeds({ search_console: { status: "error", error: "x", items: [] }, analytics: { status: "not_granted", items: [] } })).toEqual({ gsc: false, gscAdded: null, ga4: null });
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga([{ ...gaFit, in_other_project: { name: "Echo AI" } }]) }).ga4).toBeNull();
  });

  it("непроверенный ресурс GA4 (приемка PR 687, О1): выбранный раньше закрывает шаг, скрытый дает «не удалось проверить», а не «нет»", () => {
    // флаг selected из ответа поиска может устареть: закрывает шаг только выбор, сохраненный в проекте (вторая дельта-приемка PR 732, Д2)
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga([{ ...gaUnchecked, selected: true }]) }).ga4).toBe("unchecked");
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga([gaUnchecked]) }, { gsc: null, ga4: "1" }).ga4).toBeNull();
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga([gaUnchecked, gaForeign]) }).ga4).toBe("unchecked");
    // список обрезан (100), выбранный номер вне списка: ресурс выбран, шага «не удалось проверить» нет (приемка PR 732 на 170ef12, О1)
    const cut = Array.from({ length: 100 }, (_, i) => ({ ...gaForeign, property_id: String(900 + i) }));
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga(cut) }, { gsc: null, ga4: "424242" }).ga4).toBeNull();
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga(cut) }).ga4).toBe("missing");
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga(cut.slice(0, 99)) }, { gsc: null, ga4: "424242" }).ga4).toBe("missing");
  });
});

describe("шаги Google «как в панели»", () => {
  it("все есть: блока нет", () => {
    show({ search_console: sc([verified]), analytics: ga([gaFit]) });
    expect(document.querySelector("[data-google-setup]")).toBeNull();
  });

  it("сайт добавлен, но не подтвержден: состояние у шагов, только Search Console, простые слова", () => {
    show({ search_console: sc([unverified]), analytics: ga([gaFit]) });
    expect(steps()).toEqual(["gsc-add", "gsc-verify", "check"]);
    expect(stepText("gsc-add")).toContain("есть");
    expect(stepText("gsc-add")).toContain("Уже добавлен: lida-ai.ru");
    expect(screen.queryByRole("button", { name: /Копировать домен/ })).toBeNull(); // доменный ресурс заново не предлагаем
    expect(stepText("gsc-verify")).toContain("не подтвержден");
    expect(plainText()).not.toMatch(/\bDNS\b|\bTXT\b|CNAME|AAAA|TTL|регистратор/);
  });

  it("сайта нет: «не найден», ссылки на Search Console в новой вкладке", () => {
    show({ search_console: sc([foreign]), analytics: ga([gaFit]) });
    expect(stepText("gsc-add")).toContain("не найден");
    const link = screen.getByRole("link", { name: "Откройте Search Console" });
    expect(link.getAttribute("href")).toBe("https://search.google.com/search-console");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
  });

  it("строка подтверждения: неверная дает подсказку, верная показывает запись и попадает в задание", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    show({ search_console: sc([unverified]), analytics: ga([gaFit]) });
    const input = screen.getByLabelText(/Строка из Search Console/) as HTMLInputElement;
    expect(document.querySelector("[data-record]")).toBeNull();
    fireEvent.change(input, { target: { value: "AbCd" } });
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText("Вставьте строку целиком, вместе с google-site-verification=.")).toBeTruthy();
    fireEvent.change(input, { target: { value: ` "${TOKEN}" ` } });
    const rec = document.querySelector('[data-record="txt"]')!;
    expect(rec.textContent).toContain("TXT");
    expect(rec.textContent).toContain(TOKEN);
    expect(rec.textContent).toContain("@");
    fireEvent.click(screen.getByRole("button", { name: "Скопировать для ИИ" }));
    await vi.waitFor(() => expect(writeText).toHaveBeenCalled());
    const task = writeText.mock.calls[0][0] as string;
    expect(task).toContain(`- Значение: ${TOKEN}`);
    expect(task).not.toContain("Google Analytics 4");
  });

  it("ресурса GA4 нет: шагов «создайте ресурс» и «поставьте тег» нет никогда, даже после согласия на GA4 (решение GA4_DECISION)", () => {
    for (const ga4 of [false, true]) {
      show({ search_console: sc([verified]), analytics: ga([gaForeign]) }, vi.fn(), false, ga4);
      expect(document.querySelector("[data-google-setup]")).toBeNull();
      expect(screen.queryByLabelText(/Идентификатор потока/)).toBeNull();
      cleanup();
    }
    // Search Console не подтвержден, GA4 нет: только шаги Search Console, задание без тега GA4
    show({ search_console: sc([unverified]), analytics: ga([gaForeign]) }, vi.fn(), false, true);
    expect(steps()).toEqual(["gsc-add", "gsc-verify", "check"]);
    expect(document.querySelector("[data-ai-task]")!.textContent).not.toContain("Google Analytics 4");
  });

  it("ресурс GA4 не проверен: шаг «не удалось проверить», без «создайте» и без тега в задании; без согласия на GA4 шага нет", () => {
    show({ search_console: sc([unverified]), analytics: ga([gaUnchecked]) });
    expect(steps()).toEqual(["gsc-add", "gsc-verify", "check"]);
    cleanup();
    show({ search_console: sc([unverified]), analytics: ga([gaUnchecked]) }, vi.fn(), false, true);
    expect(steps()).toEqual(["gsc-add", "gsc-verify", "ga4-unchecked", "check"]);
    expect(stepText("ga4-unchecked")).toContain("не удалось проверить");
    expect(stepText("ga4-unchecked")).toContain("Новый ресурс не создавайте");
    expect(document.querySelector("[data-ai-task]")!.textContent).not.toContain("Google Analytics 4");
  });

  it("подходящего нет нигде: сначала проверить аккаунт Google", () => {
    show({ search_console: sc([foreign]), analytics: ga([gaForeign]) }, vi.fn(), true);
    expect(document.querySelector("[data-check-account]")!.textContent).toContain("нужный аккаунт Google");
  });
});
