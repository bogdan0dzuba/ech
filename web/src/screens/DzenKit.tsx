import { useEffect, useRef, useState, type SyntheticEvent } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { DzenAvatar } from "../api/types";
import { useMe } from "../auth/session";
import { qrMatrix, qrPath } from "../qr/matrix";
import { toast } from "../ui/kit";
import { channelDescription, channelHandles, channelNames, inviteText, DZEN_DESCRIPTION_MAX } from "./dzenKitText";

const NEED = 10; // первые подписчики: условие Дзена для ленты (docs/research/dzen-rss.md)

async function copy(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${what}: скопировано`);
  } catch {
    toast("Не удалось скопировать: выделите текст вручную");
  }
}
const CopyButton = ({ text, what, label = "Скопировать" }: { text: string; what: string; label?: string }) => (
  <button type="button" className="btn sm" disabled={!text.trim()} onClick={() => void copy(text, what)}>{label}<span className="sr-only">: {what.toLowerCase()}</span></button>
);

/** Оформление канала Дзена и первые подписчики (Issue #1928). channel: сохраненный адрес канала или null.
 *  enough: подписчики уже набраны, приглашать не просим. Родитель задает key проекта: набранные здесь тексты нигде не сохраняются и к другому проекту не переходят. */
export function DzenKit({ channel, enough = false }: { channel: string | null; enough?: boolean }) {
  return (
    <div className="stack" data-dzen-kit>
      <Design />
      {channel && !enough && <Invite url={channel} />}
    </div>
  );
}

/** Свернуто: анкету и значок с сайта клиента читаем, только когда раздел открыли. */
function Design() {
  const [open, setOpen] = useState(false);
  const toggle = (e: SyntheticEvent<HTMLDetailsElement>) => setOpen(e.currentTarget.open);
  return (
    <details open={open} onToggle={toggle}>
      <summary>Название, описание и картинка для канала</summary>
      {open && <Fields />}
    </details>
  );
}

function Fields() {
  const api = useApi();
  const me = useMe();
  const [brief, setBrief] = useState<{ company: string; services: string; regions: string } | null | "failed">(null);
  const [avatar, setAvatar] = useState<DzenAvatar | null | "failed">(null);
  const [name, setName] = useState<string | null>(null);
  const [description, setDescription] = useState<string | null>(null);
  const alive = useRef(false);
  useEffect(() => {
    alive.current = true;
    void api.getBrief().then(
      (b) => alive.current && setBrief({ company: b.data.company ?? "", services: b.data.services ?? "", regions: b.data.regions ?? "" }),
      () => alive.current && setBrief("failed"),
    );
    void api.getDzenAvatar().then(
      (a) => alive.current && setAvatar(a),
      () => alive.current && setAvatar("failed"),
    );
    return () => { alive.current = false; };
  }, [api]);

  if (brief === null) return <p className="small muted" role="status">Готовим оформление…</p>;
  const facts = brief === "failed" ? { company: "", services: "", regions: "" } : brief;
  const names = channelNames(me.client.name, facts.company, facts.services);
  const shownName = name ?? names[0] ?? "";
  const shownDescription = description ?? channelDescription(facts.company, facts.services, facts.regions);
  const handles = channelHandles(me.client.name, me.site?.url);
  return (
    <div className="stack">
      <p className="small muted">Создайте канал на <a href="https://dzen.ru" target="_blank" rel="noopener noreferrer">dzen.ru</a> или откройте свой, перенесите эти поля в настройки канала и вставьте его адрес в поле выше. Все можно поправить.</p>
      {brief === "failed" && <p className="small muted" role="status">Анкету прочитать не вышло, поэтому описание пустое. Откройте раздел позже.</p>}

      <label htmlFor="dzen-kit-name">Название канала</label>
      <input id="dzen-kit-name" className="input" type="text" maxLength={140} value={shownName} onChange={(e) => setName(e.target.value)} />
      <div className="row">
        <CopyButton text={shownName} what="Название" />
        {names.filter((x) => x !== shownName).map((x) => <button key={x} type="button" className="chip" onClick={() => setName(x)}>{x}</button>)}
      </div>

      <label htmlFor="dzen-kit-about">Описание</label>
      <textarea id="dzen-kit-about" className="input" rows={4} maxLength={DZEN_DESCRIPTION_MAX} value={shownDescription} onChange={(e) => setDescription(e.target.value)} />
      <div className="row">
        <CopyButton text={shownDescription} what="Описание" />
        <span className="small muted">{shownDescription.length} из {DZEN_DESCRIPTION_MAX} знаков</span>
      </div>
      {brief !== "failed" && !facts.company.trim() && <p className="small muted">Заполните <Link to="/brief">«О компании»</Link>, и описание соберется само.</p>}

      {handles.length > 0 && <>
        <span>Короткий адрес канала</span>
        <ul className="stack" style={{ listStyle: "none", margin: 0, paddingLeft: 0, gap: 4 }}>
          {handles.map((h) => <li key={h} className="row"><code>{h}</code><CopyButton text={h} what={`Адрес ${h}`} /></li>)}
        </ul>
        <span className="small muted">Свободен ли адрес, покажет Дзен. Заняты все: добавьте к любому свое слово.</span>
      </>}

      <span>Картинка канала</span>
      {avatar === null && <p className="small muted" role="status">Берем значок с вашего сайта…</p>}
      {avatar === "failed" && <p className="small muted">Картинку подготовить не вышло. Загрузите в Дзене свой логотип или откройте раздел позже.</p>}
      {avatar !== null && avatar !== "failed" && <div className="row">
        <img src={avatar.image} width={96} height={96} alt="Картинка канала" style={{ borderRadius: "50%", border: "1px solid var(--line-strong)" }} />
        <div className="stack" style={{ gap: 4 }}>
          <a className="btn sm" href={avatar.image} download="dzen-avatar.png">Скачать картинку</a>
          <span className="small muted">{avatar.source === "site" ? "Значок вашего сайта." : "Значок с сайта взять не вышло, поставили первые буквы."} Есть логотип получше: загрузите в Дзене его.</span>
        </div>
      </div>}
    </div>
  );
}

function Invite({ url }: { url: string }) {
  const me = useMe();
  const [text, setText] = useState<string | null>(null);
  const shown = text ?? inviteText(channelNames(me.client.name, "", "")[0] ?? me.client.name, url);
  const canShare = typeof navigator.share === "function";
  const matrix = qrMatrix(url);
  const size = matrix.length + 8;
  return (
    <div className="stack" data-dzen-invite>
      <h3>Первые {NEED} подписчиков</h3>
      <p className="small">Пригласите первых {NEED} подписчиков: поделитесь ссылкой на канал с сотрудниками, коллегами или партнерами. Пока вы набираете аудиторию, Echo AI продолжит готовить материалы. Сколько уже подписалось, видно в Студии Дзена.</p>
      <div className="row">
        <CopyButton text={url} what="Ссылка на канал" label="Скопировать ссылку" />
        {canShare && <button type="button" className="btn sm" onClick={() => void navigator.share({ text: shown }).catch(() => undefined)}>Поделиться</button>}
      </div>
      <label htmlFor="dzen-kit-invite">Текст приглашения</label>
      <textarea id="dzen-kit-invite" className="input" rows={4} value={shown} onChange={(e) => setText(e.target.value)} />
      <div className="row"><CopyButton text={shown} what="Приглашение" label="Скопировать приглашение" /></div>
      <details>
        <summary>QR-код канала</summary>
        <svg role="img" aria-label="QR-код канала" viewBox={`0 0 ${size} ${size}`} width="200" height="200" style={{ maxWidth: "100%", height: "auto" }} shapeRendering="crispEdges">
          <rect width={size} height={size} fill="white" />
          <path d={qrPath(matrix)} fill="black" />
        </svg>
      </details>
    </div>
  );
}
