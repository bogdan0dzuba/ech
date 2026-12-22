import { useApi } from "../api/context";
import type {
  ArticleCard,
  CardSearch,
  CardSearchSide,
  CardStatus,
} from "../api/articleOpportunities";
import {
  Badge,
  Banner,
  ErrorState,
  LoadingBlock,
  PageHead,
  type Tone,
  useAsync,
} from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";

const TONE: Record<CardStatus, Tone | undefined> = {
  recommendation: "accent",
  technical: "warn",
  keep: "ok",
  observe: undefined,
  no_data: undefined,
  out_of_scope: undefined,
};
const SYSTEM: Record<string, string> = { yandex: "Яндекс", google: "Google" };
// подписи чисел основания; неизвестное поле показывается под своим именем, без пересчета
const BASIS_LABEL: Record<string, string> = {
  gap_clicks: "разрыв в кликах",
  gap_conservative: "разрыв за вычетом неопределенности",
  clicks_before: "клики раньше",
  clicks_after: "клики сейчас",
  pct: "изменение кликов, %",
  rest_clicks_before: "клики остального сайта раньше",
  rest_clicks_after: "клики остального сайта сейчас",
  rest_pct: "изменение кликов остального сайта, %",
  views: "просмотры материала",
  read_of_views: "дочтения от просмотров, %",
  entries_from_search: "входы из поиска",
  goal_visits: "визиты с целью",
  updates: "обновления поиска",
};
const NO_DATA = "нет данных";

const n = (v: number | null | undefined, suffix = ""): string =>
  v === null || v === undefined
    ? NO_DATA
    : `${v.toLocaleString("ru-RU")}${suffix}`;

function sideText(s: CardSearchSide | null): string {
  if (!s) return NO_DATA;
  return `${s.from} — ${s.to}: показы ${n(s.impressions)}, клики ${n(s.clicks)}, доля кликов ${n(s.ctr, "%")}, позиция ${n(s.position)}`;
}

function SearchLine({ s }: { s: CardSearch }) {
  const name = SYSTEM[s.system] ?? s.system;
  const label = s.state === "error" ? "ошибка измерения" : NO_DATA;
  if (s.state !== "ok" && !s.before && !s.after)
    return (
      <li>{`${name}: ${label}${s.reason_text ? ` (${s.reason_text})` : ""}`}</li>
    );
  return (
    <li>
      {name}
      {s.state !== "ok" && s.reason_text ? ` (${label}: ${s.reason_text})` : ""}
      <br />
      <span className="small">раньше {sideText(s.before)}</span>
      <br />
      <span className="small">сейчас {sideText(s.after)}</span>
    </li>
  );
}

function basisValue(v: unknown): string {
  if (v === null || v === undefined) return NO_DATA;
  if (Array.isArray(v)) return v.map(String).join(", ");
  if (typeof v === "number") return v.toLocaleString("ru-RU");
  if (typeof v === "object") return "";
  return String(v);
}

