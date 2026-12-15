import { Link } from "react-router-dom";
import { SITE_URL } from "../brand";
import type { PublishedResultItem, PublishedResults } from "../api/types";
import { fmtDate, plural } from "../ui/kit";
import { googleHadImpressions, latestFetch, SPAN_LABEL, SPAN_ORDER, updatesDuring, windowText } from "./results";

const PLATFORM = { google: "Google", yandex: "Яндекс" } as const;
const range = (from: string, to: string) => (from === to ? fmtDate(from) : `${fmtDate(from)} – ${fmtDate(to)}`);

const DAY = 86_400_000;
/** День, с которого числа показываются: день выхода плюс минимальный срок. */
const shownFrom = (publishedOn: string, minAge: number) => new Date(Date.parse(publishedOn) + minAge * DAY).toISOString();

function IndexLine({ item, google }: { item: PublishedResultItem; google: PublishedResults["google"] }) {
  const y = item.indexing;
  const yandex =
    y.state === "in_search" ? `в поиске (проверено ${fmtDate(y.checked_at)})`
    : y.state === "not_in_search" ? `в поиске не найдена (проверено ${fmtDate(y.checked_at)})${item.too_early ? "; у новой страницы первые дни это обычно" : ""}`
    : "нет данных о странице в поиске";
  const hidden = Object.values(item.windows).some((w) => w.status === "support_hidden");
  const g = hidden ? "скрыто в режиме поддержки" : googleHadImpressions(item) ? "страница получала показы" : google === "ok" ? "показов по странице пока нет данных" : "нет данных";
  return (
    <div className="small" style={{ display: "grid", gap: 2 }}>
      <div><strong>Яндекс:</strong> {yandex}</div>
      <div><strong>Google:</strong> {g}</div>
    </div>
  );
}

/** Результаты одной вышедшей статьи (Issue #453): индексация, показы и клики до и после выхода. Наблюдение, не вывод. */
export default function ArticleResults({ item, google, minAge }: { item: PublishedResultItem | undefined; google: PublishedResults["google"]; minAge: number }) {
  if (!item) return <div className="small muted">Результатов пока нет: страница появится здесь, когда сборщик обработает вышедшую статью.</div>;
  const fetched = latestFetch(item);
  const { shown, more } = item.too_early ? { shown: [], more: 0 } : updatesDuring(item);
  return (
    <section aria-label="Результаты статьи" className="stack" style={{ gap: 6, marginTop: 8, paddingTop: 8, borderTop: "1px solid var(--line, #e5e5e5)", width: "100%" }}>
      <div className="small" style={{ fontWeight: 600 }}>Результаты</div>
      <IndexLine item={item} google={google} />
      {item.too_early ? (
        <div className="small">
          Рано судить: с выхода прошло {plural(item.age_days, "день", "дня", "дней")}. Числа покажем через {plural(minAge, "день", "дня", "дней")} после выхода, с {fmtDate(shownFrom(item.published_on, minAge))}.
        </div>
      ) : (
        <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "grid", gap: 6 }} aria-label="Показы и клики по периодам">
          {SPAN_ORDER.map((span) => {
            const w = item.windows[span];
            return (
              <li key={span} className="small" style={{ display: "flex", flexWrap: "wrap", gap: "2px 12px" }}>
                <span style={{ minWidth: 190 }}><strong>{SPAN_LABEL[span]}</strong> <span className="muted">({range(w.from, w.to)})</span></span>
                <span style={{ overflowWrap: "anywhere" }}>{windowText(w, fmtDate)}</span>
              </li>
            );
          })}
        </ul>
      )}
      <div className="small muted">
        Источник чисел: Google Search Console{fetched ? `, получено ${fmtDate(fetched)}` : ""}. Яндекс не отдает показы и клики по странице, по Яндексу только состояние в поиске.
      </div>
      <div className="small muted">
        Это наблюдение, а не вывод о причине: на числа влияют спрос, сезон, обновления поиска и изменения сайта.
      </div>
      {shown.length > 0 && (
        <div className="small">
          <div>За эти периоды вышли обновления поиска:</div>
          <ul style={{ margin: "2px 0 0", paddingLeft: 18 }}>
            {shown.map((u) => (
              <li key={u.id}>{PLATFORM[u.platform]}, {range(u.from, u.to)}: {u.title}</li>
            ))}
          </ul>
          {more > 0 && <div className="muted">И еще {more} в справочнике.</div>}
          <a href={`${SITE_URL}/obnovleniya/`} target="_blank" rel="noopener noreferrer">Справочник обновлений</a>
        </div>
      )}
      {google === "not_connected" && <div className="small">Чтобы видеть показы и клики, <Link to="/connect">подключите Google Search Console</Link>.</div>}
    </section>
  );
}
