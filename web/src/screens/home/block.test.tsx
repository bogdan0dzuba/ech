import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useBlock } from "./block";

describe("useBlock", () => {
  it("ответ прежнего запроса не перезаписывает новый (быстрая смена периода)", async () => {
    const pending: Record<string, (v: string) => void> = {};
    const { result, rerender } = renderHook(({ period }) => useBlock(() => new Promise<string>((r) => { pending[period] = r; }), [period]), {
      initialProps: { period: "28" },
    });
    rerender({ period: "90" });
    await act(async () => pending["90"]("числа 90"));
    await waitFor(() => expect(result.current.status).toBe("ready"));
    await act(async () => pending["28"]("числа 28"));
    expect(result.current.status === "ready" && result.current.data).toBe("числа 90");
  });

  it("сбой при вызове это сбой блока; выключенный блок не запрашивает", async () => {
    const { result } = renderHook(() => useBlock<string>(() => { throw new Error("нет метода"); }, []));
    await waitFor(() => expect(result.current.status).toBe("error"));
    let called = false;
    const off = renderHook(() => useBlock(() => { called = true; return Promise.resolve(1); }, [], false));
    expect(off.result.current.status).toBe("off");
    expect(called).toBe(false);
  });
});
