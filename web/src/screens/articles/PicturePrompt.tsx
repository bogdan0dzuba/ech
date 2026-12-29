import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useApi } from "../../api/context";
import type { ArticleDetail, PictureTemplate, PostPictures } from "../../api/types";
import { Banner } from "../../ui/kit";
import { useDraftAct } from "./DraftEdit";
import { channelName } from "./ListTools";

/** Готовые стили, чтобы не начинать с пустого поля. Своими они станут, когда клиент их сохранит. */
const READY: PictureTemplate[] = [
  { id: "ready-flat", name: "Редакционная иллюстрация", text: "Плоская иллюстрация в синих тонах. Один главный объект, светлый фон, без надписей." },
  { id: "ready-photo", name: "Фотография", text: "Естественный свет, крупный план, без логотипов и текста." },
];
const NEW = "new";
const PROMPT_ERROR: Record<string, string> = {
  ask_empty: "Опишите стиль и сюжет словами, одной ссылки мало.",
  ask_long: "Стиль и сюжет: до 800 знаков каждый. Сократите текст.",
  ask_symbols: "В тексте есть служебные знаки. Напишите его обычными словами.",
  ask_personal: "Не получилось спрятать личные данные. Уберите имена, телефоны и почту.",
  template_name: "Назовите шаблон: до 40 знаков.",
  template_limit: "Сохранено 20 шаблонов, это предел. Удалите ненужный.",
  template_gone: "Этот шаблон удалили в другом окне. Назовите его и сохраните заново.",
};
const plain = (name: string) => name.trim().replace(/\s+/g, " ");

/** Чем будет нарисована картинка: промпт публикации, а без него стиль площадки. from: откуда он взялся. */
export function pictureWish(p: PostPictures, templates: PictureTemplate[]): { style: string; scene: string; from: string } | null {
  if (p.prompt) return { style: p.prompt.style, scene: p.prompt.scene, from: "сохранен для этой публикации" };
  const t = templates.find((x) => x.id === p.default);
  return t ? { style: t.text, scene: "", from: `стиль площадки «${t.name}»` } : null;
}

/** «Картинка публикации»: стиль из библиотеки, сюжет только этой публикации и весь промпт до рисования. Сохранение
 * ничего не рисует и не тратит. Сохраненный промпт не меняется, когда правят или удаляют шаблон. */
