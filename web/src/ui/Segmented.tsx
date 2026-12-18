/**
 * Переключатель из нескольких кнопок (период, система, вид). Общий для всех экранов кабинета (docs/DESIGN-SYSTEM.md).
 * Вариант без поддержки показывается выключенным, а причина уходит в подсказку и в текст рядом (Issue 865: «если
 * показатель не поддерживает фильтр, явно обозначить это»).
 */
export interface SegOption<T extends string> {
  id: T;
  label: string;
  /** Причина, почему вариант сейчас недоступен; вариант выключен. */
  unsupported?: string;
}

export function Segmented<T extends string>({ label, value, options, onChange, size }: { label: string; value: T; options: SegOption<T>[]; onChange: (v: T) => void; size?: "sm" }) {
  return (
    <div className={`seg${size === "sm" ? " seg-sm" : ""}`} role="group" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.id}
          type="button"
          aria-pressed={value === o.id}
          disabled={Boolean(o.unsupported)}
          title={o.unsupported}
          onClick={() => onChange(o.id)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}
