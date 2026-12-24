// Следующий шаг по доступам под «Что мы нашли» (Issue #1219): что сделать дальше по пробе сайта и состоянию подключений,
// и готовое сообщение разработчику сайта. Экран ничего не отправляет и не меняет: совет показан словами, текст копируется.
import { useState } from "react";
import { useSkipped, type ServiceId } from "../connections";
import { LEAD_LOADING, type SetupLead, type SetupLeads } from "../setupLead";
import { platformOf } from "../found";
import { accessLostText } from "../accessLink";
import type { Connection, Me, Site, SiteProbe } from "../api/types";
import { google, googleAddAdvice, googleGrants, googleOffers } from "../google";
import { WEBMASTER_RIGHTS, webmasterRights, yandex } from "../setup";
import { engineFromProbe, hostOf } from "../wizard";
import { decodeHost } from "../domain";
import { withContact } from "../ui/contact";

/** Карточку видит только владелец проекта (не владельцу и поддержке Connect отдает другой экран): клиент или сотрудник сопровождения. */
export type Viewer = "owner" | "team";

export function viewerOf(me: Me): Viewer {
  return me.platform_role === "client" ? "owner" : "team";
}

const BROKEN = ["action_required", "revoked", "error"];

/** Сохраненный сайт проекта, только если проба про него же: выбор другого сайта ничего не говорит об этом. */
function siteOf(probe: SiteProbe, me?: Me) {
  return me?.site && hostOf(me.site.url) === hostOf(probe.url) ? me.site : null;
}

function brokenText(service: "Яндексу" | "Google", c: Connection, viewer: Viewer): string {
  // Доступ по ссылке клиента заново дает он же: те же слова, что на «Подключениях».
  // Отключенное в кабинете прежняя ссылка не возвращает.
  if (c.delegated) return c.status === "revoked" ? `Доступ к ${service} по ссылке клиента отключен. Прежняя ссылка его не вернет, отправьте клиенту новую.` : accessLostText(service, true);
  const what = c.status === "revoked" ? `Доступ к ${service} отозван.` : `Доступ к ${service} перестал работать.`;
  return viewer === "team"
    ? `${what} Запросите у клиента доступы ссылкой еще раз (экран «Подключения», кнопка «Запросить доступы»). Если подключали свой аккаунт, подключите его заново там же.`
    : `${what} Подключите заново на экране «Подключения».`;
}

const needsAction = (c?: Connection) => c?.status === "action_required" || c?.status === "error";

/**
 * Выбранные ресурсы Google, на которые не выдано право: «Подключения» пишут «Подключено частично».
 * offered: только те сервисы, что сервер сейчас предлагает (повторное подключение их даст).
 */
function googleWithoutRight(me: Me, site: Site, offered: boolean): string[] {
  const g = google(me);
  if (g?.status !== "connected") return [];
  const grants = googleGrants(g);
  const offers = offered ? googleOffers(me) : { gsc: true, ga4: true };
  return [
    offers.gsc && grants.gsc === false && site.gsc_site_url ? "Search Console" : "",
    offers.ga4 && grants.ga4 === false && site.ga4_property_id ? "Google Analytics 4" : "",
  ].filter(Boolean);
}

/** Адрес еще не сохранен (или проба про другой): вход через Яндекс уже мог создать подключение, второй раз его не просим. */
function unsavedSteps(me: Me, viewer: Viewer): string[] {
  const ya = yandex(me);
  if (ya && BROKEN.includes(ya.status)) return ["Сохраните адрес сайта.", brokenText("Яндексу", ya, viewer)];
  if (ya?.status === "connected") {
    return [viewer === "team"
      // Работающее подключение другого аккаунта ссылка не заменяет (решение 1241, п. 6): просим выдать доступ, а не слать ссылку.
      ? "Сохраните адрес сайта: Яндекс уже подключен, дальше выберите счетчик и сайт в Вебмастере. Если ресурсов клиента там нет, попросите их владельца выдать доступ подключенному Яндекс ID. Ссылка работающее подключение другого аккаунта не заменит."
      : "Сохраните адрес сайта: Яндекс уже подключен, дальше выберите счетчик и сайт в Вебмастере. Если их нет в списке, возможно, они на другом аккаунте: попросите его владельца выдать доступ подключенному Яндекс ID."];
  }
  return [viewer === "team"
    ? "Сохраните адрес сайта, затем запросите доступы у клиента ссылкой: экран «Подключения», кнопка «Запросить доступы»."
    : "Сохраните адрес сайта, затем подключите Яндекс на следующих шагах."];
}

