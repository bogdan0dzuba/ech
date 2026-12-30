import { useState } from "react";
import type { OldTextPair, SiteEditItem, SiteEditLink } from "../api/types";
import { Badge, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { OldTextPairView } from "./OldTextView";
import { editErrorText, editReason, FIELD, STATUS } from "./siteEditModel";

export type EditAct = "approve" | "reject" | "rollback" | "check";

/** Место со ссылкой, как его увидит читатель: слова ссылки подчеркнуты, новый абзац стоит отдельно. Сама ссылка не нажимается: на сайте ее может еще не быть. */
function LinkText({ link }: { link: SiteEditLink }) {
  const words = <><strong style={{ textDecoration: "underline" }}>{link.words}</strong>{link.after}</>;
  if (!link.line) return <>{link.before}{words}</>;
  return (
    <>
      <p style={{ margin: 0 }}>{link.before}</p>
      <p style={{ margin: "0.5em 0 0" }}>Читайте также: {words}</p>
    </>
  );
}

/** Прежний и новый текст статьи рядом. onReady: показали, теперь можно согласовать. */
function Texts({ item, read, onReady }: { item: SiteEditItem; read: (id: string) => Promise<OldTextPair>; onReady: () => void }) {
  const q = useAsync(() => read(item.id).then((pair) => { onReady(); return pair; }), [item.id]);
  if (q.status === "loading") return <LoadingBlock rows={3} />;
  if (q.status === "error") return <ErrorState title="Не удалось показать тексты" hint={editErrorText(q.error)} onRetry={q.retry} />;
  return <OldTextPairView pair={q.data} before={item.before} after={item.after} />;
}

/** Что теряем вместе с уходящей статьей: сотрудник читает это до согласия. */
function Losses({ item }: { item: SiteEditItem }) {
  const r = item.retire;
  if (!r) return null;
  const facts = [
    r.headings.length > 0 && `Разделы: ${r.headings.join("; ")}.`,
    r.visits !== null && `Визитов из поиска за 28 дней: ${r.visits}.`,
    r.linked !== null && r.linked > 0 && (r.url ? `Ссылаются страниц сайта: ${r.linked}, ссылки продолжат работать.` : `Ссылаются страниц сайта: ${r.linked}. Их ссылки сломаются: лучше объединить.`),
  ].filter(Boolean);
  return (
    <>
      {facts.length > 0 && <p className="small" style={{ margin: 0 }}>{facts.join(" ")}</p>}
      {r.url && <p className="small" style={{ margin: 0, overflowWrap: "anywhere" }}>Адрес ведет на «{r.title}»: {r.url}</p>}
    </>
  );
}

/** Одна правка записи: «было / станет», причина и кнопки. owner: кто решает (владелец или, для старых записей, сотрудник). */
export function EditCard({ item, owner, enabled, busy, onAct, readText }: { item: SiteEditItem; owner: boolean; enabled: boolean; busy: boolean; onAct: (kind: EditAct, item: SiteEditItem, confirm?: boolean) => void; readText: (id: string) => Promise<OldTextPair> }) {
  const waits = item.status === "proposed";
  const [open, setOpen] = useState(waits); // новый текст до согласия виден сразу, сделанные правки открывают по нажатию
  const texts = item.field === "text" && (open || waits);
  const [seen, setSeen] = useState(item.field !== "text"); // текст статьи согласуют, только когда он показан
  const [sure, setSure] = useState(false); // корзине мало согласия: ее подтверждают отдельно
  const trash = item.field === "trash";
  const st = STATUS[item.status];
  const reason = editReason(item);
  return (
    <li className="card stack" data-edit={item.id} data-status={item.status}>
      <div className="panel-title">
        <strong>{FIELD[item.field]}{item.old ? ", старая запись сайта" : ""}</strong>
        <Badge tone={st.tone}>{item.status === "proposed" && !owner ? "Ждет согласия" : st.label}</Badge>
      </div>
      <p className="small muted" style={{ margin: 0, overflowWrap: "anywhere" }}>
        {item.post_url}
      </p>
      {!texts && <div className="grid-2 small">
        <div>
          <div className="muted">Было</div>
          <div data-testid="edit-before">{item.before || "пусто"}</div>
        </div>
        <div>
          <div className="muted">Станет</div>
          <div data-testid="edit-after">
            {item.link ? <LinkText link={item.link} /> : <strong>{item.after}</strong>}
          </div>
        </div>
      </div>}
      {item.field === "text" && (texts ? <Texts item={item} read={readText} onReady={() => setSeen(true)} /> : (
        <div><button type="button" className="btn sm" onClick={() => setOpen(true)}>Показать прежний и новый текст</button></div>
      ))}
      {item.link && <p className="small" style={{ margin: 0, overflowWrap: "anywhere" }}>Ссылка ведет на «{item.link.title}»: {item.link.url}</p>}
      <Losses item={item} />
      {item.auto && <p className="small muted">Правка сделана без согласия на каждую, по разрешению владельца.</p>}
      {reason && <p className="small" data-testid="edit-reason">{reason}</p>}
      {item.status === "proposed" && (
        <p className="small muted">
          Сайт пока не менялся. Согласие действует до {fmtDate(item.expires_at)}.
          {enabled ? "" : item.old ? " Владелец проекта выключил разрешение." : " Безопасная правка выключена: включите ее, чтобы согласовать."}
        </p>
      )}
      {owner && trash && item.can_approve && (
        <label className="row small" style={{ gap: 8, flexWrap: "nowrap", alignItems: "flex-start" }}><input type="checkbox" checked={sure} onChange={(e) => setSure(e.target.checked)} />Подтверждаю: статья уходит в корзину, по ее адресу будет ошибка, переходы на нее пропадут</label>
      )}
      {owner && (
        <div className="row">
          {item.can_approve && (
            <button className="btn primary" disabled={busy || !enabled || !seen || (trash && !sure)} onClick={() => (trash ? onAct("approve", item, true) : onAct("approve", item))}>
              {trash ? "Убрать в корзину" : "Согласовать и записать на сайт"}
            </button>
          )}
          {item.can_reject && (
            <button className="btn" disabled={busy} onClick={() => onAct("reject", item)}>
              Отклонить
            </button>
          )}
          {item.can_rollback && (
            <button className="btn" disabled={busy} onClick={() => onAct("rollback", item)}>
              Откатить
            </button>
          )}
          {item.can_check && (
            <button className="btn" disabled={busy} onClick={() => onAct("check", item)}>
              Проверить
            </button>
          )}
        </div>
      )}
    </li>
  );
}
