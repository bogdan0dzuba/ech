import type { ReactNode } from "react";
import "./Settings.css";

/** Группа строк: один блок вместо отдельной карточки на каждую настройку. */
export function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="set-group" aria-label={title}>
      <h2 className="set-title">{title}</h2>
      <div className="set-list">{children}</div>
    </section>
  );
}

/** Строка: название, что сейчас, и содержимое по нажатию. Содержимое есть на странице всегда, поэтому состояние видно и свернутым.
 * `open` раскрывает строку, в которой нужно действие; дальше ее сворачивает и раскрывает человек. */
export function Row({ id, title, value, open, children }: { id: string; title: string; value?: ReactNode; open?: boolean; children?: ReactNode }) {
  const head = (
    <>
      <span className="set-name">{title}</span>
      <span className="set-value">{value}</span>
    </>
  );
  if (!children) return <div className="set-row set-plain" data-setting={id}><div className="set-head">{head}</div></div>;
  return (
    <details className="set-row" data-setting={id} open={open}>
      <summary className="set-head">{head}</summary>
      <div className="set-body">{children}</div>
    </details>
  );
}
