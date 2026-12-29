import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type DraftRewriteState } from "../api/types";
import DraftRewrite from "./DraftRewrite";

const ON: DraftRewriteState = { enabled: true, has_key: true, month_kop: 41201, asks: 118, clients: 9, client_cap_kop: 30000, client_asks: 30 };

function open(over: Partial<Api>) {
  render(<ApiProvider api={{ getDraftRewrite: vi.fn().mockResolvedValue(ON), ...over } as unknown as Api}><DraftRewrite /></ApiProvider>);
}

describe("переделка черновиков клиентами в админке", () => {
  it("показывает расход, предел и выключается", async () => {
    const setDraftRewrite = vi.fn().mockResolvedValue({ ...ON, enabled: false });
    open({ setDraftRewrite });
    expect(await screen.findByText("В этом месяце: 413 руб., просьб 118, клиентов 9.")).toBeTruthy();
    expect(screen.getByText(/300 руб\. и 30 просьб в месяц/)).toBeTruthy();
    expect(screen.getByText("Работает")).toBeTruthy();
    fireEvent.click(screen.getByText("Выключить у всех"));
    expect(await screen.findByText("Выключено")).toBeTruthy();
    expect(setDraftRewrite).toHaveBeenCalledWith(false);
    expect(screen.getByText("Включить")).toBeTruthy();
  });

  it("без ключа говорит, что сделать, и не пишет «Работает»", async () => {
    open({ getDraftRewrite: vi.fn().mockResolvedValue({ ...ON, has_key: false }) });
    expect(await screen.findByText(/ключ RouterAI/)).toBeTruthy();
    expect(screen.getByText("Нужен ключ")).toBeTruthy();
    expect(screen.queryByText("Работает")).toBeNull();
  });

  it("просит код входа, если сервер его требует, и не меняет состояние", async () => {
    open({ setDraftRewrite: vi.fn().mockRejectedValue(new ApiRequestError("reauth_required", 403)) });
    fireEvent.click(await screen.findByText("Выключить у всех"));
    await waitFor(() => expect(document.querySelector("input")).toBeTruthy());
    expect(screen.getByText("Работает")).toBeTruthy();
  });
});
