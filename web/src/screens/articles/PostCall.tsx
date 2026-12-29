import { useState } from "react";
import { useApi } from "../../api/context";
import type { AnnouncementCall, ArticleDetail } from "../../api/types";
import { Banner } from "../../ui/kit";
import { channelName } from "./ListTools";
import { SignatureDialog } from "./Signatures";

/** Почему подпись не принята: что исправить. Правила проверяет сервер (publishing/post_calls.py). */
export const CALL_ERROR: Record<string, string> = {
  call_empty: "Напишите подпись словами.",
  call_long: "Подпись длиннее 200 знаков. Сократите ее.",
  call_symbols: "Уберите скобки, звездочки и другие служебные знаки: подпись пишут обычным текстом.",
  call_contact: "Телефон и почту в пост не ставим. Оставьте ссылку на бота, группу или свой сайт.",
  call_personal: "Имя с фамилией, телефон, почту и адрес в подпись не ставим. Оставьте ссылку на бота, группу или свой сайт.",
  call_mention: "Имя через @ работает только в Telegram. Напишите ссылкой, например t.me/имя_бота.",
  call_links: "Оставьте одну ссылку.",
  call_link: "Эта ссылка не подходит. Можно ссылку на Telegram, ВКонтакте, MAX, Одноклассники, Дзен или ваш сайт.",
  call_deal: "Цены, скидки, «бесплатно» и «лучший» в подпись не ставим: они устареют, а статья останется на сайте.",
  call_sale: "Скидки, цены, «купите» и «закажите» делают пост рекламой, а ее нужно маркировать по закону. Напишите мягче: «Вопросы можно задать в боте».",
  call_pitch: "В этой сети нельзя рекламировать услуги: это нарушает закон. Напишите мягче: «Вопросы можно задать в боте».",
  call_no_room: "В этот пост подпись не помещается. Сократите ее.",
  call_every: "Выберите, как часто ставить подпись.",
  template_name: "Назовите подпись: до 45 знаков.",
  template_twice: "Подпись с таким названием уже есть. Выберите ее в списке или назовите иначе.",
  template_gone: "Этой подписи уже нет. Закройте окно и откройте его снова.",
  template_limit: "Сохранено 20 подписей, это предел. Удалите ненужную.",
};

/** «в каждый третий пост», у сайта и Дзена «в каждую третью статью»: как часто правило ставит подпись. */
export const EVERY: Record<number, string> = { 1: "в каждый пост", 3: "в каждый третий пост", 5: "в каждый пятый пост" };
const EVERY_PAGE: Record<number, string> = { 1: "в каждую статью", 3: "в каждую третью статью", 5: "в каждую пятую статью" };
export const isPage = (channel: string) => channel === "site" || channel === "dzen";
export const often = (channel: string) => (isPage(channel) ? EVERY_PAGE : EVERY);

/** Подпись поста или статьи, которые еще не вышли: какая уйдет и почему, поставить свою, пропустить, вернуть правило площадки. */
export function PostCall({ article, channel, call, busy, act, onSaved }: {
  article: ArticleDetail; channel: string; call: AnnouncementCall | null | undefined; busy: boolean; onSaved: () => void;
  act: (run: () => Promise<ArticleDetail>, done: string) => Promise<boolean>;
}) {
  const api = useApi();
  const [open, setOpen] = useState(false);
  if (!call || call.every === undefined) return null;
  const page = isPage(channel);
  const rule = often(channel)[call.every];
  const save = (by_rule: boolean, done: string) => void act(() => api.setAnnouncementCall(article.id, channel, { text: "", every: false, ...(by_rule ? { by_rule } : {}) }), done);
  const why = call.own ? (call.text ? `Только для ${page ? "этой статьи" : "этого поста"}` : `В ${page ? "этой статье" : "этом посте"} подпись пропущена`)
    : call.common ? (call.text ? `Ставится ${rule}` : `Здесь подписи нет: правило ставит ее ${rule}`) : "Подписи нет";
  return (
    <div className="sign" role="group" aria-label={page ? `Подпись: ${channelName(channel)}` : "Подпись"}>
      <p className="small muted"><b>Подпись</b> · {call.number ? `${page ? "статья" : "пост"} №${call.number} · ` : ""}{why}</p>
      {call.text && <p className="sign-text">{call.text}</p>}
      {!call.fits && <Banner kind="warn">Подпись в этот пост не поместилась, пост выйдет без нее. Сократите подпись или текст.</Banner>}
      <div className="row">
        <button type="button" className="btn sm" disabled={busy} onClick={() => setOpen(true)}>Настроить подпись</button>
        {call.text && !(call.own && !call.common) && <button type="button" className="btn sm ghost" disabled={busy} onClick={() => save(false, `В ${page ? "этой статье" : "этом посте"} подписи не будет`)}>Пропустить здесь</button>}
        {call.own && <button type="button" className="btn sm ghost" disabled={busy} onClick={() => save(true, call.common ? "Подпись снова по правилу" : "Подпись убрана")}>{call.common ? "Вернуть правило" : "Убрать подпись"}</button>}
      </div>
      {open && <SignatureDialog channel={channel} here={call.own ? call.text : ""} onClose={() => setOpen(false)} onSaved={onSaved}
        onHere={(text) => api.setAnnouncementCall(article.id, channel, { text, every: false })} />}
    </div>
  );
}
