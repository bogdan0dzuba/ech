import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type WebmasterMethod, type WebmasterState, type WebmasterStatus } from "../api/types";
import { errorText } from "../errors";
import { Badge, Banner, fmtDate, LoadingBlock } from "../ui/kit";
import { webmasterAiTask } from "../dnsGuide";
import { CopyForAi } from "./CopyForAi";
import { CopyButton } from "./ProviderGuide";

const STATE_TEXT: Record<WebmasterState, { label: string; tone?: "ok" | "warn" | "crit" }> = {
  not_started: { label: "Сайт еще не подтвержден в Вебмастере", tone: "warn" },
  checking: { label: "Яндекс проверяет", tone: "warn" },
  verified: { label: "Сайт подтвержден", tone: "ok" },
  failed: { label: "Подтвердить не удалось", tone: "crit" },
  yandex_error: { label: "Яндекс ответил ошибкой", tone: "warn" },
};

/** Итог нажатия «Проверить права»: показывается на экране шага, пока клиент не нажмет еще раз или не уйдет. */
export interface CheckOutcome {
  tone: "ok" | "warn";
  text: string;
}

/**
 * Что сказать после проверки. Кнопка читает состояние подтверждения (GET .../verification) и, если сайт подтвержден, делает два
 * первых чтения ежедневного сбора: права по списку сайтов и сводку сайта (read, Issue #758); поиск и диагностику читает
 * только сбор, поэтому «все числа читаются» кнопка не говорит. Без read (старый ответ, Яндекс не ответил) «подтвердил» не значит
 * «данные читаются». Причину отказа 403 самой кнопки не называем как факт: у этого вызова возможная причина другая, чем у
 * сбора (нет права webmaster:verify у подключения, сделанного до решения владельца 19.12.2026, решения 44 и 838).
 */
export function checkOutcome(r: { state: WebmasterState | null; read?: WebmasterStatus["read"] } | { error: unknown }): CheckOutcome | null {
  if ("error" in r) {
    if (r.error instanceof ApiRequestError && r.error.code === "webmaster_forbidden")
      return { tone: "warn", text: "Проверили только что: Яндекс отказал в проверке из кабинета. Возможная причина: у подключения к Яндексу нет разрешения на проверку сайта, мы его пока не запрашиваем. Повторять проверку без изменений не нужно: данные сайта проверит ближайший ежедневный сбор." };
    return null; // остальные ошибки показывает общая плашка ошибки
  }
  switch (r.state) {
    case "verified":
      // Права по списку и сводка, как у ежедневного сбора (Issue #758): итог про чтение, а не только про подтверждение.
      if (r.read === "refused")
        return { tone: "warn", text: "Проверили только что: Яндекс снова отказал в чтении сайта или не нашел его среди сайтов этого Яндекс ID. Подсказка выше остается в силе: подключите Яндекс заново тем Яндекс ID, который указан владельцем сайта, и нажмите «Проверить права» снова." };
      if (r.read === "ok") return { tone: "ok", text: "Проверили только что: сайт подтвержден, и Яндекс отдал сводку по сайту. Остальные числа соберет ближайший ежедневный сбор: если Яндекс откажет, подсказка вернется." };
      if (r.read === "pending") return { tone: "ok", text: "Проверили только что: сайт подтвержден, но данных по нему у Яндекса сейчас нет. Проверяем раз в сутки." };
      return { tone: "ok", text: "Проверили только что: сайт в Вебмастере подтвержден. Смогут ли читаться данные сайта, покажет ближайший ежедневный сбор: если Яндекс снова откажет, здесь снова появится подсказка." };
    case "checking":
      return { tone: "warn", text: "Проверили только что: Яндекс еще проверяет права на сайт. Подождите минуту и нажмите «Проверить права» снова." };
    case "not_started":
    case "failed":
      return { tone: "warn", text: "Проверили только что: Яндекс не подтвердил права на сайт. Подтвердите сайт по инструкции или в Вебмастере и нажмите «Проверить права» снова." };
    case "yandex_error":
      return { tone: "warn", text: "Проверили только что: Яндекс ответил ошибкой, права не проверены. Повторите через минуту." };
    default:
      return { tone: "warn", text: "Проверили только что: Яндекс не сообщил состояние прав. Нет данных, повторите позже." };
  }
}

