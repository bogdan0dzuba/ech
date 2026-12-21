import QRCode from "./encoder.js";

/** Код строится в браузере. URL передается как ASCII после нормализации URL. */
export function qrMatrix(value: string): boolean[][] {
  const qr = new QRCode(-1, 0);
  qr.addData(value);
  qr.make();
  return Array.from({ length: qr.moduleCount }, (_, row) =>
    Array.from({ length: qr.moduleCount }, (_, col) => qr.isDark(row, col)),
  );
}

export function qrPath(matrix: boolean[][]): string {
  return matrix.flatMap((row, y) => row.flatMap((dark, x) => dark ? [`M${x + 4} ${y + 4}h1v1h-1z`] : [])).join("");
}
