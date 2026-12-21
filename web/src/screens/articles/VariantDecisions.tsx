import { useState, type ReactNode } from "react";
import { useApi } from "../../api/context";
import { ApiRequestError, type ArticleDetail, type ArticleVariant } from "../../api/types";
import { useMe } from "../../auth/session";
import { errorText } from "../../errors";
import { isOwner } from "../../roles";
import { Badge, Banner, toast } from "../../ui/kit";
import { CHANNEL } from "../PublishingCard";

/** Анонсы читаются отдельно. Решение всегда относится к показанным версиям статьи и анонса. */
export function VariantDecisions({ article, held, articleContent, onDone, onRefresh }: {
  article: ArticleDetail;
  held: boolean;
  articleContent: ReactNode;
  onDone: (article: ArticleDetail) => void;
  onRefresh: (message: string) => void;
}) {
  const variants = article.variants ?? [];
  const [channel, setChannel] = useState<string | null>(null);
  const selected = variants.find((v) => v.channel === channel);
  if (!variants.length) return <>{articleContent}</>;
  return (
    <>
      <div className="row" role="group" aria-label="Текст для согласования" style={{ marginBottom: 12 }}>
        <button type="button" className="btn" aria-pressed={!selected} onClick={() => setChannel(null)}>Статья</button>
        {variants.map((v) => <button type="button" className="btn" key={v.channel} aria-pressed={selected?.channel === v.channel} onClick={() => setChannel(v.channel)}>{CHANNEL[v.channel] ?? v.channel}</button>)}
      </div>
      {selected
        ? <VariantDecision key={selected.channel + selected.content_sha256} article={article} variant={selected} held={held} onDone={onDone} onRefresh={(message) => { setChannel(null); onRefresh(message); }} onDeclined={() => setChannel(null)} />
        : articleContent}
    </>
  );
}

function VariantDecision({ article, variant, held, onDone, onRefresh, onDeclined }: {
  article: ArticleDetail;
  variant: ArticleVariant;
  held: boolean;
  onDone: (article: ArticleDetail) => void;
  onRefresh: (message: string) => void;
  onDeclined: () => void;
}) {
  const api = useApi();
  const me = useMe();
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const owner = isOwner(me) && !me.support;
  const name = CHANNEL[variant.channel] ?? variant.channel;
  const status: Record<string, string> = {
    pending: variant.approved ? "Ожидает публикации" : "На согласовании", publishing: "Отправка началась", published: "Опубликован",
    unknown: "Нужна сверка", failed: "Ошибка публикации",
  };

  async function send(decision: "approve" | "decline") {
    setBusy(true);
    setError(null);
    try {
      const next = await api.decideArticleVariant(article.id, variant.channel, {
        decision, content_sha256: variant.content_sha256, article_sha256: article.content_sha256,
      });
      toast(decision === "approve" ? "Анонс утвержден" : "Анонс исключен");
      if (decision === "decline") onDeclined();
      setConfirm(false);
      onDone(next);
    } catch (e) {
      if (e instanceof ApiRequestError && e.status === 409) {
        onRefresh("Состояние статьи или анонса изменилось. Мы обновили данные. Проверьте актуальную версию перед решением.");
      } else if (e instanceof ApiRequestError && e.code === "owner_only") {
        setError("Решение принимает только владелец кабинета.");
      } else setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-label={`Анонс: ${name}`}>
      <h2>{name}</h2>
      <p style={{ whiteSpace: "pre-wrap" }}>{variant.body.replaceAll("{{article_url}}", "ссылка на статью")}</p>
      <p className="small muted">{variant.mode === "manual" ? "Режим площадки: ручной. Доступность публикации зависит от подключения." : "Режим площадки: автоматический. Выпуск зависит от активного подключения и условий публикации."}</p>
      <p className="small muted">{status[variant.status] ?? "Состояние публикации уточняется"}</p>
      {variant.approved && <div><Badge tone="ok">Анонс утвержден</Badge></div>}
      {error && <Banner kind="crit">{error}</Banner>}
      {held ? <p className="hint">Согласование сейчас недоступно.</p>
        : !owner ? <p className="hint">Решение принимает только владелец кабинета.</p>
        : <>
          {!variant.can_approve && !variant.can_decline && !variant.approved && <p className="hint">Решение по анонсу сейчас недоступно.</p>}
          {!confirm && <div className="row">
            {variant.can_approve && <button type="button" className="btn primary" disabled={busy} onClick={() => void send("approve")}>Утвердить анонс</button>}
            {variant.can_decline && <button type="button" className="btn danger" disabled={busy} onClick={() => setConfirm(true)}>Не публиковать в этом канале</button>}
          </div>}
          {confirm && <div className="stack">
            <p>Исключение анонса необратимо. Статья и другие каналы останутся без изменений.</p>
            <div className="row">
              <button type="button" className="btn danger" disabled={busy} onClick={() => void send("decline")}>Подтвердить отказ</button>
              <button type="button" className="btn ghost" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
            </div>
          </div>}
        </>}
    </section>
  );
}