const METHODS: { id: WebmasterMethod; label: string }[] = [
  { id: "META_TAG", label: "Код в шапке главной страницы (метатег)" },
  { id: "HTML_FILE", label: "Файл в корне сайта (HTML-файл)" },
  { id: "DNS", label: "Запись у компании, где управляется домен" },
];

function Code({ children, what }: { children: string; what: string }) {
  return (
    <div className="stack" style={{ gap: 6 }}>
      <pre className="mono small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", margin: 0 }}>
        {children}
      </pre>
      <div>
        <CopyButton value={children} what={what} />
      </div>
    </div>
  );
}

function Instruction({ st, method }: { st: WebmasterStatus; method: WebmasterMethod }) {
  const i = st.instructions;
  if (!i) return null;
  if (method === "META_TAG" && i.META_TAG)
    return (
      <div className="stack small">
        <span>Добавьте {i.META_TAG.where}:</span>
        <Code what="код метатега">{i.META_TAG.code}</Code>
      </div>
    );
  if (method === "HTML_FILE" && i.HTML_FILE)
    return (
      <div className="stack small">
        <span>
          Создайте файл <b className="mono">{i.HTML_FILE.file_name}</b> {i.HTML_FILE.where} (он должен открываться по адресу {i.HTML_FILE.url}) с содержимым:
        </span>
        <Code what="содержимое файла">{i.HTML_FILE.content}</Code>
      </div>
    );
  if (method === "DNS" && i.DNS)
    return (
      <div className="stack small">
        <span>
          Добавьте там, где управляется ваш домен: {i.DNS.where}, тип записи {i.DNS.record_type}, значение:
        </span>
        <Code what="значение записи">{i.DNS.value}</Code>
        <span className="muted">Изменения доходят до суток.</span>
      </div>
    );
  return null;
}

/**
 * Добавление сайта в Вебмастер клиента и подтверждение прав (Issue #194). Состояние читается из нашей базы,
 * Яндекс вызывается только по кнопкам (сервер ограничивает частоту). Нет данных = «нет данных», не «не подтверждено».
 * onVerified: сайт подтвержден, мастеру нужно перечитать сайты и данные клиента.
 * onChecked: итог кнопки «Проверить права» для экрана шага (он остается видимым, даже когда этот блок исчез); null в начале
 * каждого нажатия: итог прошлого нажатия рядом со свежей ошибкой не остается.
 * onChanged: нажатие кончилось не подтверждением: состояние прав на сервере могло смениться, экраны перечитывают его.
 * onStatus: что сервер знает о подтверждении (экран шага не говорит «подтвержден, но не читается» про неподтвержденный сайт).
 * primary: «Проверить права» главное действие шага.
 * byLink: Вебмастер клиента, доступ дан по ссылке.
 */