export function PicturePromptDialog({ article, channel, p, onClose, onDone, onStale }: {
  article: ArticleDetail; channel: string; p: PostPictures; onClose: () => void; onDone: (a: ArticleDetail) => void; onStale: () => void;
}) {
  const api = useApi();
  const id = useId();
  const box = useRef<HTMLDialogElement>(null);
  const nameBox = useRef<HTMLInputElement>(null);
  const { busy, error, act } = useDraftAct(PROMPT_ERROR, onDone, onStale);
  const own = article.picture_templates ?? [];
  const first = p.prompt ? own.find((t) => t.text === p.prompt!.style && t.id === p.default) ?? own.find((t) => t.text === p.prompt!.style) : own.find((t) => t.id === p.default) ?? own[0] ?? READY[0];
  const [pick, setPick] = useState(first?.id ?? NEW);
  const [name, setName] = useState(first && !own.includes(first) ? first.name : "");
  const [style, setStyle] = useState(p.prompt?.style ?? first?.text ?? "");
  const [scene, setScene] = useState(p.prompt?.scene ?? "");
  const [usual, setUsual] = useState(!!first && p.default === first.id);
  const [touched, setTouched] = useState(false); // галочку нажимали: только тогда стиль площадки меняется
  const [wrong, setWrong] = useState<string | null>(null);
  const started = useRef({ name: "", style: "" }); // новый шаблон, который начали и еще не сохранили
  const typed = useRef(false); // поля трогали руками: текст удаленного шаблона не считаем начатым новым
  const saved = own.find((t) => t.id === pick);
  const at = saved || READY.some((t) => t.id === pick) ? pick : NEW; // шаблон могли удалить в другом окне
  const current = own.find((t) => t.id === p.default);

  useEffect(() => {
    const el = box.current;
    if (el && !el.open) { if (el.showModal) el.showModal(); else el.setAttribute("open", ""); }
  }, []);
  function choose(to: string) {
    const t = [...own, ...READY].find((x) => x.id === to);
    if (pick === NEW && typed.current) started.current = { name, style };
    typed.current = false;
    setPick(to);
    setName(t ? (own.includes(t) ? "" : t.name) : started.current.name);
    setStyle(t?.text ?? started.current.style);
    setUsual(!!t && p.default === t.id);
    setTouched(false);
    setWrong(null);
    if (!t) nameBox.current?.focus();
  }
  /** Сохранить стиль в библиотеку. Ответ: id шаблона, null: не вышло. */
  async function keep(): Promise<string | null> {
    const title = saved?.name ?? plain(name);
    if (!saved && !title) { setWrong(PROMPT_ERROR.template_name); return null; }
    if (!saved && own.some((t) => t.name === title)) { setWrong("Шаблон с таким названием уже есть. Выберите его в списке или назовите иначе."); return null; }
    setWrong(null);
    let to: string | null = null;
    await act(async () => {
      const next = await api.savePictureTemplate(article.id, { name: title, text: style.trim() });
      to = next.picture_templates?.find((t) => t.name === title)?.id ?? null;
      return next;
    }, "Шаблон сохранен");
    if (to) { if (pick === NEW) started.current = { name: "", style: "" }; setPick(to); setName(""); if (usual) setTouched(true); } // прежний стиль площадки могли удалить: галочка теперь о новом
    return to;
  }
  async function save(e: FormEvent) {
    e.preventDefault();
    setWrong(null);
    // стиль площадки это всегда шаблон: новый сначала попадает в библиотеку
    const template = saved?.id ?? (usual ? await keep() : null);
    if (usual && !template) return;
    if (await act(() => api.savePicturePrompt(article.id, channel, { style: style.trim(), scene: scene.trim(), template, default: touched || template && template !== pick ? usual : null }), "Промпт сохранен")) onClose();
    else api.getArticle(article.id).then(onDone, () => undefined); // шаблон могли удалить в другом окне
  }
  const alert = wrong ?? error;
  return (
    <dialog ref={box} className="sign-dialog" aria-labelledby={`${id}-h`} onClose={onClose} onCancel={(e) => { if (busy) e.preventDefault(); }}>
      <div className="sign-dialog-h">
        <h2 id={`${id}-h`}>Картинка публикации</h2>
        <button type="button" className="btn ghost sm" aria-label="Закрыть" disabled={busy} onClick={onClose}>✕</button>
      </div>
      <form className="stack" onSubmit={(e) => void save(e)}>
        <p className="small muted" style={{ overflowWrap: "anywhere" }}>{channelName(channel)} · {article.title}</p>
        <div className="field">
          <label htmlFor={`${id}-pick`}>Шаблон промпта</label>
          <div className="sign-pick">
            <select id={`${id}-pick`} className="input" value={at} disabled={busy} onChange={(e) => choose(e.target.value)}>
              {own.map((t) => <option key={t.id} value={t.id}>{t.name}{t.id === p.default ? " (для площадки)" : ""}</option>)}
              {READY.filter((r) => r.id === pick || !own.some((t) => t.name === r.name)).map((t) => <option key={t.id} value={t.id}>{t.name} (готовый)</option>)}
              {at === NEW && <option value={NEW}>{p.prompt && style === p.prompt.style ? "Стиль этой публикации" : "Новый шаблон"}</option>}
            </select>
            <button type="button" className="btn" disabled={busy} onClick={() => choose(NEW)}>+ Создать</button>
            {saved && <button type="button" className="btn ghost" disabled={busy} onClick={() => void act(() => api.deletePictureTemplate(article.id, saved.id), "Шаблон удален").then((ok) => { if (ok) { setPick(NEW); typed.current = false; setUsual(false); setTouched(false); } })}>Удалить</button>}
          </div>
        </div>
        {!saved && (
          <div className="field">
            <label htmlFor={`${id}-name`}>Название шаблона</label>
            <input ref={nameBox} id={`${id}-name`} className="input" maxLength={40} value={name} disabled={busy} placeholder="Нужно, чтобы сохранить шаблон" onChange={(e) => { typed.current = true; setName(e.target.value); }} />
          </div>
        )}
        <div className="field">
          <label htmlFor={`${id}-style`}>Стиль и композиция</label>
          <textarea id={`${id}-style`} className="input" rows={3} maxLength={800} value={style} disabled={busy} placeholder="Например: плоская иллюстрация, один предмет, светлый фон" onChange={(e) => { typed.current = true; setStyle(e.target.value); }} />
          <div className="row"><button type="button" className="btn sm" disabled={busy || !style.trim() || saved?.text === style.trim()} onClick={() => void keep()}>Сохранить шаблон</button></div>
        </div>
        <label className="row"><input type="checkbox" checked={usual} disabled={busy} onChange={(e) => { setUsual(e.target.checked); setTouched(true); }} /> <span>По умолчанию для этой площадки</span></label>
        {usual && saved && saved.text !== style.trim() && <p className="small muted">Стиль изменен только здесь. Чтобы правка досталась и другим публикациям, нажмите «Сохранить шаблон».</p>}
        {saved && p.default === pick && <p className="small muted">Этим стилем рисуются публикации площадки, у которых нет своего промпта. Удалите шаблон, и стиля у площадки не будет.</p>}
        {usual && current && current.id !== pick && <p className="small muted">Заменит стиль площадки «{current.name}».</p>}
        <div className="field">
          <label htmlFor={`${id}-scene`}>Сюжет только для этой публикации</label>
          <textarea id={`${id}-scene`} className="input" rows={2} maxLength={800} value={scene} disabled={busy} placeholder="Например: покажи на карте два маршрута доставки" onChange={(e) => setScene(e.target.value)} />
        </div>
        <div className="sign-plan" role="group" aria-label="Итоговый промпт">
          <b className="small">Итоговый промпт</b>
          <span className="prompt-text">{[article.title, style.trim(), scene.trim()].filter(Boolean).join("\n")}</span>
          <span className="small muted">Мы сами добавим общие правила: горизонтальная картинка, одна понятная сцена, без букв, цифр, логотипов, узнаваемых людей, денег, документов и насилия. Имена, телефоны, почту и адреса сайтов мы прячем, но лучше их не писать.</span>
        </div>
        {alert && <Banner kind="crit">{alert}</Banner>}
        <div className="row sign-actions">
          <button className="btn primary" disabled={busy || !style.trim()}>Сохранить промпт</button>
          <button type="button" className="btn ghost" disabled={busy} onClick={onClose}>Отмена</button>
        </div>
        <p className="small muted">Сохранение ничего не рисует. Другой шаблон или другой стиль площадки этот промпт потом не изменит.</p>
      </form>
    </dialog>
  );
}