/**
 * Что осталось сделать по доступам. Пустой список: обязательных шагов нет.
 * Google и GA4 не обязательны (решения 802, 1044): без подключения Google и без ресурса GA4 шагов не появляется.
 * skipped: отложенное человеком (пометки «Подключений»), выбор этих ресурсов шагом не называем.
 * leads: счетчик и сайт ведет «Настройка сайта», тогда шаг это ее просьба, а не выбор руками (Issue #1206).
 */
export function accessSteps(probe: SiteProbe, me: Me, skipped: ReadonlySet<ServiceId> = new Set(), leads?: SetupLeads): string[] {
  const viewer = viewerOf(me);
  const site = siteOf(probe, me);
  if (!site) return unsavedSteps(me, viewer);
  const steps: string[] = [];
  const counterLead = skipped.has("metrika") ? null : leads?.metrika ?? null;
  const ya = yandex(me);
  if (ya && BROKEN.includes(ya.status)) {
    steps.push(brokenText("Яндексу", ya, viewer));
  } else if (ya?.status !== "connected") {
    steps.push(viewer === "team"
      ? "Запросите доступы у клиента ссылкой: экран «Подключения», кнопка «Запросить доступы». Клиент подтвердит их сам, регистрация в Echo AI ему не нужна."
      : "Подключите Яндекс на экране «Подключения». Если счетчик и сайт в Вебмастере на аккаунте другого человека, отправьте ему ссылку: там же «Отправить ссылку владельцу».");
  } else {
    const rights = webmasterRights(site);
    // Пропущенный Вебмастер не просим и тогда, когда сайт туда уже добавили мы: «Подключения» пишут «Пропущено»
    const ours = leads?.webmaster ?? null;
    const hostLead = skipped.has("webmaster") ? null : ours;
    steps.push(...new Set([counterLead, hostLead].filter((x) => x !== null).map(leadStep).filter((x) => x !== null)));
    if (rights && rights !== "ok" && !ours) steps.push(`${WEBMASTER_RIGHTS[rights].note}.`);
    if (!site.metrika_counter_id && !skipped.has("metrika") && !counterLead) {
      steps.push(probe.counters.status === "found" && probe.counters.ids.some((id) => !probe.counters.inactive?.includes(id))
        ? "На сайте стоит счетчик Метрики, но в проекте он не выбран. Выберите его на шаге «Яндекс Метрика». Если в списке его нет, он на другом аккаунте, например у прежнего подрядчика: попросите у него доступ."
        : "Выберите счетчик на шаге «Яндекс Метрика».");
    }
    if (!site.webmaster_host_id && rights !== "host_missing" && !skipped.has("webmaster") && !hostLead) steps.push("Выберите сайт на шаге «Яндекс Вебмастер».");
  }
  // Отозванный или не подключенный Google не держит блок: подключение по желанию, отключить мог сам клиент.
  const gg = google(me);
  if (gg && needsAction(gg)) {
    steps.push(me.google_available ? brokenText("Google", gg, viewer) : "Подключение Google требует действия: проверьте его на экране «Подключения».");
  } else if (gg?.status === "connected") {
    const locked = googleWithoutRight(me, site, true);
    if (locked.length > 0) {
      const what = locked.length === 1 ? `${locked[0]} выбран, но доступ к нему не выдан.` : `${locked.join(" и ")} выбраны, но доступ к ним не выдан.`;
      const advice = gg.delegated
        // Работающий Google по ссылке новая ссылка не заменяет (решение 1241, п. 6): сначала отключить.
        ? "Чтобы добавить доступ, сначала отключите Google в «Настройках» (числа Google и выбор ресурсов сотрутся), затем отправьте клиенту новую ссылку: экран «Подключения», кнопка «Запросить доступы»."
        : locked.length > 1 ? "Чтобы добавить их, подключите Google заново и отметьте оба права." : googleAddAdvice(gg, googleOffers(me));
      steps.push(`${what} ${advice}`);
    }
    if (googleOffers(me).gsc && googleGrants(gg).gsc !== false && !site.gsc_site_url && !skipped.has("google")) steps.push(me.google_site_add ? "Закончите подключение на шаге «Google»." : "Выберите сайт Search Console на шаге «Google».");
  }
  // Только «не нашли» по коду главной: «не определили» и «нет данных» это не отсутствие счетчика.
  if (!site.metrika_counter_id && !site.ga4_property_id && !skipped.has("metrika") && !counterLead && probe.counters.status === "not_in_html" && probe.ga4?.status === "not_in_html") {
    steps.push("В коде главной страницы счетчики не нашли: они могут стоять через диспетчер тегов. Если после получения доступа счетчика нет и в аккаунте, его нужно создать: для этого ниже есть сообщение разработчику «Не нашли ни одного счетчика».");
  }
  return steps;
}

