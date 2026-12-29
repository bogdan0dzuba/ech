import type { ReactNode } from "react";
import type { OldTextBlock, OldTextPair } from "../api/types";

/** Текст старой записи для чтения (Issue #1590). Разметка сайта сюда не попадает: сервер присылает слова по абзацам. */
export function OldTextBlocks({ blocks, label, numbered = false }: { blocks: OldTextBlock[]; label: string; numbered?: boolean }) {
  return (
    <div className="old-text" role="region" aria-label={label} tabIndex={0}>
      {blocks.length === 0 && <p className="muted">пусто</p>}
      {blocks.map((b, i) => <Block key={i} block={b} numbered={numbered} />)}
    </div>
  );
}

/** Номер вставки нужен, пока пишут новый текст: в готовом они стоят в другом порядке. */
function Block({ block: { kind, text, n }, numbered }: { block: OldTextBlock; numbered: boolean }) {
  if (kind === "h") return <p><strong>{text}</strong></p>;
  if (kind === "li") return <p className="old-text-li">{text}</p>;
  if (kind === "quote") return <blockquote>{text}</blockquote>;
  if (kind === "insert") return <p className="old-text-insert">{numbered ? `Вставка ${n}` : "Вставка"}: {text}</p>;
  if (kind === "more") return <p className="muted">Граница анонса</p>;
  return <p>{text}</p>;
}

/** Прежний и новый текст рядом и то, что с ним случится: чего в новом нет и что встанет в конец. */
export function OldTextPairView({ pair, before, after }: { pair: OldTextPair; before: string; after: string }) {
  const side = (label: string, caption: string, blocks: OldTextBlock[]): ReactNode => (
    <div>
      <div className="muted">{caption}</div>
      <OldTextBlocks blocks={blocks} label={label} />
    </div>
  );
  return (
    <div className="stack" data-testid="edit-texts">
      <div className="old-text-pair small">
        {side("Прежний текст", before, pair.before)}
        {side("Новый текст", after, pair.after)}
      </div>
      {pair.dropped.length > 0 && <p className="small">В новом тексте не будет: {pair.dropped.join("; ")}.</p>}
      {pair.moved.length > 0 && <p className="small">Встанет в конец статьи: {pair.moved.join("; ")}.</p>}
    </div>
  );
}

/** Прежний текст заготовкой для нового: разметка Markdown, вставки на своих местах, пункты списка подряд. */
export function draftOf(blocks: OldTextBlock[]): string {
  let list = false;
  return blocks.filter((b) => b.kind !== "more").map((b) => {
    const gap = list && b.kind === "li" ? "\n" : "\n\n";
    list = b.kind === "li";
    return gap + (b.kind === "insert" ? `{{вставка ${b.n}}}` : b.mark + b.text.replace(/\n/g, "  \n"));
  }).join("").trim();
}