export function WebmasterVerify({ onVerified, onChecked, onChanged, onStatus, primary = false, byLink = false }: { onVerified: () => void; onChecked?: (r: CheckOutcome | null) => void; onChanged?: () => void; onStatus?: (s: WebmasterStatus) => void; primary?: boolean; byLink?: boolean }) {
  const api = useApi();
  const [st, setSt] = useState<WebmasterStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [method, setMethod] = useState<WebmasterMethod>("META_TAG");

  useEffect(() => {
    if (st) onStatus?.(st);
  }, [st, onStatus]);

  useEffect(() => {
    let alive = true;
    api.webmasterStatus().then(
      (s) => alive && setSt(s),
      (e) => alive && setLoadError(errorText(e)),
    );
    return () => {
      alive = false;
    };
  }, [api]);

  const run = useCallback(
    async (name: string, call: () => Promise<WebmasterStatus>) => {
      setBusy(name);
      setError(null);
      if (name === "check") onChecked?.(null);
      try {
        const next = await call();
        setSt(next);
        if (name === "check") {
          const out = checkOutcome(next);
          if (out) onChecked?.(out);
        }
        if (next.state === "verified") onVerified();
        else onChanged?.();
      } catch (e) {
        const out = name === "check" ? checkOutcome({ error: e }) : null;
        if (out) onChecked?.(out);
        else setError(errorText(e));
        onChanged?.();
      } finally {
        setBusy(null);
      }
    },
    [onVerified, onChecked, onChanged],
  );

  if (loadError) return <Banner kind="warn">Нет данных о подтверждении прав: {loadError}</Banner>;
  if (!st) return <LoadingBlock rows={1} label="Читаем состояние подтверждения" />;

  const state = st.state ? STATE_TEXT[st.state] : null;
  const aiText = webmasterAiTask(st, method);
  return (
    <section className="stack" aria-label="Подтверждение прав в Вебмастере">
      <div className="row-between">
        <b>Подтверждение прав на сайт</b>
        {!st.host_id ? <Badge plain>Сайт не добавлен</Badge> : state ? <Badge tone={state.tone}>{state.label}</Badge> : <Badge plain>Еще не проверяли</Badge>}
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {!st.host_id && (
        <>
          {st.unproven && <Banner kind="warn">Доступ дан по ссылке, но прав на этот сайт у аккаунта Яндекса пока не видно. Сначала убедитесь, что ссылку открыл сам клиент: после подтверждения владелец аккаунта получит права на сайт в Вебмастере.</Banner>}
          <p className="small muted">Можно добавить сайт в {byLink ? "Вебмастер клиента" : "ваш Вебмастер"} прямо отсюда: мы получим код подтверждения, а вы разместите его на сайте.</p>
          <div className="row">
            <button className="btn" disabled={busy !== null || !st.site} onClick={() => void run("add", () => api.webmasterAdd())}>
              {busy === "add" ? "Добавляем…" : "Добавить сайт в Вебмастер"}
            </button>
          </div>
        </>
      )}
      {st.host_id && st.host_mismatch && <Banner kind="warn">Выбранный сайт Вебмастера не совпадает с адресом вашего сайта, состояние не показываем.</Banner>}
      {st.host_id && !st.host_mismatch && (
        <>
          <p className="small muted">
            Сайт в Вебмастере: {st.host_url ?? st.host_id}. {st.checked_at ? `Проверено: ${fmtDate(st.checked_at)}.` : "Проверку отсюда еще не запускали."}
          </p>
          {st.state === "failed" && st.fail_text && <Banner kind="warn">{st.fail_text}.</Banner>}
          {st.state === "failed" && !st.fail_text && st.fail_reason && <Banner kind="warn">Причина отказа от Яндекса: {st.fail_reason}.</Banner>}
          {st.instructions && st.state !== "verified" && (
            <div className="stack">
              <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
                <legend className="label" style={{ marginBottom: 8 }}>
                  Способ подтверждения
                </legend>
                {METHODS.map((m) => (
                  <label key={m.id}>
                    <input type="radio" name="wm-method" checked={method === m.id} onChange={() => setMethod(m.id)} />
                    <span>{m.label}</span>
                  </label>
                ))}
              </fieldset>
              <Instruction st={st} method={method} />
              {aiText && (
                <CopyForAi text={aiText}>
                  Не хотите разбираться сами? Скопируйте готовое задание для выбранного способа и отправьте его ИИ-ассистенту или тому, кто ведет ваш сайт. Пароли и доступ к Яндексу в нем не нужны.
                </CopyForAi>
              )}
              <div className="row">
                <button className="btn primary" disabled={busy !== null} onClick={() => void run("verify", () => api.webmasterVerify(method))}>
                  {busy === "verify" ? "Запускаем…" : "Я разместил, проверить"}
                </button>
              </div>
            </div>
          )}
          <div className="row">
            <button className={primary ? "btn primary" : "btn"} disabled={busy !== null} onClick={() => void run("check", () => api.webmasterCheck())}>
              {busy === "check" ? "Спрашиваем Яндекс…" : "Проверить права"}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
