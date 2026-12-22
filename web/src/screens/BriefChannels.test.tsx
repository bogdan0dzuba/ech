import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, BriefPublic } from "../api/types";
import Brief from "./Brief";

const pub: BriefPublic = {
  text: "# Облачный бриф\n", sha: "abc123def456", full_sha: "a".repeat(64), findings: [], missing: [], ready: true, approved: false,
  approved_at: null, exported_sha: null, exported_at: null, deletion_pending: false, schema_version: 2, path: null,
};

function open(saved: string, saveBrief = vi.fn().mockImplementation(async (p) => ({ data: p, updated_at: "2026-12-15T10:00:00Z" }))) {
  const api = {
    getBrief: vi.fn().mockResolvedValue({ data: { channels: saved }, updated_at: "2026-12-15T09:00:00Z" }),
    getBriefPublic: vi.fn().mockResolvedValue(pub),
    saveBrief,
  } as unknown as Api;
  render(
    <ApiProvider api={api}>
      <Brief />
    </ApiProvider>,
  );
  return saveBrief;
}

describe("форма брифа: каналы публикации", () => {
  it("сайт всегда отмечен и недоступен, сохраненные каналы отмечены", async () => {
    open("tg, vk");
    expect(((await screen.findByLabelText(/Сайт \(всегда\)/)) as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByLabelText("Telegram") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("ВКонтакте") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("MAX") as HTMLInputElement).checked).toBe(false);
  });

  it("отметка канала сохраняется канонической строкой", async () => {
    const save = open("vk");
    fireEvent.click(await screen.findByLabelText("Telegram"));
    const section = screen.getByRole("region", { name: "Каналы публикации" });
    fireEvent.click(section.querySelector("button.primary") as HTMLButtonElement);
    await waitFor(() => expect(save).toHaveBeenCalledWith({ channels: "tg, vk" }));
  });

  it("снятие всех отметок очищает поле", async () => {
    const save = open("tg");
    fireEvent.click(await screen.findByLabelText("Telegram"));
    const section = screen.getByRole("region", { name: "Каналы публикации" });
    fireEvent.click(section.querySelector("button.primary") as HTMLButtonElement);
    await waitFor(() => expect(save).toHaveBeenCalledWith({ channels: "" }));
  });
});

describe("форма брифа: пометка раздела (E2E #558)", () => {
  const row = (id: string) => document.querySelector(`details[data-setting="brief-${id}"]`) as HTMLDetailsElement;
  const state = (id: string) => row(id).querySelector("summary .set-value")!.textContent;

  it("ни разу не сохраненный раздел не назван сохраненным, раздел с пустым обязательным раскрыт", async () => {
    open("tg");
    await screen.findByRole("region", { name: "О компании" });
    expect(state("company")).toBe("Нужно заполнить");
    expect(row("company").open).toBe(true);
    expect(state("experience")).toBe("Не заполнено");
    expect(row("experience").open).toBe(false);
    expect(state("channels")).toBe("Сохранено");
  });

  it("пустые каналы это выбор «только сайт», а не пропуск", async () => {
    open("");
    await screen.findByRole("region", { name: "Каналы публикации" });
    expect(state("channels")).toBe("Только сайт");
  });

  it("несохраненная правка видна в свернутой строке", async () => {
    open("");
    fireEvent.click(await screen.findByLabelText("Telegram"));
    expect(state("channels")).toBe("Есть несохраненные правки");
  });
});
