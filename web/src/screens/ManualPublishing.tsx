import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { ManualRow, ManualState, ManualText } from "../api/types";
import { useMe } from "../auth/session";
import { publishKind } from "../connections";
import { manualErrorText, manualReasonText } from "../errors";
import { isOwner } from "../roles";
import { Badge, Banner, fmtDate, toast } from "./../ui/kit";
import { CHANNEL } from "./PublishingCard";
import { withContact } from "../ui/contact";

/** Ссылка из ответа сервера открывается, только если это https: чужая схема (javascript:) ссылкой не становится. */
export function safeHttps(url: string | null): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    return u.protocol === "https:" ? u.href : null;
  } catch {
    return null;
  }
}

function Row({ articleId, row, paused, owner, self, stopped, reload }: { articleId: string; row: ManualRow; paused: boolean; owner: boolean; self: boolean; stopped: boolean; reload: () => void }) {
  const api = useApi();
  const name = CHANNEL[row.channel] ?? row.channel;
  const site = row.channel === "site";
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [text, setText] = useState<ManualText | null>(null);
  const [url, setUrl] = useState("");
  const [confirm, setConfirm] = useState(false);
  const link = safeHttps(row.url);

  async function run(fn: () => Promise<void>, done?: string) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      if (done) toast(done);
      reload();
    } catch (e) {
      setError(manualErrorText(e));
      reload(); // состояние на сервере могло измениться (пауза, снятие, смена текста): показываем актуальное
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    setBusy(true);
    setError(null);
    try {
      const t = await api.getManualText(articleId, row.channel);
      setText(t);
      try {
        await navigator.clipboard.writeText(t.body);
        toast("Текст скопирован");
      } catch {
        toast("Скопируйте текст из поля ниже");
      }
      reload();
    } catch (e) {
      setError(manualErrorText(e));
      reload();
    } finally {
      setBusy(false);
    }
  }

  if (row.status === "published") {
    return (
      <li className="stack" style={{ gap: 4 }}>
        <div className="row" style={{ gap: 8 }}>
          <b>{name}</b>
          <Badge tone="ok">Вышла</Badge>
          <span className="small muted">{fmtDate(row.published_at)}</span>
        </div>
        {link ? <a href={link} target="_blank" rel="noopener noreferrer">{link}</a> : <span className="small muted">Ссылка не указана</span>}
      </li>
    );
  }
  if (row.status !== "pending") {
    return (
      <li className="stack" style={{ gap: 4 }}>
        <div className="row" style={{ gap: 8 }}><b>{name}</b><Badge tone="warn">Нужно внимание</Badge></div>
        <p className="small muted">Публикация не прошла или ждет проверки. {withContact("Ручная публикация тут не включается: напишите нам, мы разберемся, чтобы не вышло два экземпляра.")}</p>
      </li>
    );
  }
  return (
    <li className="stack" style={{ gap: 8 }}>
      <div className="row" style={{ gap: 8 }}>
        <b>{name}</b>
        <Badge tone={row.mode === "manual" || (self && site) ? "accent" : undefined}>{row.mode === "manual" ? "Публикуете вы" : self && site ? "Ставите вы" : site && stopped ? "Ждет выпуска" : "Автоматически"}</Badge>
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {row.mode === "auto" && !site && <p className="small muted">Анонс выйдет сам после статьи на сайте.</p>}
      {row.mode === "auto" && site && (
        <>
          <p className="small muted">{self ? "Эту статью ставите на сайт вы: мы дадим готовый текст, затем укажите адрес страницы." : stopped ? "Почему статья пока не выходит сама, написано выше. При необходимости опубликуйте ее вручную: мы дадим готовый текст." : "Если блог подключен, статья выйдет сама, делать ничего не нужно. Если нет, подключите его в «Подключениях» или опубликуйте статью вручную: мы дадим готовый текст."}</p>
          {owner && !confirm && (
            <div><button className="btn" disabled={busy || !row.can_take || paused} onClick={() => setConfirm(true)}>Опубликовать вручную</button></div>
          )}
          {owner && confirm && (
            <div className="stack" style={{ gap: 8 }}>
              <p className="small">{self ? "Отметим, что статью публикуете вы, и дадим готовый текст." : "После этого автоматически статья не выйдет: ее публикуете вы сами. Вернуть ее автоматике можно, пока вы не скопировали текст."}</p>
              <div className="row">
                <button className="btn primary" disabled={busy} onClick={() => void run(() => api.takeManual(articleId, row.channel), "Статья ждет ручной публикации").then(() => setConfirm(false))}>Да, публикую сам</button>
                <button className="btn ghost" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
              </div>
            </div>
          )}
        </>
      )}
      {row.mode === "manual" && (
        <>
          <ol className="small stack" style={{ margin: 0, paddingLeft: 18, gap: 4 }}>
            <li>Нажмите «Скопировать текст» и вставьте его {site ? "на страницу вашего сайта" : `в ${name}`}. Текст ровно тот, что утвердили вы.</li>
            <li>Опубликуйте, откройте вышедшую страницу и вставьте ее адрес ниже.</li>
          </ol>
          {owner ? (
            <>
              <div className="row">
                <button className="btn" disabled={busy || !row.ready || paused} onClick={() => void copy()}>Скопировать текст</button>
                {site && row.can_release && !text && (
                  <button className="btn ghost" disabled={busy} onClick={() => void run(() => api.releaseManual(articleId, row.channel), "Статья возвращена автоматике")}>Вернуть автоматике</button>
                )}
              </div>
              {text && (
                <div className="field">
                  <label htmlFor={`mt-${row.channel}`}>{site ? `Заголовок: ${text.title}. Описание для поиска: ${(text.meta_description || "нет данных").replace(/[.\s]+$/, "")}. Текст страницы (HTML):` : "Текст для публикации:"}</label>
                  <textarea id={`mt-${row.channel}`} className="input mono" rows={8} readOnly value={text.body} onFocus={(e) => e.currentTarget.select()} />
                </div>
              )}
              <div className="field">
                <label htmlFor={`mu-${row.channel}`}>Адрес вышедшей страницы</label>
                <input id={`mu-${row.channel}`} className="input" type="url" inputMode="url" autoComplete="off" placeholder="https://" value={url} maxLength={990} onChange={(e) => setUrl(e.target.value)} />
              </div>
              <div>
                <button className="btn primary" disabled={busy || paused || url.trim().length === 0 || !row.ready} onClick={() => void run(() => api.markManualPublished(articleId, row.channel, url.trim()), "Отмечено: опубликовано вручную")}>
                  Опубликовано вручную
                </button>
              </div>
            </>
          ) : (
            <p className="small muted">Копирует текст и отмечает публикацию только владелец кабинета.</p>
          )}
        </>
      )}
      {paused && <p className="small muted">Публикации на паузе: текст не выдается и отметка не принимается, пока пауза не снята.</p>}
      {!paused && row.reason && row.reason !== "paused" && !row.ready && !row.can_take && (
        <p className="small muted">{manualReasonText(row.reason)}</p>
      )}
    </li>
  );
}

