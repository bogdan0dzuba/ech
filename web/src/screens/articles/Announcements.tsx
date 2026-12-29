import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { Announcement, ArticleDetail, Me } from "../../api/types";
import { useMe } from "../../auth/session";
import { isOwner, isSeat } from "../../roles";
import { Badge, Banner, type Tone } from "../../ui/kit";
import { channelName } from "./ListTools";
import { DraftEdit, useDraftAct } from "./DraftEdit";
import { PostCall } from "./PostCall";
import { drawsPicture, PostPicture } from "./PostPicture";


/** Состояние анонса. Незнакомое состояние сервера не выдаем за успех. */
export function announcementBadge(a: Announcement, articleOut: boolean): { tone?: Tone; label: string } {
  switch (a.state) {
    case "planned": if (a.waits_channel) return { tone: "warn", label: "Ждет канала" };
      if (a.draft?.edited && !a.draft.approved) return { tone: "warn", label: "Ждет «Утвердить»" };
      return { tone: "accent", label: articleOut ? "Скоро выйдет" : "Выйдет после статьи" };
    case "declined": return { label: "Не публикуем" };
    case "no_text": return { label: "Не выйдет" };
    case "publishing": return { tone: "accent", label: "Отправляется" };
    case "published": return { tone: "ok", label: "Вышел" };
    case "failed": return { tone: "crit", label: "Не вышел" };
    default: return { tone: "warn", label: "Проверяем, вышел ли" };
  }
}

const REPOST_ERROR: Record<string, string> = {
  night: "Посты выходят с 10:00 до 21:00 по Москве. Повторите днем.",
  not_deletable: "Telegram не дал удалить пост. Проверьте, что у бота в канале есть право публиковать, или удалите пост сами.",
  network: "Telegram не отвечает. Повторите позже, пост на месте.",
  repost_unsure: "Telegram не подтвердил удаление. Нажмите «Опубликовать заново» еще раз: второй пост не выйдет.",
};

const LINK_MARK = "{{article_url}}";
/** Текст как в канале: без звездочек, список в Telegram точками. Адреса до выхода нет, поэтому ссылка показана словами. */
function postText({ body, channel }: { body: string; channel: string }) {
  const plain = body.replaceAll("**", "");
  const text = channel === "tg" ? plain.replace(/^- (?=\S)/gm, "• ") : plain;
  const hidden = /\[([^[\]\n]+)\]\(\{\{article_url\}\}\)/.exec(text);
  if (!hidden) return text.replaceAll(LINK_MARK, "[ссылка на статью]");
  return <>{text.slice(0, hidden.index)}<u>{hidden[1]}</u>{text.slice(hidden.index + hidden[0].length)}</>;
}

/** Кто меняет черновики: сервер решает так же (post_editor). */
export const editsDrafts = (me: Me) => !me.support && (isOwner(me) || isSeat(me));

/** Имя канала. Дзен повторяет пост Telegram, поэтому назван вместе с ним: текст у них один. */
export const channelLabel = (c: { channel: string; to_dzen?: boolean }) => channelName(c.channel) + (c.to_dzen ? " и Дзен" : "");

/** Вкладка канала. */
export function channelTab(a: Announcement): { id: string; label: string; mark?: string } {
  return { id: a.channel, label: channelLabel(a), mark: a.draft?.edited && !a.draft.approved ? "ждет «Утвердить»" : undefined };
}

/** Анонс статьи в одном канале: посмотреть текст и, пока он не ушел, снять. Согласовывать их не нужно (решение 1272), кроме тех, что клиент менял сам. */
export function PostPanel({ article, a, onDone, onStale }: { article: ArticleDetail; a: Announcement; onDone: (a: ArticleDetail) => void; onStale: () => void }) {
  const api = useApi();
  const me = useMe();
  const [confirm, setConfirm] = useState(false);
  const { busy, error, act } = useDraftAct(REPOST_ERROR, (next) => { setConfirm(false); onDone(next); }, onStale);
  const mayEdit = editsDrafts(me);
  const name = channelName(a.channel);
  const badge = announcementBadge(a, article.status === "published");
  const head = <div className="row"><h2>Пост: {channelLabel(a)}</h2><Badge tone={badge.tone}>{badge.label}</Badge></div>;

  if (!a.body) {
    return (
      <section className="card stack" data-announcement={a.channel} aria-label={`Пост: ${name}`}>
        {head}
        {a.state === "no_text" && <p className="small muted">В статье мало текста, подходящего для анонса.</p>}
      </section>
    );
  }
  return (
    <section className="card stack" data-announcement={a.channel} aria-label={`Пост: ${name}`}>
      {head}
      <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{postText({ body: a.body, channel: a.channel })}</p>
      {a.cover && !(mayEdit && a.picture) && <p className="small muted">Слова на картинке поста: «{a.cover}»</p>}
      {a.waits_channel && <p>Канал не принимает посты. <Link to={`/connect#${a.channel === "tg" ? "telegram" : a.channel}`}>Проверить подключение</Link></p>}
      {a.url && <p><a href={a.url} target="_blank" rel="noopener noreferrer">Открыть пост</a></p>}
      {a.to_dzen && a.state === "planned" && <p className="small muted">Дзен повторит этот пост вместе с призывом. Изменится пост, изменится и текст в Дзене.</p>}
      {error && <Banner kind="crit">{error}</Banner>}
      {mayEdit && !confirm && a.draft && a.state === "planned" && <DraftEdit articleId={article.id} channel={a.channel} d={a.draft} busy={busy} act={act} />}
      {mayEdit && !confirm && a.state === "planned" && a.channel !== "tg" && a.picture === null && <p className="small muted">Картинку сеть возьмет со страницы статьи.{drawsPicture(article.site_picture) ? " Поменять ее можно во вкладке «Сайт»." : ""}</p>}
      {mayEdit && !confirm && a.picture && (a.picture.original || drawsPicture(a.picture)) && <PostPicture article={article} channel={a.channel} p={a.picture} locked={busy} onDone={onDone} onStale={onStale} />}
      {mayEdit && !confirm && <PostCall article={article} a={a} busy={busy} act={act} />}
      {a.state === "planned" && mayEdit && (confirm ? (
        <>
          <p>Не публиковать анонс этой статьи? Вернуть его нельзя. Сама статья выйдет.</p>
          <div className="row">
            <button type="button" className="btn danger" disabled={busy} onClick={() => void act(() => api.declineAnnouncement(article.id, a.channel), "Анонс снят")}>Да, не публиковать</button>
            <button type="button" className="btn ghost" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
          </div>
        </>
      ) : (
        <div className="row"><button type="button" className="btn" onClick={() => setConfirm(true)}>Не публиковать анонс</button></div>
      ))}
      {a.state === "published" && a.can_repost && isOwner(me) && !me.support && (confirm ? (
        <>
          <p>Старый пост удалим из канала вместе с просмотрами и реакциями. Новый выйдет в течение 10 минут в нынешнем виде.</p>
          <div className="row">
            <button type="button" className="btn danger" disabled={busy} onClick={() => void act(() => api.repostAnnouncement(article.id, a.channel), "Старый пост удален, новый скоро выйдет")}>Удалить и опубликовать</button>
            <button type="button" className="btn ghost" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
          </div>
        </>
      ) : (
        <div className="row"><button type="button" className="btn" onClick={() => setConfirm(true)}>Опубликовать заново</button></div>
      ))}
    </section>
  );
}
