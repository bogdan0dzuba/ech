// Автономный документ: только текст, встроенные стили и печать средствами браузера.
export interface DocumentSection {
  title: string;
  entries: string[];
}

export interface BriefDocument {
  title: string;
  version: string;
  status: string;
  sections: DocumentSection[];
}

export function escapeDocumentText(value: string): string {
  return value.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}

// Дополнительная консервативная проверка перед локальным скачиванием. Не заменяет
// серверную проверку и просмотр текста человеком. При находке блокируем весь файл.
export function hasPrivateText(value: string): boolean {
  let decoded = value;
  // Проверяем также закодированные части публичных ссылок.
  for (let i = 0; i < 2; i++) {
    try { decoded = decodeURIComponent(decoded); } catch { break; }
  }
  const s = decoded.normalize("NFKC").replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/g, " ");
  return [
    /@|ftp:\/\//iu,
    /[?&#](?:key|sig|signature|auth|session|token|password|secret|api[_-]?key|access[_-]?token)=/iu,
    /(?:\+?\d[\s().-]*){10,}/u,
    /(?:парол[а-я]*|логин[а-я]*|токен[а-я]*|секрет[а-я]*|password|passwd|username|api[ _-]*key|access[ _-]*key|authorization)\s*[:=\-—]\s*\S+/iu,
    /\b(?:sk-|gh[pousr]_|github_pat_|AKIA|AIza|xox[baprs]-|eyJ)[A-Za-z0-9_-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----/u,
    /(?=[A-Za-z0-9_+]{32,})(?=[A-Za-z0-9_+]*\d)(?=[A-Za-z0-9_+]*[A-Za-z])[A-Za-z0-9_+]{32,}/u,
    /(?:^|[^А-Яа-я])(?:[А-Я][а-я]+\s+[А-Я][а-я]+(?:\s+[А-Я][а-я]+)?(?:ович|евич|овна|евна|ична)|[А-Я]\.[ \t]*[А-Я]\.[ \t]*[А-Я][а-я]+)/u,
    /(?:^|[^А-Яа-я])(?:Иван|Петр|Александр|Алексей|Сергей|Дмитрий|Андрей|Михаил|Николай|Владимир|Елена|Анна|Мария|Ольга|Наталья|Татьяна|Ирина|Юлия|Светлана)\s+[А-Я][а-я]+/u,
    /(?:^|[^а-яё])(?:меня зовут|контактное лицо|контактный телефон|паспорт|снилс|инн|почта|телефон|e-mail)(?![а-яё])\s*[:=]?\s*\S+/iu,
    /(?:улица|проспект|переулок|шоссе|бульвар|ул\.)\s+[^\n]{1,40}(?:дом|д\.)\s*\d/iu,
  ].some((pattern) => pattern.test(s));
}

export function renderBriefDocument(doc: BriefDocument): string {
  const e = escapeDocumentText;
  const sections = doc.sections.map((s) => `<section><h2>${e(s.title)}</h2>${s.entries.map((v) => `<p>${e(v)}</p>`).join("")}</section>`).join("\n");
  return `<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${e(doc.title)}</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f8;color:#172338;font:16px/1.6 system-ui,sans-serif}
main{max-width:850px;margin:32px auto;padding:42px;background:white;border:1px solid #dbe1e8;border-radius:12px}
header{border-bottom:2px solid #3261a8;padding-bottom:18px}h1{font-size:2rem;line-height:1.2;margin:8px 0}h2{font-size:1.25rem;margin:0 0 10px;color:#234b83}
.meta,footer{color:#46566c;font-size:.9rem}.brand{font-weight:700;color:#3261a8;letter-spacing:.08em}
section{margin:24px 0;overflow-wrap:anywhere}p{white-space:pre-wrap;margin:6px 0 12px}footer{border-top:1px solid #dbe1e8;padding-top:14px}
@page{margin:18mm} @media print{body{background:white;color:black;font-size:11pt}main{margin:0;padding:0;border:0;max-width:none}h1,h2{break-after:avoid}section{margin:14px 0}p{orphans:3;widows:3}footer{color:#333}}
</style></head><body><main><header><div class="brand">ECHO AI</div><h1>${e(doc.title)}</h1>
<div class="meta">Версия: ${e(doc.version)} · Статус: ${e(doc.status)}</div></header>
${sections}
<footer>Для сохранения в PDF откройте печать в браузере и выберите «Сохранить как PDF».</footer>
</main></body></html>`;
}

export function downloadDocument(html: string, filename: string): void {
  const url = URL.createObjectURL(new Blob([html], { type: "text/html;charset=utf-8" }));
  const link = document.createElement("a");
  try {
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
  } finally {
    link.remove();
    // Даем браузеру время начать чтение файла.
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
