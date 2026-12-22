import { Children, type ReactNode } from "react";
import { CONTACT_URL } from "../config";

// Слова, после которых клиенту нужно куда-то написать (Issue 565): делаем их ссылкой на страницу контактов.
const PHRASE = /(напишите (?:нам в поддержку|нам|в поддержку|команде Echo AI))/i;

function linkify(text: string): ReactNode {
  const parts = text.split(PHRASE);
  if (parts.length === 1) return text;
  return parts.map((p, i) =>
    i % 2 ? (
      <a key={i} href={CONTACT_URL} target="_blank" rel="noopener noreferrer">
        {p}
      </a>
    ) : (
      p
    ),
  );
}

/** Разбирает только строки верхнего уровня: вложенные элементы остаются как есть. */
export function withContact(node: ReactNode): ReactNode {
  return Children.map(node, (c) => (typeof c === "string" ? linkify(c) : c));
}
