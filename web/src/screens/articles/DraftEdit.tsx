import { useId, useState } from "react";
import { useApi } from "../../api/context";
import { ApiRequestError, type ArticleDetail, type PostDraft } from "../../api/types";
import { errorText } from "../../errors";
import { Banner, toast } from "../../ui/kit";
import { CALL_ERROR } from "./PostCall";

/** Готовые просьбы: подставляются в поле, клиент их дописывает. */
export const QUICK: { name: string; ask: string }[] = [
  { name: "Короче", ask: "Сделайте короче, оставьте только главное" },
  { name: "Проще", ask: "Напишите проще, без технических слов" },
  { name: "Пригласить в бота", ask: "В конце пригласите написать нам в бота @" },
];
const SITE_QUICK = [...QUICK.slice(0, 2), { name: "Добавить пример", ask: "Добавьте пример из нашей работы: " }];

/** Почему переделать не вышло и что сделать. Правила держит сервер (publishing/rewrite.py). */
export const DRAFT_ERROR: Record<string, string> = {
  ask_empty: "Напишите словами, что изменить.",
  ask_long: "Просьба длиннее 600 знаков. Сократите ее.",
  ask_symbols: "В просьбе есть служебные знаки. Напишите ее обычным текстом.",
  ask_personal: "Не получилось спрятать личные данные из просьбы. Уберите имена, телефоны и почту.",
  rewrite_private: "В черновике есть личные данные, которые не получилось спрятать. Текст никуда не отправили. Напишите нам.",
  rewrite_busy: "Предыдущая просьба еще выполняется. Подождите минуту.",
  rewrite_queue: "Сейчас много просьб сразу. Повторите через минуту.",
  rewrite_limit: "Просьбы на этот месяц закончились. Новые появятся первого числа.",
  rewrite_off: "Сейчас переделать текст нельзя. Попробуйте позже или напишите нам.",
  rewrite_access: "Сейчас переделать текст нельзя. Попробуйте позже или напишите нам.",
  rewrite_refused: "Сейчас переделать текст нельзя. Попробуйте позже или напишите нам.",
  rewrite_ad: "С такой просьбой пост станет рекламой, а ее нужно маркировать. Попросите без скидок, призывов купить и похвалы себе.",
  rewrite_price: "Цены и суммы в посты не ставим: они быстро устаревают. Попросите без них.",
  rewrite_number: "В новом тексте появились числа, которых нет в статье. Напишите просьбу точнее или назовите число сами.",
  rewrite_promise: "В посте нельзя обещать результат. Измените просьбу.",
  rewrite_banned: "В новом тексте есть слово, которое вы запретили в анкете. Измените просьбу.",
  rewrite_personal: "В новом тексте появились личные данные. Измените просьбу.",
  rewrite_length: "Текст не подошел по длине для этой сети. Попросите короче.",
  rewrite_changed: "Пока мы переписывали, текст обновился. Посмотрите его и повторите просьбу.",
  stale_version: "Текст уже другой. Обновите страницу и посмотрите его еще раз.",
};
export const DRAFT_FAILED = "Переделать не получилось, прежний текст на месте. Попробуйте еще раз или напишите просьбу иначе.";
/** То же для статьи на сайте: правила другие (publishing/rewrite_site.py). */
export const SITE_ERROR: Record<string, string> = {
  rewrite_private: "В статье есть личные данные, которые не получилось спрятать. Текст никуда не отправили. Напишите нам.",
  rewrite_ad: "В новом тексте появилась похвала себе вроде «лучшие» или «номер один»: ее нужно доказывать. Попросите без нее.",
  rewrite_price: "В новом тексте появилась цена, которой не было в статье. Попросите без нее.",
  rewrite_promise: "В статье нельзя обещать результат. Измените просьбу.",
  rewrite_length: "Текст вышел слишком коротким или слишком длинным. Попросите изменить меньше.",
  rewrite_long: "Статья слишком большая, чтобы переделать ее здесь. Напишите нам, что изменить.",
  rewrite_article_link: "Ссылки и картинки в статье должны остаться прежними, новые адреса сюда не добавить. Измените просьбу или напишите нам.",
};

