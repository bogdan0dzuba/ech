import { describe, expect, it } from "vitest";
import { qrMatrix, qrPath } from "./matrix";

describe("QR invitation", () => {
  it("builds a square QR with finder patterns and a quiet zone", () => {
    const matrix = qrMatrix("https://app.echo-ai.tech/access/abc123");
    expect(matrix.length % 4).toBe(1);
    expect(matrix.every((row) => row.length === matrix.length)).toBe(true);
    expect(matrix[0].slice(0, 7)).toEqual(Array(7).fill(true));
    expect(matrix[1].slice(0, 7)).toEqual([true, false, false, false, false, false, true]);
    expect(qrPath(matrix)).toContain("M4 4h1v1h-1z");
  });
  it("encodes different invitations differently", () => {
    expect(qrPath(qrMatrix("https://app.echo-ai.tech/access/a"))).not.toBe(qrPath(qrMatrix("https://app.echo-ai.tech/access/b")));
  });
});
