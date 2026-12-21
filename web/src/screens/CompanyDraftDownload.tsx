import { useState } from "react";
import type { CompanyProfileState } from "../api/types";
import { ALL_FIELDS } from "../brief-fields";
import { downloadDocument, hasPrivateText, renderBriefDocument, type BriefDocument } from "./briefDocument";

export function companyDraftDocument(profile: CompanyProfileState): BriefDocument | null {
  if (!profile.enabled || !profile.saved_at || !Number.isSafeInteger(profile.version) || profile.version < 1) return null;
  const allowed = new Map(ALL_FIELDS.filter((f) => f.where === "cloud" && f.id !== "channels").map((f) => [f.id as string, f.label]));
  const sections: BriefDocument["sections"] = [];
  for (const field of profile.fields) {
    const title = allowed.get(field.id);
    if (!title) continue;
    const labels = { found: "Найдено на сайте", suggested: "Предложено системой", confirmed: "Подтверждено", needs_input: "Нужно уточнить" };
    const entries = field.items.filter((i) => i.status !== "needs_input" && i.text.trim())
      .map((i) => `${i.text.trim()}\n${i.origin === "client" && i.status !== "confirmed" ? "Добавлено вами" : labels[i.status]}`);
    if (entries.length) sections.push({ title, entries });
  }
  const questions: string[] = profile.fields.filter((f) => allowed.has(f.id) && f.items.some((i) => i.status === "needs_input"))
    .map((f) => `Что уточнить в разделе «${allowed.get(f.id)}»?`);
  for (const q of profile.questions) {
    if (!q.field || !allowed.has(q.field)) continue;
    const unresolved = new Set(profile.fields.find((f) => f.id === q.field)?.items.filter((i) => i.status === "needs_input").map((i) => i.id));
    const options = q.options.filter((o) => !unresolved.has(o.id));
    const lines = [
      ...(q.own?.trim() ? [`Ваш ответ: ${q.own.trim()}`] : []),
      ...options.filter((o) => o.preselected).map((o) => `${o.suggested ? "Предложено системой" : "Выбрано"}: ${o.label}`),
      ...options.filter((o) => !o.preselected).map((o) => `Вариант: ${o.label}`),
    ];
    if (!q.own && !options.some((o) => o.preselected)) lines.unshift("Ответ пока не выбран");
    questions.push([q.text, ...lines].join("\n"));
  }
  if (questions.length) sections.push({ title: "Вопросы и ответы", entries: questions });
  if (!sections.length || sections.some((s) => hasPrivateText(s.title + "\n" + s.entries.join("\n")))) return null;
  return { title: "Черновик о компании", version: String(profile.version),
    status: profile.needs_confirm ? "Ожидает подтверждения" : profile.confirmed_at ? "Подтвержден" : "Черновик", sections };
}

export default function CompanyDraftDownload({ profile, disabled = false }: { profile: CompanyProfileState; disabled?: boolean }) {
  const [error, setError] = useState(false);
  const doc = disabled ? null : companyDraftDocument(profile);
  return <div>
    <button type="button" className="btn sm" disabled={!doc} onClick={() => {
      if (!doc) return;
      try {
        downloadDocument(renderBriefDocument(doc), `echo-company-draft-${doc.version}.html`);
        setError(false);
      } catch { setError(true); }
    }}>Скачать черновик (HTML)</button>
    {!doc && <p className="small muted">Для скачивания сохраните изменения и проверьте содержимое черновика.</p>}
    {doc && <p className="small muted">Перед пересылкой проверьте текст: автоматическая проверка может пропустить личные данные.</p>}
    {error && <p role="alert">Не удалось скачать черновик. Попробуйте еще раз.</p>}
  </div>;
}
