declare class QRCode {
  constructor(version: number, correction: number);
  addData(data: string): void;
  make(): void;
  moduleCount: number;
  isDark(row: number, column: number): boolean;
}
export default QRCode;
