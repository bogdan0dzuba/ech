import { useState } from "react";
import { BRIEF_CHANNELS, type BriefChannel, type BriefPublic } from "../api/types";
import { CHANNEL_LABELS } from "../brief-fields";
import { downloadDocument, hasPrivateText, renderBriefDocument, type BriefDocument } from "./briefDocument";

// Заголовки PUBLIC_SECTIONS сервера. Строки настроек и служебные поля в документ не входят.
const TITLES = new Set(["Компания", "Услуги и товары", "Цены", "Опыт компании", "Разрешенные источники фактов",
  "Тематика", "Клиенты", "Регионы", "Конкуренты", "Цель", "Тон текстов", "Запретные слова и обещания", "Факты и ограничения"]);

export function briefDocument(brief: BriefPublic): BriefDocument | null {
  if (!brief.ready || brief.deletion_pending || brief.findings.length || brief.missing.length ||
      !/^[a-f0-9]{12}$/i.test(brief.sha)) return null;
  const sections: BriefDocument["sections"] = [];
  let current: BriefDocument["sections"][number] | undefined;
  let domain: string | null = null;
  let channels: string[] | null = null;
  const lines = brief.text.replace(/\r\n?/g, "\n").split("\n");
  if (lines.shift() !== "# Облачный бриф") return null;
  for (const line of lines) {
    if (line.startsWith("## ")) {
      const title = line.slice(3).trim();
      if (!TITLES.has(title)) return null;
      current = { title, entries: [] };
      sections.push(current);
    } else if (current) {
      current.entries.push(line);
    } else if (line.trim()) {
      const host = /^domain: ([a-z0-9.-]+)$/i.exec(line)?.[1];
      const codes = /^channels: site((?:, (?:tg|vk|max|dzen|ok))+)$/i.exec(line)?.[1];
      if (host && !domain && host.length <= 253 &&
          /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])$/i.test(host)) {
        domain = host.toLowerCase();
      } else if (codes && !channels) {
        const parsed = codes.slice(2).split(", ");
        if (parsed.some((c) => !BRIEF_CHANNELS.includes(c as BriefChannel)) || new Set(parsed).size !== parsed.length) return null;
        channels = parsed;
      } else return null;
    }
  }
  for (const section of sections) section.entries = [section.entries.join("\n").trim()].filter(Boolean);
  if (!sections.length || sections.some((s) => hasPrivateText(s.title + "\n" + s.entries.join("\n")))) return null;
  if (channels) sections.unshift({ title: "Каналы публикации", entries: [["Сайт", ...channels.map((c) => CHANNEL_LABELS[c as BriefChannel])].join(", ")] });
  if (domain) sections.unshift({ title: "Домен проекта", entries: [domain] });
  return { title: "Бриф компании", version: brief.sha, status: brief.approved ? "Проверен" : "На проверке", sections };
}

export default function BriefDownload({ brief }: { brief: BriefPublic }) {
  const [error, setError] = useState(false);
  const doc = briefDocument(brief);
  return <div>
    <button type="button" className="btn sm" disabled={!doc} onClick={() => {
      if (!doc) return;
      try {
        downloadDocument(renderBriefDocument(doc), `echo-brief-${doc.version}.html`);
        setError(false);
      } catch { setError(true); }
    }}>Скачать бриф (HTML)</button>
    {!doc && <p className="small muted">Скачивание недоступно, пока бриф не готов или текст требует проверки.</p>}
    {doc && <p className="small muted">Перед пересылкой проверьте текст: автоматическая проверка может пропустить личные данные.</p>}
    {error && <p role="alert">Не удалось скачать бриф. Попробуйте еще раз.</p>}
  </div>;
}
