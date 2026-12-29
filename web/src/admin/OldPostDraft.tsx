import { useState } from "react";
import type { OldText } from "../api/types";
import { draftOf, OldTextBlocks } from "../screens/OldTextView";

/** Новый текст старой записи: сотрудник видит прежний рядом и пишет свой (Issue #1590, этап 4). */
export function OldPostDraft({ old, value, onChange }: { old: OldText; value: string; onChange: (value: string) => void }) {
  const [asked, setAsked] = useState(false);
  const base = () => { setAsked(false); onChange(draftOf(old.blocks)); };
  const length = value.trim().length;
  const must = old.inserts.filter((x) => x.must);
  const soft = old.inserts.filter((x) => !x.must);
  return (
    <div className="stack">
      <div className="old-text-pair small">
        <div>
          <div className="muted">Сейчас на сайте: «{old.title}», слов: {old.words}</div>
          <OldTextBlocks blocks={old.blocks} label="Сейчас на сайте" numbered />
        </div>
        <label className="stack">
          Новый текст статьи (от {old.min} знаков, сейчас {length})
          <textarea className="input old-text-draft" value={value} maxLength={old.max} onChange={(e) => onChange(e.target.value)} />
        </label>
      </div>
      <div className="row">
        <button type="button" className="btn sm" onClick={() => (value.trim() ? setAsked(true) : base())}>Взять прежний текст за основу</button>
        {asked && <span className="row small">Ваш текст будет заменен. <button type="button" className="btn sm" onClick={base}>Заменить</button> <button type="button" className="btn sm" onClick={() => setAsked(false)}>Не менять</button></span>}
      </div>
      <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
        <li>Между абзацами пустая строка. Подзаголовок: «## Текст», пункт списка: «- текст», ссылка: «[слова](адрес)».</li>
        {must.length > 0 && <li>Останутся обязательно: {must.map((x) => `${x.n}) ${x.what}`).join("; ")}. Место назовите отдельной строкой: «{`{{вставка ${must[0].n}}}`}». Без нее вставка встанет в конец.</li>}
        {soft.length > 0 && <li>Картинки и таблицы: {soft.map((x) => `${x.n}) ${x.what}`).join("; ")}. Без строки «{`{{вставка ${soft[0].n}}}`}» в новом тексте их не будет.</li>}
        <li>Факты, цены, сроки и обещания сверьте с клиентом до согласия: этот текст прочтут его покупатели.</li>
      </ul>
    </div>
  );
}