export type DeveloperCase = "analytics" | "no_counter" | "contractor" | "site_access" | "hosting" | "platform";

const CASES: Record<DeveloperCase, { label: string; request: string }> = {
  analytics: {
    label: "Нужен доступ к аналитике",
    request: "", // собирает analyticsRequest: зависит от того, чего не хватает
  },
  no_counter: {
    label: "Не нашли ни одного счетчика",
    request: "Мы не увидели на сайте счетчик посещаемости. Проверьте, пожалуйста, стоит ли Яндекс Метрика, в том числе через диспетчер тегов. Если стоит, подскажите, на чьем он аккаунте и как получить доступ на чтение. Если не стоит, помогите создать счетчик и добавить код на сайт.",
  },
  contractor: {
    label: "Доступ у прежнего подрядчика",
    request: "Доступ к аналитике и управлению сайтом мог остаться у прежнего исполнителя. Помогите передать его владельцу сайта или назначенному им специалисту: доступ на чтение к счетчику и сайту в Вебмастере.",
  },
  site_access: {
    label: "Нет доступа к сайту",
    request: "Помогите организовать безопасный доступ к управлению сайтом для уполномоченного специалиста. Подскажите, кто может выдать нужные права.",
  },
  hosting: {
    label: "Не знаем, где расположен сайт",
    request: "Подскажите, где размещен сайт и кто управляет его доменом. Помогите найти ответственного за доступ к панели управления.",
  },
  platform: {
    label: "Неизвестна платформа",
    request: "Подскажите, на какой платформе работает сайт и кто управляет публикацией изменений. Помогите определить безопасный способ доступа.",
  },
};

/** Отозванный или сломанный доступ, невыданные права и права Вебмастера чинятся на наших экранах, а не письмом разработчику. */
function repairNeeded(probe: SiteProbe, me: Me): boolean {
  const ya = yandex(me);
  const site = siteOf(probe, me);
  const rights = webmasterRights(site);
  return Boolean(ya && BROKEN.includes(ya.status))
    || needsAction(google(me))
    || Boolean(site && googleWithoutRight(me, site, true).length > 0)
    || Boolean(ya?.status === "connected" && rights && rights !== "ok" && rights !== "setup");
}

/** Какое сообщение предложить первым; человек может выбрать другое. null: ничего не предлагаем, сначала шаг выше. */
export function developerCase(probe: SiteProbe, me?: Me, byUs = false): DeveloperCase | null {
  if (me && repairNeeded(probe, me)) return null;
  const site = siteOf(probe, me);
  const chosen = Boolean(site?.metrika_counter_id || site?.ga4_property_id);
  if (!chosen && probe.counters.status === "not_in_html" && probe.ga4?.status === "not_in_html") return byUs ? null : "no_counter"; // счетчик создает «Настройка сайта»: второй разработчику не заказываем
  const yaOn = me ? yandex(me)?.status === "connected" : false;
  const running = probe.counters.ids.some((id) => !probe.counters.inactive?.includes(id)); // выключенная вставка о чужом аккаунте не говорит
  if (site && yaOn && !site.metrika_counter_id && probe.counters.status === "found" && running) return "contractor";
  if (!site?.metrika_counter_id || !site.webmaster_host_id) return "analytics";
  // Платформа, которую человек уже указал, важнее пробы.
  const engine = site?.engine && site.engine !== "unknown" && site.engine !== "other" ? site.engine : engineFromProbe(probe);
  if (!engine) return "platform";
  // На адресе платформы (client.tilda.ws) своего домена нет: спрашивать про хостинг и домен нечего.
  if (!platformOf(probe.url) && (probe.domain?.provider === "unknown" || probe.domain?.provider === "no_data")) return "hosting";
  return "site_access";
}

/** Домен для письма; у кириллического рядом латинская запись, чтобы похожие по виду адреса не путались. */
export function domainForMessage(url: string): string {
  const ascii = hostOf(url);
  const shown = decodeHost(ascii);
  return shown === ascii ? ascii : `${shown} (в латинской записи ${ascii})`;
}

