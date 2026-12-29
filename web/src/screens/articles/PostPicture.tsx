import { useId, useState } from "react";
import { useApi } from "../../api/context";
import type { ArticleDetail, PostPictures } from "../../api/types";
import { Banner } from "../../ui/kit";
import { ArticleImage } from "./ArticleImage";
import { useDraftAct } from "./DraftEdit";
import { PicturePromptDialog, pictureWish } from "./PicturePrompt";

/** Почему картинка не вышла и что сделать. Правила держит сервер (publishing/pictures.py). */
export const PICTURE_ERROR: Record<string, string> = {
  prompt_changed: "Промпт с тех пор изменили в другом окне. Посмотрите его и нажмите «Нарисовать» еще раз.",
  ask_empty: "Сначала задайте промпт картинки.",
  ask_personal: "Не получилось спрятать личные данные из промпта. Уберите имена, телефоны и почту.",
  rewrite_off: "Сейчас нарисовать картинку нельзя. Попробуйте позже или напишите нам.",
  picture_failed: "Нарисовать не получилось, прежняя картинка на месте. Измените промпт или повторите позже.",
};

/** Есть ли что показать: рисовать можно или клиент уже рисовал. */
export const drawsPicture = (p: PostPictures | null | undefined): p is PostPictures => !!p && (p.can_draw || p.versions.length > 0);

/** Картинка поста или статьи (channel site): какая уйдет, нарисовать другую по промпту (PicturePrompt.tsx), вернуть
 * прежнюю. Новая картинка ждет «Утвердить» вместе с текстом. */
export function PostPicture({ article, channel, p, locked, onDone, onStale }: {
  article: ArticleDetail; channel: string; p: PostPictures; locked: boolean; onDone: (a: ArticleDetail) => void; onStale: () => void;
}) {
  const api = useApi();
  const id = useId();
  const { busy, error, act } = useDraftAct(PICTURE_ERROR, onDone, onStale);
  const [drawing, setDrawing] = useState(false);
  const [open, setOpen] = useState(false);
  const site = channel === "site";
  const list: (string | null)[] = [null, ...p.versions.map((v) => v.id)];
  const at = Math.max(0, list.indexOf(p.current));
  const shown = p.versions.find((v) => v.id === p.current);
  const wait = drawing || p.busy;
  const stop = busy || locked || wait;
  const wish = pictureWish(p, article.picture_templates ?? []);
  const go = (step: number) => void act(() => api.setPicture(article.id, channel, list[at + step]), "Показываем другую картинку");
  async function draw() {
    setDrawing(true);
    const ok = await act(() => api.drawPicture(article.id, channel, { style: wish?.style ?? "", scene: wish?.scene ?? "" }), "Готово, посмотрите картинку");
    if (!ok) api.getArticle(article.id).then(onDone, () => undefined); // отметка «рисуется» могла устареть
    setDrawing(false);
  }
  return (
    <section className="stack" aria-labelledby={`${id}-h`} data-picture={channel}>
      <h3 id={`${id}-h`}>Картинка</h3>
      <div className="draft-cols">
      <div className="pic-shot">
        {shown ? <ArticleImage key={shown.id} post id={article.id} name={shown.id} alt={`Картинка по описанию: ${shown.ask.slice(0, 160)}`} width={1280} height={720} />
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
      {shown && <p className="small muted prompt-text">Нарисована по описанию: «{shown.ask}»</p>}
      {error && <Banner kind="crit">{error}</Banner>}
      {p.can_draw && p.prompt !== undefined && (
        <div className="sign" role="group" aria-label="Промпт картинки">
          <p className="small muted"><b>Промпт картинки</b> · {wish ? wish.from : "не задан"}</p>
          {wish && <p className="prompt-text">{[wish.style, wish.scene].filter(Boolean).join("\n")}</p>}
          <div className="row">
            <button type="button" className={wish ? "btn sm" : "btn sm primary"} disabled={wait} onClick={() => setOpen(true)}>{p.prompt ? "Изменить промпт картинки" : "Картинка и шаблон промпта"}</button>
            {wish && p.left > 0 && <button type="button" className="btn sm primary" disabled={stop} onClick={() => void draw()}>{wait ? "Рисуем…" : shown ? "Нарисовать заново" : "Нарисовать"}</button>}
            {wait && <span className="small muted" role="status">Обычно это до минуты.{p.busy && !drawing ? " Обновите страницу чуть позже." : ""}</span>}
          </div>
          <p className="small muted">{p.left > 0 ? `Картинку нарисует зарубежная нейросеть. Осталось просьб в этом месяце: ${p.left}.` : "Просьбы на этот месяц закончились. Новые появятся первого числа."}</p>
          {open && <PicturePromptDialog article={article} channel={channel} p={p} onClose={() => setOpen(false)} onDone={onDone} onStale={() => { setOpen(false); onStale(); }} />}
        </div>
      )}
      </div>
      </div>
    </section>
  );
}
