import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { LeadGoalsList } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { leadGoalsErrorText } from "../errors";
import { isOwner } from "../roles";
import { Badge, Banner, toast } from "../ui/kit";

/** Почему числа заявок нет: сервер смотрел цели счетчика или человек сам их снял. */
const WHY_EMPTY: Record<string, string> = {
  declined: "Цели сняты вручную, поэтому число заявок не показываем.",
  no_goals: "В счетчике Метрики нет целей, поэтому число заявок не показываем. Если это разрешено в «Настройке сайта», создадим их сами при ближайшем сборе данных: «отправка формы» и «переход в мессенджер». Цель, которую добавите вы, тоже возьмем сами.",
  unclear: "В счетчике Метрики есть цели, но взять их в заявки сами мы не смогли: по ним нельзя однозначно сказать, что человек обратился, или подходящих больше 19. Если нужная цель есть, отметьте ее вручную.",
};

/**
 * Заявки на сайте: какие цели Метрики считать заявками (Issue #603). Пока ничего не отмечено, кабинет пишет «цели заявок не
 * выбраны», а не сумму всех целей и не ноль. Человек целей не выбирал: однозначные берет сервер, здесь это сказано
 * (Issue #2005). Список целей запрашивается у Яндекса по кнопке, не при открытии страницы.
 * Меняет выбор только владелец; смена счетчика в «Подключениях» сбрасывает выбор.
 */
export function LeadGoalsCard() {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const owner = isOwner(me);
  const site = me.site;
  const saved = site?.lead_goal_ids ?? [];
  const auto = saved.length > 0 && site?.lead_goals_state === "auto";
  const [list, setList] = useState<LeadGoalsList | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Пустой список это отказ: сервер цели сам больше не возьмет. Без прежнего выбора снимать нечего (Issue #2086). Выбор
  // смотрим только в прочитанном списке: после открытия страницы сервер мог взять цели, а смена счетчика сбросить их.
  // Цели сервера пропали из счетчика: он возьмет новые сам, снимать нечего (Issue #2162).
  const hadChoice = list !== null && (list.goals.some((g) => g.chosen) || (list.missing.length > 0 && !list.auto));

  if (!site || !site.metrika_counter_id) {
    // карточку не прячем: иначе непонятно, где выбираются цели и чего не хватает
    return (
      <section className="card stack" aria-labelledby="lead-h">
        <div className="panel-title">
          <h2 id="lead-h">Заявки на сайте</h2>
          <Badge>Цели не выбраны</Badge>
        </div>
        <p className="small">
          {owner ? (
            <>Цели заявок выбирают, когда у сайта есть счетчик Метрики. Как он настраивается, видно в разделе <Link to="/connect">«Подключения»</Link>.</>
          ) : (
            <>Счетчик Метрики еще не выбран. Счетчик и цели заявок выбирает владелец клиента.</>
          )}
        </p>
      </section>
    );
  }

  async function open() {
    setBusy(true);
    setError(null);
    try {
      const got = await api.listLeadGoals();
      setList(got);
      setPicked(new Set(got.goals.filter((g) => g.chosen).map((g) => g.id)));
    } catch (e) {
      setError(leadGoalsErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function save(counterId: string, ids: string[]) {
    setBusy(true);
    setError(null);
    try {
      await api.chooseLeadGoals(counterId, ids);
      await refresh();
      setList(null);
      toast(ids.length ? "Цели заявок сохранены. Число заявок появится после ближайшего сбора данных" : "Выбор целей снят");
    } catch (e) {
      setError(leadGoalsErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  function toggle(id: string, max: number) {
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else if (next.size < max) next.add(id);
      return next;
    });
  }

  return (
    <section className="card stack" aria-labelledby="lead-h">
      <div className="panel-title">
        <h2 id="lead-h">Заявки на сайте</h2>
        <Badge tone={saved.length ? "ok" : undefined}>{auto ? `Выбрано автоматически: ${saved.length}` : saved.length ? `Целей отмечено: ${saved.length}` : "Цели не выбраны"}</Badge>
      </div>
      <p className="small muted">
        Заявка: человек обратился к вам. Обычно это цели «отправка формы», «переход в мессенджер», «звонок», «оформление заказа». Клик по номеру, прокрутку и просмотр страниц не отмечайте.
      </p>
      <p className="small muted">Одно действие отмечайте одной целью, иначе заявка посчитается дважды.</p>
      {auto && !list && <p className="small">Эти цели мы взяли сами: они однозначно говорят об обращении. Сохраните свой выбор, и мы его больше не меняем.</p>}
      {saved.length === 0 && !list && <p className="small">{WHY_EMPTY[site.lead_goals_state ?? ""] ?? "Пока цели не выбраны, число заявок не показываем."} Статьям это не мешает.</p>}
      {error && <Banner kind="crit">{error}</Banner>}
      {!owner && <Banner kind="info">Цели заявок выбирает только владелец клиента.</Banner>}
      {owner && !list && (
        <div className="row">
          <button className="btn" onClick={() => void open()} disabled={busy}>
            {busy ? "Читаем цели в Метрике…" : saved.length ? "Изменить цели" : "Выбрать цели"}
          </button>
        </div>
      )}
      {owner && list && (
        <div className="stack">
          {list.goals.length === 0 && <p className="small">В счетчике {list.counter_id} нет целей. Если это разрешено в «Настройке сайта», создадим их сами при ближайшем сборе данных.</p>}
          {list.missing.length > 0 && (
            <Banner kind="warn">
              Цели с номерами {list.missing.join(", ")} в счетчике больше нет: заявки по ним не считаются. {list.auto ? "Подходящие цели, если они есть в счетчике, возьмем сами при ближайшем сборе данных, сохранять ничего не нужно." : "Сохраните выбор заново."}
            </Banner>
          )}
          {list.goals.length > 0 && (
            <fieldset className="stack" style={{ border: 0, padding: 0, margin: 0 }}>
              <legend className="small muted">Отметьте цели, которые считаются заявкой (не больше {list.max})</legend>
              {list.goals.map((g) => (
                <label key={g.id} className="row small">
                  <input type="checkbox" checked={picked.has(g.id)} onChange={() => toggle(g.id, list.max)} disabled={busy} />
                  <span>
                    {g.name || `Цель ${g.id}`} <span className="faint">(номер {g.id}{g.type ? `, тип: ${g.type}` : ""})</span>
                  </span>
                </label>
              ))}
            </fieldset>
          )}
          {!hadChoice && !picked.size && list.goals.length > 0 && <p className="small muted">Чтобы сохранить, отметьте хотя бы одну цель.</p>}
          <div className="row">
            {(hadChoice || list.goals.length > 0) && (
              <button className="btn primary" onClick={() => void save(list.counter_id, [...picked])} disabled={busy || (!picked.size && !hadChoice)}>
                {busy ? "Сохраняем…" : !picked.size && hadChoice ? "Снять выбор" : "Сохранить выбор"}
              </button>
            )}
            <button className="btn ghost" onClick={() => setList(null)} disabled={busy}>
              Отмена
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
