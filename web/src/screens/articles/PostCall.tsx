import { useId, useState } from "react";
import { useApi } from "../../api/context";
import type { Announcement, ArticleDetail } from "../../api/types";
import { Banner } from "../../ui/kit";
import { CHANNEL } from "../PublishingCard";

const SAMPLE: Record<string, string> = {
  tg: "Вопросы можно задать в боте @имя_бота",
  vk: "Вопросы можно задать в группе: vk.com/имя_группы",
  threads: "Ответим в Telegram: t.me/имя_бота",
};

/** Почему призыв не принят: что исправить. Правила проверяет сервер (publishing/post_calls.py). */
export const CALL_ERROR: Record<string, string> = {
  call_empty: "Напишите призыв словами.",
  call_long: "Призыв длиннее 200 знаков. Сократите его.",
  call_symbols: "Уберите скобки, звездочки и другие служебные знаки: призыв пишут обычным текстом.",
  call_contact: "Телефон и почту в пост не ставим. Оставьте ссылку на бота, группу или свой сайт.",
  call_personal: "Имя с фамилией, телефон, почту и адрес в призыв не ставим. Оставьте ссылку на бота, группу или свой сайт.",
  call_mention: "Имя через @ работает только в Telegram. Напишите ссылкой, например t.me/имя_бота.",
  call_links: "Оставьте одну ссылку.",
  call_link: "Эта ссылка не подходит. Можно ссылку на Telegram, ВКонтакте, MAX, Одноклассники, Дзен или ваш сайт.",
  call_sale: "Скидки, цены, «купите» и «закажите» делают пост рекламой, а ее нужно маркировать. Напишите мягче: «Вопросы можно задать в боте».",
  call_pitch: "В этой сети пишем без рекламы услуг. Напишите мягче: «Вопросы можно задать в боте».",
  call_no_room: "В этот пост призыв не помещается. Сократите его или поставьте во все следующие посты.",
};

/** Призыв клиента в конце поста, который еще не вышел: добавить, изменить, убрать, у одного поста или у всех в этой сети. */
export function PostCall({ article, a, busy, act }: {
  article: ArticleDetail; a: Announcement; busy: boolean;
  act: (run: () => Promise<ArticleDetail>, done: string) => Promise<boolean>;
}) {
  const api = useApi();
  const id = useId();
  const [text, setText] = useState<string | null>(null);
  const [every, setEvery] = useState(false);
  const call = a.call;
  if (!call) return null;
  const name = CHANNEL[a.channel] ?? a.channel;
  const planned = a.state === "planned";
  const save = (value: string, all: boolean, done: string) => act(() => api.setAnnouncementCall(article.id, a.channel, { text: value, every: all }), done);
  if (planned && text !== null) {
    return (
      <form className="stack" onSubmit={(e) => { e.preventDefault(); void save(text, every, "Призыв сохранен").then((ok) => { if (ok) setText(null); }); }}>
        <div className="field">
          <label htmlFor={id}>Призыв в конце поста</label>
          <textarea id={id} className="input" rows={2} maxLength={200} value={text} placeholder={SAMPLE[a.channel]} aria-describedby={`${id}-hint`} onChange={(e) => setText(e.target.value)} />
          <span id={`${id}-hint`} className="small muted">Одна ссылка: бот, группа или ваш сайт. Без скидок, цен и телефонов.</span>
        </div>
        <label><input type="checkbox" checked={every} disabled={busy} onChange={(e) => setEvery(e.target.checked)} /> Ставить во все посты {name}, кроме тех, где вы написали свой</label>
        <div className="row">
          <button className="btn primary" disabled={busy || !text.trim()}>Сохранить призыв</button>
          <button type="button" className="btn ghost" disabled={busy} onClick={() => setText(null)}>Отмена</button>
        </div>
      </form>
    );
  }
  return (
    <>
      {planned && !call.fits && <Banner kind="warn">Призыв «{call.text}» в этот пост не поместился, пост выйдет без него.</Banner>}
      {call.common && call.common !== call.text && <p className="small muted">Призыв для всех постов: «{call.common}»</p>}
      <div className="row">
        {planned && <button type="button" className="btn" disabled={busy} onClick={() => { setEvery(!!call.text && call.text === call.common); setText(call.text || call.last); }}>{call.text ? "Изменить призыв" : "Добавить призыв"}</button>}
        {planned && call.text && <button type="button" className="btn ghost" disabled={busy} onClick={() => void save("", false, "В этом посте призыва не будет")}>Убрать из этого поста</button>}
        {call.common && <button type="button" className="btn ghost" disabled={busy} onClick={() => void save("", true, "Больше не ставим во все посты")}>Не ставить во все посты</button>}
      </div>
    </>
  );
}
