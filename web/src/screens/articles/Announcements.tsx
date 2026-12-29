import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import { ApiRequestError, type Announcement, type ArticleDetail } from "../../api/types";
import { useMe } from "../../auth/session";
import { errorText } from "../../errors";
import { isOwner, isSeat } from "../../roles";
import { Badge, Banner, toast, type Tone } from "../../ui/kit";
import { CHANNEL } from "../PublishingCard";
import { DRAFT_ERROR, DRAFT_FAILED, DraftEdit } from "./DraftEdit";
import { CALL_ERROR, PostCall } from "./PostCall";

const nameOf = (channel: string) => CHANNEL[channel] ?? channel;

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

/** Анонсы статьи: посмотреть текст и, пока он не ушел, снять. Согласовывать их не нужно (решение 1272), кроме тех, что клиент менял сам. */
export function Announcements({ article, onDone, onStale }: { article: ArticleDetail; onDone: (a: ArticleDetail) => void; onStale: () => void }) {
  const items = article.announcements ?? [];
  if (!items.length) return null;
  return (
    <section className="help-qs" aria-label="Анонсы статьи">
      {items.map((a) => <Row key={a.channel} article={article} a={a} onDone={onDone} onStale={onStale} />)}
    </section>
  );
}

function Row({ article, a, onDone, onStale }: { article: ArticleDetail; a: Announcement; onDone: (a: ArticleDetail) => void; onStale: () => void }) {
  const api = useApi();
  const me = useMe();
  const [open, setOpen] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mayEdit = !me.support && (isOwner(me) || isSeat(me)); // сервер решает так же (post_editor)
  const name = nameOf(a.channel);
  const badge = announcementBadge(a, article.status === "published");
  const head = <><span>Анонс: {name}</span><Badge tone={badge.tone}>{badge.label}</Badge></>;

  async function act(run: () => Promise<ArticleDetail>, done: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    try {
      const next = await run();
      toast(done);
      setConfirm(false);
      onDone(next);
      return true;
    } catch (e) {
      const code = e instanceof ApiRequestError ? e.code : null;
      if (code === "not_decidable" || code === "not_repostable") onStale();
      else setError((code && (REPOST_ERROR[code] ?? CALL_ERROR[code] ?? DRAFT_ERROR[code] ?? (code.startsWith("rewrite_") ? DRAFT_FAILED : undefined))) || errorText(e));
      return false;
    } finally {
      setBusy(false);
    }
  }

  if (!a.body) {
    return (
      <div className="card" data-announcement={a.channel}>
        <div className="row">{head}</div>
        {a.state === "no_text" && <p className="small muted">В статье мало текста, подходящего для анонса.</p>}
      </div>
    );
  }
  return (
    <details className="help-q" data-announcement={a.channel} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary style={{ flexWrap: "wrap", gap: 8, padding: "8px 0" }}>{head}<span className="small muted" style={{ marginLeft: "auto" }}>{open ? "Свернуть" : "Посмотреть"}</span></summary>
      <div className="stack">
        <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{postText({ body: a.body, channel: a.channel })}</p>
        {a.cover && <p className="small muted">Слова на картинке поста: «{a.cover}»</p>}
        {a.waits_channel && <p>Канал не принимает посты. <Link to={`/connect#${a.channel === "tg" ? "telegram" : a.channel}`}>Проверить подключение</Link></p>}
        {a.url && <p><a href={a.url} target="_blank" rel="noopener noreferrer">Открыть пост</a></p>}
        {a.to_dzen && a.state === "planned" && <p className="small muted">Дзен повторяет пост из Telegram вместе с призывом. Отдельного текста для Дзена нет.</p>}
        {error && <Banner kind="crit">{error}</Banner>}
        {mayEdit && !confirm && <DraftEdit article={article} a={a} busy={busy} act={act} />}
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
      </div>
    </details>
  );
}
