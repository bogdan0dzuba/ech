/**
 * Мини-график в плитке: форма ряда за период без осей. null рвет линию (пропуск не ноль). Для чтения с экрана скрыт:
 * те же числа есть в основном графике и его таблице.
 */
export function sparkPath(values: (number | null)[], lowerIsBetter = false, w = 100, h = 26): string {
  const nums = values.filter((v): v is number => v !== null && Number.isFinite(v));
  if (!nums.length) return "";
  const min = Math.min(...nums);
  const span = Math.max(...nums) - min || 1;
  const n = values.length;
  let d = "";
  let pen = false;
  values.forEach((v, i) => {
    if (v === null || !Number.isFinite(v)) {
      pen = false;
      return;
    }
    const x = n <= 1 ? w / 2 : (i / (n - 1)) * w;
    const t = (v - min) / span;
    const y = lowerIsBetter ? 3 + t * (h - 6) : h - 3 - t * (h - 6);
    d += `${pen ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)} `;
    pen = true;
  });
  return d.trim();
}

export function Sparkline({ values, lowerIsBetter, active }: { values: (number | null)[]; lowerIsBetter?: boolean; active?: boolean }) {
  const d = sparkPath(values, lowerIsBetter);
  if (!d) return <div className="spark spark-empty" aria-hidden="true" />;
  return (
    <svg className="spark" viewBox="0 0 100 26" preserveAspectRatio="none" aria-hidden="true" focusable="false">
      <path d={d} fill="none" stroke={active ? "var(--accent)" : "var(--chart-soft)"} strokeWidth={1.5} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
    </svg>
  );
}
