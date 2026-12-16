import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { WebmasterMethod, WebmasterState, WebmasterStatus } from "../api/types";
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
 */
export function WebmasterVerify({ onVerified }: { onVerified: () => void }) {
  const api = useApi();
  const [st, setSt] = useState<WebmasterStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [method, setMethod] = useState<WebmasterMethod>("META_TAG");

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
      try {
        const next = await call();
        setSt(next);
        if (next.state === "verified") onVerified();
      } catch (e) {
        setError(errorText(e));
      } finally {
        setBusy(null);
      }
    },
    [onVerified],
  );

  if (loadError) return <Banner kind="warn">Нет данных о подтверждении прав: {loadError}</Banner>;
  if (!st) return <LoadingBlock rows={1} label="Читаем состояние подтверждения" />;

  const state = st.state ? STATE_TEXT[st.state] : null;
  const aiText = webmasterAiTask(st, method);
  return (
    <section className="stack" aria-label="Подтверждение прав в Вебмастере">
      <div className="row-between">
        <b>Подтверждение прав на сайт</b>
        {st.host_id ? <Badge tone={state?.tone}>{state ? state.label : "Нет данных"}</Badge> : <Badge plain>Сайт не добавлен</Badge>}
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {!st.host_id && (
        <>
          <p className="small muted">Можно добавить сайт в ваш Вебмастер прямо отсюда: мы получим код подтверждения, а вы разместите его на сайте.</p>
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
            Сайт в Вебмастере: {st.host_url ?? st.host_id}. Проверено: {fmtDate(st.checked_at)}.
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
            <button className="btn" disabled={busy !== null} onClick={() => void run("check", () => api.webmasterCheck())}>
              {busy === "check" ? "Спрашиваем Яндекс…" : "Проверить права"}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
