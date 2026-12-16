import { fireEvent, render, screen } from "@testing-library/react";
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

function show(data: GoogleDiscoverResponse, onCheck = vi.fn()) {
  render(
    <MemoryRouter>
      <GoogleSetup data={data} siteUrl="https://lida-ai.ru" onCheck={onCheck} />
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
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga([gaFit]) })).toEqual({ gsc: false, gscAdded: true, ga4: false });
    expect(googleNeeds({ search_console: sc([unverified, foreign]), analytics: ga([gaUnchecked]) })).toEqual({ gsc: true, gscAdded: true, ga4: true });
    expect(googleNeeds({ search_console: sc([]), analytics: ga([]) })).toEqual({ gsc: true, gscAdded: false, ga4: true });
    expect(googleNeeds({ search_console: { status: "error", error: "x", items: [] }, analytics: { status: "not_granted", items: [] } })).toEqual({ gsc: false, gscAdded: false, ga4: false });
    expect(googleNeeds({ search_console: sc([verified]), analytics: ga([{ ...gaFit, in_other_project: { name: "Echo AI" } }]) }).ga4).toBe(false);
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
    expect(stepText("gsc-add")).toContain("lida-ai.ru");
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

  it("ресурса GA4 нет: два шага, идентификатор потока в задании, «Проверить снова» повторяет поиск", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const onCheck = show({ search_console: sc([verified]), analytics: ga([gaUnchecked]) });
    expect(steps()).toEqual(["ga4-create", "ga4-tag", "check"]);
    expect(stepText("ga4-create")).toContain("https://lida-ai.ru");
    fireEvent.change(screen.getByLabelText(/Идентификатор потока/), { target: { value: "g-ab12cd34ef" } });
    fireEvent.click(screen.getByRole("button", { name: "Скопировать для ИИ" }));
    await vi.waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(writeText.mock.calls[0][0]).toContain("Идентификатор потока: G-AB12CD34EF.");
    expect(writeText.mock.calls[0][0]).not.toContain("Search Console");
    fireEvent.click(screen.getByRole("button", { name: "Проверить снова" }));
    expect(onCheck).toHaveBeenCalledTimes(1);
  });
});
