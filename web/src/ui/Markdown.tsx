import { Fragment, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Lexer, type Token, type Tokens } from "marked";

// Показ Markdown инструкций без HTML: берем токены marked и рисуем только знакомые элементы.
// Сырой HTML и незнакомые токены выводятся как простой текст, ссылки только https.

function inline(tokens: Token[] | undefined, key = ""): ReactNode {
  return (tokens ?? []).map((t, i) => {
    const k = `${key}${i}`;
    switch (t.type) {
      case "strong":
        return <strong key={k}>{inline((t as Tokens.Strong).tokens, k)}</strong>;
      case "em":
        return <em key={k}>{inline((t as Tokens.Em).tokens, k)}</em>;
      case "codespan":
        return (
          <code key={k} className="mono">
            {(t as Tokens.Codespan).text}
          </code>
        );
      case "br":
        return <br key={k} />;
      case "escape":
        return <Fragment key={k}>{(t as Tokens.Escape).text}</Fragment>;
      case "del":
        return <Fragment key={k}>{inline((t as Tokens.Del).tokens, k)}</Fragment>;
      case "link": {
        const l = t as Tokens.Link;
        if (/^\/guides\/[a-z0-9-]+(\?counter=[0-9]{1,16})?$/.test(l.href)) return <Link key={k} to={l.href}>{inline(l.tokens, k)}</Link>;
        return /^https:\/\//.test(l.href) ? (
          <a key={k} href={l.href} target="_blank" rel="noopener noreferrer">
            {inline(l.tokens, k)}
          </a>
        ) : (
          <Fragment key={k}>{inline(l.tokens, k)}</Fragment>
        );
      }
      case "text": {
        const x = t as Tokens.Text;
        return <Fragment key={k}>{x.tokens ? inline(x.tokens, k) : x.text}</Fragment>;
      }
      default:
        return <Fragment key={k}>{"raw" in t ? String(t.raw) : ""}</Fragment>;
    }
  });
}

function blocks(tokens: Token[]): ReactNode {
  return tokens.map((t, i) => {
    switch (t.type) {
      case "heading": {
        const h = t as Tokens.Heading;
        return h.depth <= 2 ? <h2 key={i}>{inline(h.tokens)}</h2> : <h3 key={i}>{inline(h.tokens)}</h3>;
      }
      case "paragraph":
        return <p key={i}>{inline((t as Tokens.Paragraph).tokens)}</p>;
      case "list": {
        const l = t as Tokens.List;
        const items = l.items.map((it, j) => <li key={j}>{blocks(it.tokens)}</li>);
        return l.ordered ? <ol key={i}>{items}</ol> : <ul key={i}>{items}</ul>;
      }
      case "text":
        return <Fragment key={i}>{inline((t as Tokens.Text).tokens ?? [t])}</Fragment>;
      case "space":
      case "hr":
        return null;
      case "blockquote":
        return <blockquote key={i}>{blocks((t as Tokens.Blockquote).tokens)}</blockquote>;
      case "code":
        return (
          <pre key={i} className="mono" style={{ overflowX: "auto", margin: 0 }}>
            {(t as Tokens.Code).text}
          </pre>
        );
      case "table": {
        const tb = t as Tokens.Table;
        return (
          <div key={i} className="table-wrap">
            <table className="t md-table">
              <thead>
                <tr>{tb.header.map((c, j) => <th key={j}>{inline(c.tokens)}</th>)}</tr>
              </thead>
              <tbody>
                {tb.rows.map((r, n) => <tr key={n}>{r.map((c, j) => <td key={j} data-label={tb.header[j]?.text}>{inline(c.tokens)}</td>)}</tr>)}
              </tbody>
            </table>
          </div>
        );
      }
      default:
        return <p key={i}>{"raw" in t ? String(t.raw) : ""}</p>;
    }
  });
}

export function Markdown({ source }: { source: string }) {
  return <div className="article">{blocks(Lexer.lex(source))}</div>;
}
