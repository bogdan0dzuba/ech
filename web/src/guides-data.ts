// Загрузка инструкций из src/guides/*.md (тексты ведет отдельная задача). Формат: src/guides/README.md.
const RAW = import.meta.glob("./guides/*.md", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

export interface Guide {
  id: string;
  title: string;
  checked: string | null;
  verifiedLive: boolean;
  sources: string[];
  body: string;
}

export function parseGuide(raw: string, fallbackId: string): Guide {
  const m = raw.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/);
  const head = m ? m[1] : "";
  const body = (m ? m[2] : raw).trim();
  const unq = (v: string) => v.replace(/^(["'])(.*)\1$/, "$2");
  const get = (k: string) => {
    const v = head.match(new RegExp(`^${k}:\\s*(.+)$`, "m"))?.[1].trim();
    return v ? unq(v) : null;
  };
  const sources = [...(head.match(/^sources:\s*\n((?:\s+-\s+.+\n?)+)/m)?.[1].matchAll(/^\s+-\s+(\S+)/gm) ?? [])].map((x) => x[1]).filter((u) => /^https:\/\//.test(u));
  return {
    id: fallbackId, // id = имя файла (README guides); поле id во front matter не используем
    title: get("title") ?? fallbackId,
    checked: get("checked"),
    verifiedLive: get("verified_live") === "true",
    sources,
    body,
  };
}

const ALL: Record<string, Guide> = {};
for (const [path, raw] of Object.entries(RAW)) {
  const id = path.replace(/^.*\//, "").replace(/\.md$/, "");
  if (id.toLowerCase() === "readme") continue;
  ALL[id] = parseGuide(raw, id);
}

export function getGuide(id: string | undefined): Guide | null {
  return id && Object.prototype.hasOwnProperty.call(ALL, id) ? ALL[id] : null;
}
export const guideIds = () => Object.keys(ALL);