/** Ручная публикация статьи и ее состояние по сайту и ручным каналам (Issue #317). Условия проверяет сервер, кнопки лишь удобство. */
export function ManualPublishing({ articleId, stopped = false, onPublished }: { articleId: string; stopped?: boolean; onPublished?: () => void }) {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me);
  // Раздел своего сайта: туда мы не публикуем сами (решения 768, 809), поэтому «автоматически» не пишем (Issue #811).
  const self = Boolean(me.site && me.site.blog_place === "path" && !me.site.tilda_connected && publishKind(me.site.engine, me.site.blog_place, me.site.repo_kept) === "blog");
  const [state, setState] = useState<ManualState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((n) => n + 1), []);
  const published = useRef(onPublished);
  published.current = onPublished;

  const wasPublished = useRef<boolean | null>(null); // null: состояние еще не загружалось

  useEffect(() => {
    let alive = true;
    api.getManualState(articleId).then(
      (s) => {
        if (!alive) return;
        const now = s.rows.some((r) => r.status === "published");
        const notify = wasPublished.current === false && now; // статья вышла после загрузки карточки: обновить ее статус
        wasPublished.current = now;
        setState(s);
        if (notify) published.current?.();
      },
      (e) => alive && setError(manualErrorText(e)),
    );
    return () => {
      alive = false;
    };
  }, [api, articleId, tick]);

  if (error) return <section className="card"><Banner kind="crit">{error}</Banner></section>;
  if (!state || state.rows.length === 0) return null;
  return (
    <section className="card stack" aria-labelledby="man-h">
      <h2 id="man-h">Публикация статьи</h2>
      {state.paused && <Banner kind="warn">Публикации клиента на паузе. Пока пауза не снята, текст не выдается и публикация не отмечается.</Banner>}
      <ul className="stack" style={{ listStyle: "none", margin: 0, padding: 0, gap: 16 }}>
        {state.rows.map((r) => <Row key={r.channel} articleId={articleId} row={r} paused={state.paused} owner={owner} self={self} stopped={stopped} reload={reload} />)}
      </ul>
      <p className="hint">Мы показываем только факт выхода и ссылку. Позиции в поиске и рост трафика не обещаем.</p>
    </section>
  );
}
