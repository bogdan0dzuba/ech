import type { SiteEditItem, SiteEditLink } from "../api/types";
import { Badge, fmtDate } from "../ui/kit";
import { editReason, FIELD, STATUS } from "./siteEditModel";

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

/** Одна правка записи: «было / станет», причина и кнопки. owner: кто решает (владелец или, для старых записей, сотрудник). */
export function EditCard({ item, owner, enabled, busy, onAct }: { item: SiteEditItem; owner: boolean; enabled: boolean; busy: boolean; onAct: (kind: EditAct, item: SiteEditItem) => void }) {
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
      <div className="grid-2 small">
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
      </div>
      {item.link && <p className="small" style={{ margin: 0, overflowWrap: "anywhere" }}>Ссылка ведет на «{item.link.title}»: {item.link.url}</p>}
      {item.auto && <p className="small muted">Правка сделана без согласия на каждую, по разрешению владельца.</p>}
      {reason && <p className="small" data-testid="edit-reason">{reason}</p>}
      {item.status === "proposed" && (
        <p className="small muted">
          Сайт пока не менялся. Согласие действует до {fmtDate(item.expires_at)}.
          {enabled ? "" : item.old ? " Владелец проекта выключил разрешение." : " Безопасная правка выключена: включите ее, чтобы согласовать."}
        </p>
      )}
      {owner && (
        <div className="row">
          {item.can_approve && (
            <button className="btn primary" disabled={busy || !enabled} onClick={() => onAct("approve", item)}>
              Согласовать и записать на сайт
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
