import { useId, useState } from "react";
import { useApi } from "../../api/context";
import type { ArticleDetail, PostPictures } from "../../api/types";
import { Banner } from "../../ui/kit";
import { ArticleImage } from "./ArticleImage";
import { useDraftAct } from "./DraftEdit";

/** Почему картинка не вышла и что сделать. Правила держит сервер (publishing/pictures.py). */
export const PICTURE_ERROR: Record<string, string> = {
  ask_empty: "Опишите словами, что нарисовать.",
  ask_long: "Описание длиннее 600 знаков. Сократите его.",
  ask_symbols: "В описании есть служебные знаки. Напишите его обычным текстом.",
  ask_personal: "Не получилось спрятать личные данные из описания. Уберите имена, телефоны и почту.",
  rewrite_off: "Сейчас нарисовать картинку нельзя. Попробуйте позже или напишите нам.",
  picture_failed: "Нарисовать не получилось, прежняя картинка на месте. Опишите ее иначе или повторите позже.",
  template_name: "Назовите шаблон: до 40 знаков.",
  template_limit: "Сохранено 20 шаблонов, это предел. Удалите ненужный.",
};

/** Есть ли что показать: рисовать можно или клиент уже рисовал. */
export const drawsPicture = (p: PostPictures | null | undefined): p is PostPictures => !!p && (p.can_draw || p.versions.length > 0);

/** Картинка поста или статьи (channel site): какая уйдет, нарисовать другую своими словами, вернуть прежнюю, сохранить
 * описание шаблоном. Новая картинка ждет «Утвердить» вместе с текстом. */
export function PostPicture({ article, channel, p, locked, onDone, onStale }: {
  article: ArticleDetail; channel: string; p: PostPictures; locked: boolean; onDone: (a: ArticleDetail) => void; onStale: () => void;
}) {
  const api = useApi();
  const id = useId();
  const { busy, error, act } = useDraftAct(PICTURE_ERROR, onDone, onStale);
  const [ask, setAsk] = useState("");
  const [drawing, setDrawing] = useState(false);
  const [name, setName] = useState<string | null>(null);
  const site = channel === "site";
  const list: (string | null)[] = [null, ...p.versions.map((v) => v.id)];
  const at = Math.max(0, list.indexOf(p.current));
  const shown = p.versions.find((v) => v.id === p.current);
  const wait = drawing || p.busy;
  const stop = busy || locked || wait;
  const templates = article.picture_templates ?? [];
  const go = (step: number) => void act(() => api.setPicture(article.id, channel, list[at + step]), "Показываем другую картинку");
  async function draw() {
    setDrawing(true);
    const ok = await act(() => api.drawPicture(article.id, channel, ask.trim()), "Готово, посмотрите картинку");
    if (!ok) api.getArticle(article.id).then(onDone, () => undefined); // отметка «рисуется» могла устареть
    setDrawing(false);
  }
  async function save() {
    if (await act(() => api.savePictureTemplate(article.id, { name: name ?? "", text: ask.trim() }), "Шаблон сохранен")) setName(null);
  }
  return (
    <section className="stack" aria-labelledby={`${id}-h`} data-picture={channel}>
      <h3 id={`${id}-h`}>Картинка</h3>
      <div className="draft-cols">
      <div className="pic-shot">
        {shown ? <ArticleImage key={shown.id} post id={article.id} name={shown.id} alt={`Картинка по описанию: ${shown.ask}`} width={1280} height={720} />
          : site && article.cover ? <ArticleImage id={article.id} name={article.cover.name} alt={article.cover.alt} width={article.cover.width} height={article.cover.height} />
          : p.original ? <ArticleImage key="original" post id={article.id} name="original" alt={`Обложка со словами: ${p.original}`} width={1280} height={720} />
            : <p className="small muted">{site ? "Картинки у статьи пока нет." : "Своей картинки у поста нет."}</p>}
      </div>
      <div className="stack draft-side">
      {list.length > 1 && (
        <div className="row">
          <button type="button" className="btn sm" disabled={stop || at === 0} aria-label="Прежняя картинка" onClick={() => go(-1)}>←</button>
          <span className="small">Картинка {at + 1} из {list.length}</span>
          <button type="button" className="btn sm" disabled={stop || at === list.length - 1} aria-label="Следующая картинка" onClick={() => go(1)}>→</button>
        </div>
      )}
      {site && <p className="small muted">Ее увидят на странице статьи. ВКонтакте и Threads обычно показывают ее в карточке ссылки, Telegram возьмет ее, если у поста нет своей картинки.</p>}
      {shown && <p className="small muted" style={{ overflowWrap: "anywhere" }}>Описание: «{shown.ask}»</p>}
      {error && <Banner kind="crit">{error}</Banner>}
      {p.can_draw && <details className="compare" open={wait || undefined}><summary>{list.length > 1 || p.original ? "Нарисовать другую картинку" : "Нарисовать картинку"}</summary>{p.left === 0 ? <p className="small muted">Просьбы на этот месяц закончились. Новые появятся первого числа.</p> : (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void draw(); }}>
          <div className="field">
            <label htmlFor={id}>Что нарисовать</label>
            <textarea id={id} className="input" rows={3} maxLength={600} value={ask} disabled={wait} placeholder="Например: светлая кухня, на столе рулетка и чертеж" aria-describedby={`${id}-hint`} onChange={(e) => setAsk(e.target.value)} />
            <span id={`${id}-hint`} className="small muted">Картинку нарисует зарубежная нейросеть, без букв и логотипов. Имена, телефоны и почту мы прячем за метками, но лучше их не писать. Осталось просьб в этом месяце: {p.left}</span>
          </div>
          {templates.length > 0 && (
            <div className="stack" role="group" aria-label="Мои шаблоны картинок">
              <span className="small">Мои шаблоны картинок</span>
              {templates.map((t) => (
                <div className="row" key={t.id}>
                  <button type="button" className="btn sm" style={{ overflowWrap: "anywhere", whiteSpace: "normal", textAlign: "left" }} disabled={wait} onClick={() => setAsk(t.text)}>{t.name}</button>
                  <button type="button" className="btn sm ghost" disabled={stop} aria-label={`Удалить шаблон «${t.name}»`} onClick={() => void act(() => api.deletePictureTemplate(article.id, t.id), "Шаблон удален")}>Удалить</button>
                </div>
              ))}
            </div>
          )}
          <div className="row">
            <button className="btn primary" disabled={stop || !ask.trim()}>{wait ? "Рисуем…" : shown ? "Нарисовать заново" : "Нарисовать"}</button>
            {name === null && <button type="button" className="btn ghost" disabled={stop || !ask.trim()} onClick={() => setName("")}>Сохранить описание как шаблон</button>}
            {wait && <span className="small muted" role="status">Обычно это до минуты.{p.busy && !drawing ? " Обновите страницу чуть позже." : ""}</span>}
          </div>
        </form>
      )}
      {name !== null && (
        <form className="field" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <label htmlFor={`${id}-name`}>Название шаблона</label>
          <div className="row">
            <input id={`${id}-name`} className="input" style={{ flex: "1 1 160px", width: "auto", minWidth: 0 }} maxLength={40} value={name} autoFocus onChange={(e) => setName(e.target.value)} />
            <button className="btn" disabled={busy || !name.trim() || !ask.trim()}>Сохранить</button>
            <button type="button" className="btn ghost" onClick={() => setName(null)}>Отмена</button>
          </div>
        </form>
      )}
      </details>}
      </div>
      </div>
    </section>
  );
}