/** Просьба о доступе называет то, чего в проекте еще нет. */
function analyticsRequest(site?: Site | null): string {
  const metrika = "Яндекс Метрике";
  const webmaster = "Яндекс Вебмастеру";
  const missing = [!site?.metrika_counter_id && metrika, !site?.webmaster_host_id && webmaster].filter(Boolean);
  const services = (missing.length > 0 ? missing : [metrika, webmaster]).join(" и ");
  const searchConsole = site?.gsc_site_url ? "" : ", а если используется Google, то и к Search Console";
  return `Помогите получить доступ на чтение к ${services} этого сайта${searchConsole}: подскажите, на чьем аккаунте они и как добавить доступ.`;
}

export function developerMessage(host: string, kind: DeveloperCase, site?: Site | null): string {
  const request = kind === "analytics" ? analyticsRequest(site) : CASES[kind].request;
  return `Здравствуйте! Просьба помочь по сайту ${host}. ${request} Пароли и ключи передавать не нужно.`;
}

function DeveloperRequest({ probe, me, byUs }: { probe: SiteProbe; me?: Me; byUs: boolean }) {
  const [choice, setChoice] = useState<DeveloperCase | null>(null);
  const [notice, setNotice] = useState("");
  const kind = choice ?? developerCase(probe, me, byUs);
  const message = kind ? developerMessage(domainForMessage(probe.url), kind, siteOf(probe, me)) : "";
  async function copy() {
    try {
      await navigator.clipboard.writeText(message);
      setNotice("Сообщение скопировано.");
    } catch {
      setNotice("Не удалось скопировать: выделите текст и скопируйте вручную.");
    }
  }
  return (
    <details>
      <summary className="small">Сообщение разработчику сайта</summary>
      <div className="stack">
        <label className="field">
          <span className="label">Ситуация</span>
          <select className="input" value={kind ?? ""} onChange={(e) => { setChoice(e.target.value as DeveloperCase); setNotice(""); }}>
            {!kind && <option value="" disabled>Выберите ситуацию</option>}
            {(Object.keys(CASES) as DeveloperCase[]).map((id) => (
              <option key={id} value={id}>{CASES[id].label}</option>
            ))}
          </select>
        </label>
        {kind && (
          <>
            <textarea className="input" rows={6} readOnly aria-label="Сообщение разработчику" value={message} onFocus={(e) => e.currentTarget.select()} />
            <div>
              <button type="button" className="btn sm" onClick={() => void copy()}>Скопировать сообщение</button>
            </div>
          </>
        )}
        {notice && <p role="status" className="small" style={{ margin: 0 }}>{notice}</p>}
        <p className="hint" style={{ margin: 0 }}>Мы его никуда не отправляем.{me && viewerOf(me) === "team" ? "" : withContact(" Если разработчика нет, напишите нам.")}</p>
      </div>
    </details>
  );
}

/** Просьба настройки одной строкой. null: от человека сейчас ничего не нужно. */
function leadStep(l: SetupLead | "loading"): string | null {
  if (l === "loading") return `${LEAD_LOADING}.`;
  return l.self ? null : `${l.ask}. Что сделать, написано в «Подключениях», в карточке «Настройка сайта».`;
}

/** Без сведений о вошедшем (сеанс еще не загружен) советов нет: остается только сообщение разработчику. */
export function ConnectAccessHelp({ probe, me, leads }: { probe: SiteProbe; me?: Me; leads?: SetupLeads }) {
  const skipped = useSkipped(me?.client.id ?? "");
  const steps = me ? accessSteps(probe, me, skipped, leads) : [];
  const request = <DeveloperRequest probe={probe} me={me} byUs={Boolean(leads?.metrika)} />;
  if (me && steps.length === 0) {
    const site = siteOf(probe, me);
    const complete = Boolean(site?.metrika_counter_id && site.webmaster_host_id && googleWithoutRight(me, site, false).length === 0);
    return (
      <details>
        <summary className="small">Нужна помощь с доступом?</summary>
        <div className="stack">
          <p className="small" style={{ margin: 0 }}>
            {complete ? "Выбранные ресурсы подключены, действий не требуется." : "Обязательных шагов нет. Что еще не подключено, видно на экране «Подключения»."}
          </p>
          {request}
        </div>
      </details>
    );
  }
  return (
    <div className="stack">
      {steps.length > 0 && (
        <>
          <h4 style={{ margin: 0 }}>Следующий шаг</h4>
          {steps.map((s) => (
            <p key={s} style={{ margin: 0 }}>{s}</p>
          ))}
        </>
      )}
      {request}
    </div>
  );
}