/** Действие с черновиком: кнопки заняты, пока идет запрос, отказ объясняется словами. words: свои слова раздела. */
export function useDraftAct(words: Record<string, string>, onDone: (a: ArticleDetail) => void, onStale: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function act(run: () => Promise<ArticleDetail>, done: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    try {
      const next = await run();
      toast(done);
      onDone(next);
      return true;
    } catch (e) {
      const code = e instanceof ApiRequestError ? e.code : null;
      if (code === "not_decidable" || code === "not_repostable") onStale();
      else setError((code && (words[code] ?? CALL_ERROR[code] ?? DRAFT_ERROR[code] ?? (code.startsWith("rewrite_") ? DRAFT_FAILED : undefined))) || errorText(e));
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, act };
}

/** Черновик одного канала: попросить изменить, вернуть прежнюю версию, утвердить. Не трогали: пост выходит сам.
 * Статью на сайте (channel site) утверждает блок «Ваше решение», auto: она выйдет без человека. */
export function DraftEdit({ articleId, channel, d, auto = true, busy, act }: {
  articleId: string; channel: string; d: PostDraft; auto?: boolean; busy: boolean;
  act: (run: () => Promise<ArticleDetail>, done: string) => Promise<boolean>;
}) {
  const api = useApi();
  const id = useId();
  const [ask, setAsk] = useState("");
  const [writing, setWriting] = useState(false);
  const site = channel === "site";
  const it = site ? "статья" : "пост";
  const at = d.versions.findIndex((v) => v.current);
  const shown = d.versions[at];
  const wait = writing || d.busy;
  const go = (step: number) => void act(() => api.setDraftVersion(articleId, channel, d.versions[at + step].id), "Показываем другую версию");
  async function send() {
    setWriting(true);
    const ok = await act(() => api.rewriteDraft(articleId, channel, ask.trim()), "Готово, посмотрите новый текст");
    setWriting(false);
    if (ok) setAsk("");
  }
  return (
    <div className="stack" data-draft={channel}>
      {d.versions.length > 1 && at >= 0 && (
        <div className="row">
          <button type="button" className="btn sm" disabled={busy || at === 0} aria-label="Прежняя версия" onClick={() => go(-1)}>←</button>
          <span className="small">Версия {at + 1} из {d.versions.length}</span>
          <button type="button" className="btn sm" disabled={busy || at === d.versions.length - 1} aria-label="Следующая версия" onClick={() => go(1)}>→</button>
        </div>
      )}
      {shown?.ask && <p className="small muted" style={{ overflowWrap: "anywhere" }}>Просьба: «{shown.ask}»</p>}
      {shown?.note && <Banner kind="warn">Приглашение в пост не добавили. {CALL_ERROR[shown.note] ?? "Добавьте его кнопкой «Добавить призыв»."}</Banner>}
      {d.edited && !d.approved && (
        <Banner kind="warn">
          <div className="stack">
            <span>{site ? "Статью меняли. Без «Утвердить» она не выйдет." : "Этот пост меняли. Без «Утвердить» он не выйдет."}</span>
            {!site && <div className="row"><button type="button" className="btn primary" disabled={busy || wait || !d.sha} onClick={() => void act(() => api.approveDraft(articleId, channel, { sha: d.sha ?? "", on: true }), "Утверждено")}>Утвердить</button></div>}
          </div>
        </Banner>
      )}
      {d.approved && (
        <div className="row">
          <span>{site ? `Статья утверждена${auto ? " и выйдет сама" : ""}` : `Текст утвержден${auto ? ", пост выйдет сам" : ""}`}.</span>
          {!site && <button type="button" className="btn ghost" disabled={busy} onClick={() => void act(() => api.approveDraft(articleId, channel, { sha: d.sha ?? "", on: false }), "Пост подождет вас")}>Отменить</button>}
        </div>
      )}
      {!d.edited && d.can_rewrite && auto && <p className="small muted">Если все нравится, ничего делать не нужно: {it} выйдет {site ? "сама" : "сам"}.</p>}
      {d.can_rewrite && (d.left === 0 ? <p className="small muted">{DRAFT_ERROR.rewrite_limit}</p> : (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void send(); }}>
          <div className="field">
            <label htmlFor={id}>Что изменить в тексте</label>
            <textarea id={id} className="input" rows={3} maxLength={600} value={ask} disabled={wait} placeholder="Например: сделайте проще и добавьте пример" aria-describedby={`${id}-hint`} onChange={(e) => setAsk(e.target.value)} />
            <span id={`${id}-hint`} className="small muted">Текст перепишет зарубежная нейросеть. Имена, телефоны и почту мы прячем за метками, но лучше их не писать. Осталось просьб в этом месяце: {d.left}</span>
          </div>
          <div className="row">
            {(site ? SITE_QUICK : QUICK).map((q) => <button key={q.name} type="button" className="btn sm" disabled={wait} onClick={() => setAsk(q.ask)}>{q.name}</button>)}
          </div>
          <div className="row">
            <button className="btn primary" disabled={busy || wait || !ask.trim()}>{wait ? "Переписываем…" : "Переделать текст"}</button>
            {wait && <span className="small muted" role="status">Обычно это до минуты, иногда несколько минут.{d.busy && !writing ? " Обновите страницу чуть позже." : ""}</span>}
          </div>
        </form>
      ))}
    </div>
  );
}
