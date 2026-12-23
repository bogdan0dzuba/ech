import { useState } from "react";
import { agentConnectPrompt, developerSpec, handoffHash, handoffLink, parseHandoffHash, type ConnectContext, type HandoffKind } from "../connectPrompts";
import { toast } from "../ui/kit";

async function copyText(text: string, ok: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    toast(ok);
    return true;
  } catch {
    toast("Не удалось скопировать: текст открыт ниже, выделите его вручную");
    return false;
  }
}

/**
 * Передача подключения сайта помощнику (поручение владельца 18.12.2026): две кнопки, «Передать задачу ИИ-агенту»
 * (одноразовое задание на подключение, а не на публикацию каждой статьи) и «Инструкция для разработчика» (техническое
 * задание: скопировать текст или ссылку на страницу /handoff, ссылка несет только адрес сайта, раздел и движок).
 * Текст виден по раскрытию: человек видит, что именно отдает. Паролей, токенов и имени клиента в тексте нет.
 */
export function HandoffActions({ ctx }: { ctx: ConnectContext }) {
  const [open, setOpen] = useState<HandoffKind | null>(null);
  const agent = agentConnectPrompt(ctx);
  const dev = developerSpec(ctx);
  // получатель принимает не всякий адрес раздела (parseHandoffHash): ссылку, которая у него не откроется, не предлагаем
  const link = parseHandoffHash(handoffHash(ctx, "dev"), ctx.cabinetUrl) ? handoffLink(window.location.origin, ctx, "dev") : null;
  async function copy(kind: HandoffKind) {
    const ok = await copyText(kind === "agent" ? agent : dev, kind === "agent" ? "Задание скопировано: вставьте его в чат с вашим ИИ-агентом" : "Инструкция скопирована: отправьте ее разработчику");
    if (!ok) setOpen(kind);
  }
  async function share() {
    if (!link) return;
    // на телефоне системное меню «Поделиться», иначе ссылка в буфер
    if (typeof navigator.share === "function") {
      try {
        await navigator.share({ title: "Инструкция для разработчика: подключение сайта к Echo AI", url: link });
        return;
      } catch (e) {
        if ((e as Error)?.name === "AbortError") return;
      }
    }
    const ok = await copyText(link, "Ссылка скопирована: отправьте ее разработчику. Паролей в ней нет");
    if (!ok) setOpen("dev");
  }
  return (
    <div className="ai-task" data-handoff>
      <div className="stack" style={{ gap: 4, minWidth: 0 }}>
        <b>Пусть подключит помощник</b>
        <span className="small muted">Один раз: помощник изучит сайт, подготовит подключение и проверит его. Паролей и ключей в задании нет, их никому передавать не нужно.</span>
      </div>
      <div className="row" style={{ flexWrap: "wrap" }}>
        <button type="button" className="btn primary" onClick={() => void copy("agent")}>
          Передать задачу ИИ-агенту
        </button>
        <button type="button" className="btn" onClick={() => void copy("dev")}>
          Инструкция для разработчика
        </button>
        {link && (
          <button type="button" className="btn ghost" onClick={() => void share()}>
            Отправить ссылку разработчику
          </button>
        )}
      </div>
      {!link && (
        <p className="small muted" style={{ margin: 0 }} data-handoff-no-link>
          Для этого раздела ссылки на инструкцию нет: его адрес в нее не помещается. Нажмите «Инструкция для разработчика» и отправьте скопированный текст, адрес раздела в нем верный.
        </p>
      )}
      <details open={open === "agent"} onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open ? "agent" : open === "agent" ? null : open)}>
        <summary className="small">Показать задание для ИИ-агента</summary>
        <pre className="ai-task-text mono small" data-handoff-text="agent">{agent}</pre>
      </details>
      <details open={open === "dev"} onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open ? "dev" : open === "dev" ? null : open)}>
        <summary className="small">Показать инструкцию для разработчика</summary>
        <pre className="ai-task-text mono small" data-handoff-text="dev">{dev}</pre>
        {link && (
          <p className="small muted" style={{ margin: "8px 0 0", overflowWrap: "anywhere" }}>
            Ссылка: <a href={link}>{link}</a>
          </p>
        )}
      </details>
    </div>
  );
}
