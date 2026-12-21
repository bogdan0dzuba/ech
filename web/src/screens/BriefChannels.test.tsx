import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

  it("сохраняет Threads и неизвестные коды при изменении других площадок", async () => {
    const save = open("threads, future, tg");
    expect((await screen.findByLabelText("Threads") as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByLabelText("ВКонтакте"));
    const section = screen.getByRole("region", { name: "Каналы публикации" });
    fireEvent.click(section.querySelector("button.primary") as HTMLButtonElement);
    await waitFor(() => expect(save).toHaveBeenCalledWith({ channels: "tg, vk, threads, future" }));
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
  it("ни разу не сохраненный раздел помечен «Не заполнено», а не «Сохранено»", async () => {
    open("tg");
    const about = await screen.findByRole("region", { name: "О компании" });
    expect(within(about).getByText("Не заполнено")).toBeTruthy();
    expect(within(about).queryByText("Сохранено")).toBeNull();
    const channels = screen.getByRole("region", { name: "Каналы публикации" });
    expect(within(channels).getByText("Сохранено")).toBeTruthy();
  });

  it("пустые каналы это выбор «только сайт», а не пропуск", async () => {
    open("");
    const channels = await screen.findByRole("region", { name: "Каналы публикации" });
    expect(within(channels).getByText("Только сайт")).toBeTruthy();
    expect(within(channels).queryByText("Не заполнено")).toBeNull();
  });
});
