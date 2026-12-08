export function esc(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

// Теги шаблона: html`...${значение}` экранирует значения, если они не помечены raw().
class Raw { constructor(s) { this.s = s; } toString() { return this.s; } }
export const raw = (s) => new Raw(s);
export function html(strings, ...vals) {
  let out = strings[0];
  vals.forEach((v, i) => {
    const arr = Array.isArray(v) ? v : [v];
    out += arr.map((x) => (x instanceof Raw ? x.s : x === false || x == null ? '' : esc(x))).join('') + strings[i + 1];
  });
  return new Raw(out);
}