/** Карточка редактора одной статьи: решение, основание, конкурирующее объяснение и числа по отдельности. */
export function EditorCard({
  card,
  title,
}: {
  card: ArticleCard;
  title: string;
}) {
  const sig = card.signals;
  return (
    <section
      className="card stack"
      data-testid={`article-card-${card.subject}`}
    >
      <h3>
        {title} <Badge tone={TONE[card.status]}>{card.status_text}</Badge>
      </h3>
      {card.situation_text && (
        <p className="small muted">Ситуация: {card.situation_text}</p>
      )}
      {card.action && (
        <p>
          <b>Правка:</b> {card.action.text}.
        </p>
      )}
      {card.reason && (
        <p>
          <b>Почему:</b> {card.reason.text}.
        </p>
      )}
      {card.basis.length > 0 && (
        <div>
          <b>Основание</b>
          <ul className="small">
            {card.basis.map((b, i) => (
              <li key={i}>
                {typeof b.system === "string"
                  ? `${SYSTEM[b.system] ?? b.system}: `
                  : ""}
                {Object.entries(b)
                  .filter(
                    ([k, v]) =>
                      k !== "system" &&
                      k !== "kind" &&
                      (typeof v !== "object" || v === null || Array.isArray(v)),
                  )
                  .map(([k, v]) => `${BASIS_LABEL[k] ?? k} ${basisValue(v)}`)
                  .join("; ")}
              </li>
            ))}
          </ul>
        </div>
      )}
      {card.competing && (
        <p className="small">
          <b>Другое объяснение:</b> {card.competing.text}.
        </p>
      )}
      {card.unchanged.length > 0 && (
        <p className="small">Не меняется: {card.unchanged.join(", ")}.</p>
      )}
      {card.evaluate && (
        <p className="small">Когда оценивать: {card.evaluate.text}.</p>
      )}
      {card.limitations.length > 0 && (
        <p className="small muted">
          Ограничения: {card.limitations.map((l) => l.text).join("; ")}.
        </p>
      )}
      {sig && (
        <details>
          <summary>Числа по отдельности</summary>
          <div className="stack small">
            <div>
              <b>Поиск</b>
              {sig.search.length ? (
                <ul>
                  {sig.search.map((s) => (
                    <SearchLine key={s.system} s={s} />
                  ))}
                </ul>
              ) : (
                <p>{NO_DATA}</p>
              )}
            </div>
            <div>
              <b>Целевые действия</b>
              {sig.goals.state !== "ok" && sig.goals.reason_text && (
                <p className="muted">{`${sig.goals.state === "error" ? "ошибка измерения" : NO_DATA}: ${sig.goals.reason_text}`}</p>
              )}
              <ul>
                <li>Входы из поиска: {n(sig.goals.entries_from_search)}</li>
                <li>
                  Визиты с целью: {n(sig.goals.goal_visits)}
                  {sig.goals.goal_visits_per_entry !== null
                    ? ` (${n(sig.goals.goal_visits_per_entry, "%")} от входов)`
                    : ""}
                </li>
                <li>Срабатывания целей: {n(sig.goals.goal_reaches)}</li>
                <li>
                  Подтвержденные клиентом обращения: {n(sig.goals.accepted)}
                </li>
              </ul>
              {sig.goals.note && (
                <p className="muted">Важно: {sig.goals.note}.</p>
              )}
            </div>
            <div>
              <b>Чтение</b>
              {sig.reading.state !== "ok" && sig.reading.reason_text && (
                <p className="muted">{`${sig.reading.state === "error" ? "ошибка измерения" : NO_DATA}: ${sig.reading.reason_text}`}</p>
              )}
              <ul>
                <li>Просмотры материала: {n(sig.reading.views)}</li>
                <li>
                  Доскроллы: {n(sig.reading.full_scroll)} (
                  {n(sig.reading.scroll_of_views, "%")} от просмотров)
                </li>
                <li>
                  Дочтения: {n(sig.reading.full_read)} (
                  {n(sig.reading.read_of_views, "%")} от всех просмотров,{" "}
                  {n(sig.reading.read_of_scrolled, "%")} среди долиставших)
                </li>
                <li>
                  Секунд активности на просмотр:{" "}
                  {n(sig.reading.seconds_per_view)}
                </li>
              </ul>
            </div>
          </div>
        </details>
      )}
    </section>
  );
}

/** «Улучшение статей» (Issue #859): правила выбора одной правки на вымышленных примерах. Только для команды. */
export default function ArticleRules() {
  const api = useApi();
  const q = useAsync(() => api.getArticleOpportunityExamples(), [api]);
  return (
    <div className="stack">
      <PageHead
        title="Улучшение статей"
        sub="Как правила выбирают одну правку или оставляют статью как есть. Только для команды, клиент этого не видит."
      />
      {q.status === "loading" && (
        <LoadingBlock rows={3} label="Загружаем примеры" />
      )}
      {q.status === "error" && (
        <ErrorState
          title="Не удалось загрузить примеры"
          hint={aiKeyErrorText(q.error)}
          onRetry={q.retry}
        />
      )}
      {q.status === "ready" && (
        <>
          <Banner kind="admin">
            Примеры на вымышленных числах (правила версии {q.data.rules_version}
            ). Числа статей клиентов появятся после сбора входов из поиска,
            целевых визитов и чтения. Правила не переписывают и не удлиняют
            статьи: без надежных данных правки нет.
          </Banner>
          {q.data.examples.map((e) => (
            <EditorCard key={e.key} card={e.card} title={e.title} />
          ))}
        </>
      )}
    </div>
  );
}
