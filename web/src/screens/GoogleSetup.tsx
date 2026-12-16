import { useState } from "react";
import { Link } from "react-router-dom";
import type { Ga4Property, GoogleDiscoverResponse, GscSite } from "../api/types";
import { guideUrl } from "../guides";
import { gscLabel } from "../google";
import { isFit, resourceKind, savedOutsideCutList, splitResources } from "../resources";
import { gscDomain, gscRecordName, googleAiTask, parseGaId, parseGscToken } from "../setupTasks";
import { CopyForAi } from "./CopyForAi";
import { DnsRecordCard } from "./DnsRecordCard";
import { CopyButton } from "./ProviderGuide";
import { StepHead } from "./SetupSteps";

const SC_URL = "https://search.google.com/search-console";
const GA_URL = "https://analytics.google.com/";

/** Шаг GA4: missing ресурса для сайта нет; unchecked адрес сайта в ресурсах прочитать не удалось (нет данных, новый не создавать). */
export type Ga4Need = "missing" | "unchecked" | null;

/**
 * Что нужно сделать в Google по ответу поиска. Сбой, «не выдано» и «не предлагаем» сюда не относятся: там шагов нет.
 * saved: выбор, уже сохраненный в кабинете (как isSaved у splitResources). GA4 считается так же, как список выбора:
 * виден в списке (подходящий, занятый другим проектом или выбранный раньше непроверенный) значит ресурс есть.
 */
export function googleNeeds(data: GoogleDiscoverResponse, saved: { gsc: string | null; ga4: string | null } = { gsc: null, ga4: null }) {
  const sc = data.search_console;
  const ga = data.analytics;
  const scItems: GscSite[] = sc.status === "ok" ? sc.items : [];
  const gaItems: Ga4Property[] = ga.status === "ok" ? ga.items : [];
  const scFit = scItems.filter(isFit);
  const scVerified = scFit.some((x) => x.verified);
  // те же правила, что у списка выбора в GoogleAccess (checkUncheckedOnSave): устаревшему selected у непроверенного ресурса не верим
  const gaListed = splitResources(gaItems, (x) => x.property_id === saved.ga4, () => true, { checkUncheckedOnSave: true }).list.length > 0 || savedOutsideCutList(gaItems, saved.ga4, (x) => x.property_id);
  const gaOpen = (ga.status === "none" || ga.status === "ok") && !gaListed;
  // Непроверенный ресурс может оказаться ресурсом этого сайта: «не найден» тут неправда, а новый ресурс разрезал бы статистику.
  const ga4: Ga4Need = gaOpen ? (gaItems.some((x) => resourceKind(x) === "unchecked") ? "unchecked" : "missing") : null;
  return {
    gsc: (sc.status === "none" || sc.status === "ok") && !scVerified,
    /** Сайт этого домена в Search Console уже добавлен (не подтвержден), его адрес как в списке; null: не добавлен. */
    gscAdded: scFit.length > 0 ? scFit[0].site_url : null,
    ga4,
  };
}

