import { useState } from "react";
import { useApi } from "../api/context";
import { useMe, useSession } from "../auth/session";
import { errorText } from "../errors";
import { isOwner, isSeat } from "../roles";
import { Badge, Banner, fmtDate, toast } from "../ui/kit";
import { withContact } from "../ui/contact";

/**
 * Отключение сайта владельцем проекта (решение 917, просьба владельца 18.12.2026).
 * Обратимая пауза: статьи, публикации, сбор чисел и сводки стоят, данные и подключения сохраняются, включение одной
 * кнопкой. Удаление данных это отдельная заявка ниже (DeletionCard). Решает сервер: кнопки только для подсказки.
 */
export const SITE_OFF_STOPS =
  "Новые статьи не готовятся и не публикуются, в том числе вручную, правки сайта не выполняются. Числа из Метрики, Вебмастера и Google не собираются, замеры в нейросетях стоят, сводки не приходят. Подключить репозиторий и соцсети можно будет после включения.";
export const SITE_OFF_KEEPS =
  "Данные, статьи, история чисел и подключения сервисов сохраняются. Уже вышедшие статьи остаются на сайте. Оплата от отключения не меняется.";
/** Токены на паузе не обновляются (решение 917, п. 2): после долгой паузы сервис может попросить войти заново. */
export const SITE_OFF_LONG =
  "Если пауза будет долгой (несколько месяцев), после включения Яндекс или Google могут попросить подключиться заново: кабинет подскажет.";

const SITE_OFF_ERRORS: Record<string, string> = {
  no_site: "В проекте нет сайта: отключать нечего.",
  already_off: "Сайт уже отключен. Обновите страницу.",
  not_off: "Сайт уже включен. Обновите страницу.",
  owner_only: "Отключить и включить сайт может только владелец проекта.",
};

export function siteOffErrorText(e: unknown): string {
  const code = (e as { code?: unknown })?.code;
  return typeof code === "string" && SITE_OFF_ERRORS[code] ? SITE_OFF_ERRORS[code] : errorText(e);
}

/** Действие «включить» общее для карточки и плашки: после ответа сервера перечитываем профиль, плашка исчезает. */
function useSiteOffAction() {
  const api = useApi();
  const { refreshQuiet } = useSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(off: boolean) {
    setBusy(true);
    setError(null);
    try {
      await (off ? api.turnSiteOff() : api.turnSiteOn());
      await refreshQuiet();
      toast(off ? "Сайт отключен" : "Сайт включен, работа продолжится");
      return true;
    } catch (e) {
      setError(siteOffErrorText(e));
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

/** Карточка в «Настройках»: отключить с подтверждением или включить. */
export function SiteOffCard() {
  const me = useMe();
  const owner = isOwner(me);
  const off = me.client.site_off ?? null;
  const { busy, error, run } = useSiteOffAction();
  const [asking, setAsking] = useState(false);
  if (!me.site && !off) return null; // сайта нет: отключать нечего
  return (
    <section className="card stack" aria-labelledby="siteoff-h">
      <div className="panel-title">
        <h2 id="siteoff-h">{off ? "Сайт отключен" : "Отключить сайт"}</h2>
        {off && <Badge tone="warn">Отключен {fmtDate(off.at)}</Badge>}
      </div>
      {off ? (
        <p className="small muted">
          Работа по сайту на паузе. {SITE_OFF_KEEPS} После включения статьи и сбор чисел продолжатся сами. {SITE_OFF_LONG}
        </p>
      ) : (
        <p className="small muted">
          Можно временно остановить работу по сайту. {SITE_OFF_STOPS} {SITE_OFF_KEEPS} Включить можно в любой момент. Удалить данные можно отдельной заявкой ниже.
        </p>
      )}
      {error && <Banner kind="crit">{error}</Banner>}
      {!owner && <p className="small muted">{withContact("Отключить и включить сайт может только владелец проекта. Попросите его или напишите нам.")}</p>}
      {owner && off && (
        <div className="row">
          <button className="btn primary" disabled={busy} onClick={() => void run(false)}>
            Включить сайт
          </button>
        </div>
      )}
      {owner && !off && !asking && (
        <div className="row">
          <button className="btn" disabled={busy} onClick={() => setAsking(true)}>
            Отключить сайт
          </button>
        </div>
      )}
      {owner && !off && asking && (
        <Banner kind="warn">
          <p>
            Отключить {me.site?.url ?? "сайт"}? {SITE_OFF_STOPS}
          </p>
          <p>{SITE_OFF_KEEPS}</p>
          <p className="small">{SITE_OFF_LONG}</p>
          <span className="row">
            <button className="btn sm danger" disabled={busy} onClick={() => void run(true).then((ok) => ok && setAsking(false))}>
              Да, отключить сайт
            </button>
            <button className="btn sm" disabled={busy} onClick={() => setAsking(false)}>
              Отмена
            </button>
          </span>
        </Banner>
      )}
    </section>
  );
}

/** Плашка на всех экранах кабинета, пока сайт отключен. */
export function SiteOffBanner() {
  const me = useMe();
  const off = me.client.site_off ?? null;
  const owner = isOwner(me);
  const { busy, error, run } = useSiteOffAction();
  if (!off) return null;
  return (
    <Banner kind="warn">
      <span data-site-off>
        Сайт отключен {fmtDate(off.at)}: статьи, публикации, сбор чисел и сводки на паузе. Данные и подключения сохранены.{" "}
      </span>
      {owner ? (
        <button className="btn sm primary" disabled={busy} onClick={() => void run(false)}>
          Включить сайт
        </button>
      ) : (
        <span>{isSeat(me) ? "Включит работу ваш менеджер Echo AI." : "Включить может владелец проекта."}</span>
      )}
      {error && <p className="small">{withContact(error)}</p>}
    </Banner>
  );
}
