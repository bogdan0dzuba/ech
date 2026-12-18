import { useState } from "react";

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
  /** Короткая подпись для телефона (до 520 px), чтобы переключатель помещался в одну строку. */
  short?: string;
}

export function Segmented<T extends string>({ label, value, options, onChange, size }: { label: string; value: T; options: SegOption<T>[]; onChange: (v: T) => void; size?: "sm" }) {
  // вариант без поддержки остается в фокусе (aria-disabled, а не disabled): нажатие и клавиатура показывают причину
  // текстом под переключателем, а не только во всплывающем title, которого на телефоне нет
  const [why, setWhy] = useState<string | null>(null);
  const group = (
    <div className={`seg${size === "sm" ? " seg-sm" : ""}`} role="group" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.id}
          type="button"
          aria-pressed={value === o.id}
          aria-disabled={o.unsupported ? true : undefined}
          aria-label={o.short ? o.label : undefined}
          title={o.unsupported}
          onClick={() => {
            if (o.unsupported) {
              setWhy(why === o.unsupported ? null : o.unsupported);
              return;
            }
            setWhy(null);
            onChange(o.id);
          }}
        >
          {o.short ? (
            <>
              <span className="seg-long">{o.label}</span>
              <span className="seg-short">{o.short}</span>
            </>
          ) : (
            o.label
          )}
        </button>
      ))}
    </div>
  );
  return (
    <div className="seg-wrap">
      {group}
      <span className="seg-why" role="status">{why ?? ""}</span>
    </div>
  );
}