function Ext({ href, children }: { href: string; children: string }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

/** Поле «как в панели»: название поля в Google и значение с кнопкой «Копировать». */
function Field({ name, value }: { name: string; value: string }) {
  return (
    <dl className="dns-fields small">
      <dt>{name}</dt>
      <dd>
        <div className="dns-val">
          <span className="mono">{value}</span>
          <CopyButton value={value} what={name.toLowerCase()} />
        </div>
      </dd>
    </dl>
  );
}

/**
 * Шаги «как в панели» для того, чего не хватает в Google (Issue #670): доменный ресурс Search Console с подтверждением
 * записью домена и ресурс GA4 с тегом на сайте. Состояние шагов из ответа поиска; проверка только по кнопке «Проверить снова»
 * (повтор поиска). Строку подтверждения и идентификатор потока клиент может вставить сюда: они не секретные, не сохраняются
 * и попадают только в задание для ИИ и в карточку записи. Задание не просит доступа к аккаунту Google (setupTasks.ts).
 */
export function GoogleSetup({
  data,
  siteUrl,
  saved,
  checkAccount = false,
  onCheck,
}: {
  data: GoogleDiscoverResponse;
  siteUrl: string;
  saved?: { gsc: string | null; ga4: string | null };
  /** Подходящего нет ни в Search Console, ни в GA4: возможно, подключен не тот аккаунт Google, сначала проверить его. */
  checkAccount?: boolean;
  onCheck: () => void;
}) {
  const [tokenRaw, setTokenRaw] = useState("");
  const [gaRaw, setGaRaw] = useState("");
  const need = googleNeeds(data, saved);
  const domain = gscDomain(siteUrl);
  const gsc = need.gsc && domain !== null;
  if (!gsc && !need.ga4) return null;
  const token = parseGscToken(tokenRaw);
  const gaId = parseGaId(gaRaw);
  const rec = domain ? gscRecordName(domain, siteUrl) : null;
  const site = siteUrl.replace(/\/+$/, "");
  const aiText = googleAiTask({ siteUrl, gsc, gscToken: token, ga4: need.ga4 === "missing", gaId });
  let n = 0;

  return (
    <div className="stack" data-google-setup>
      {checkAccount && (
        <p className="small" style={{ margin: 0 }} data-check-account>
          Сначала проверьте, что подключен нужный аккаунт Google: иначе ресурсы появятся не там.
        </p>
      )}
      {aiText && <CopyForAi text={aiText}>Запись домена и тег на сайте. Доступ к вашему Google в задании не нужен.</CopyForAi>}
      <ol className="steps">
        {gsc && rec && (
          <>
            <li className="step" data-step="gsc-add">
              <StepHead n={++n} state={need.gscAdded ? { label: "есть", tone: "ok" } : { label: "не найден", tone: "warn" }}>
                Добавьте сайт в Search Console
              </StepHead>
              {need.gscAdded ? (
                <p className="small" style={{ margin: 0 }}>
                  Уже добавлен: <b>{gscLabel(need.gscAdded).title}</b>.
                </p>
              ) : (
                <>
                  <p className="small" style={{ margin: 0 }}>
                    <Ext href={SC_URL}>Откройте Search Console</Ext>, «Добавить ресурс», вид «Доменный ресурс»:
                  </p>
                  <Field name="Домен" value={rec.full} />
                </>
              )}
            </li>
            <li className="step" data-step="gsc-verify">
              <StepHead n={++n} state={need.gscAdded ? { label: "не подтвержден", tone: "warn" } : null}>
                Подтвердите, что домен ваш
              </StepHead>
              <div className="field">
                <label htmlFor="gsc-token">Строка из Search Console (google-site-verification=…)</label>
                <input
                  id="gsc-token"
                  className="input mono"
                  value={tokenRaw}
                  onChange={(e) => setTokenRaw(e.target.value)}
                  autoComplete="off"
                  spellCheck={false}
                  aria-invalid={tokenRaw.trim() !== "" && !token}
                  aria-describedby="gsc-token-hint"
                />
                <p id="gsc-token-hint" className="hint">
                  {tokenRaw.trim() !== "" && !token ? "Вставьте строку целиком, вместе с google-site-verification=." : "Появится запись: добавьте ее у компании, где управляется домен."}
                </p>
              </div>
              {token && <DnsRecordCard rec={{ key: "txt", type: "TXT", full: rec.full, short: rec.short, value: token }} n={1} total={1} zone={rec.zone} />}
              <p className="xs muted" style={{ margin: 0 }}>
                Затем «Подтвердить» в Search Console. Запись не удаляйте. <Link to={guideUrl("google-search-console-verify")}>Другие способы</Link>
              </p>
            </li>
          </>
        )}
        {need.ga4 === "unchecked" && (
          <li className="step" data-step="ga4-unchecked">
            <StepHead n={++n} state={{ label: "не удалось проверить" }}>
              Ресурс в Google Analytics
            </StepHead>
            <p className="small" style={{ margin: 0 }}>
              Адрес сайта мы прочитали не у всех ваших ресурсов. Новый ресурс не создавайте: выберите нужный в списке выше или введите его номер, мы проверим его при сохранении.
            </p>
          </li>
        )}
        {need.ga4 === "missing" && (
          <>
            <li className="step" data-step="ga4-create">
              <StepHead n={++n} state={{ label: "не найден", tone: "warn" }}>
                Создайте ресурс в Google Analytics
              </StepHead>
              <p className="small" style={{ margin: 0 }}>
                <Ext href={GA_URL}>Откройте Google Analytics</Ext>, «Администратор», «Создать», «Ресурс». Платформа «Веб», адрес сайта:
              </p>
              <Field name="Адрес сайта" value={site} />
            </li>
            <li className="step" data-step="ga4-tag">
              <StepHead n={++n}>Поставьте тег Google на сайт</StepHead>
              <div className="field">
                <label htmlFor="ga-id">Идентификатор потока (G-…)</label>
                <input
                  id="ga-id"
                  className="input mono"
                  value={gaRaw}
                  onChange={(e) => setGaRaw(e.target.value)}
                  autoComplete="off"
                  spellCheck={false}
                  aria-invalid={gaRaw.trim() !== "" && !gaId}
                  aria-describedby="ga-id-hint"
                />
                <p id="ga-id-hint" className="hint">
                  {gaRaw.trim() !== "" && !gaId ? "Идентификатор начинается с G-, например G-AB12CD34EF." : "Попадет в задание для ИИ."}{" "}
                  <Link to={guideUrl("google-tag-install")}>Как поставить самому</Link>
                </p>
              </div>
            </li>
          </>
        )}
        <li className="step" data-step="check">
          <StepHead n={++n}>Проверьте</StepHead>
          <div className="row">
            <button type="button" className="btn" onClick={onCheck}>
              Проверить снова
            </button>
          </div>
        </li>
      </ol>
    </div>
  );
}
