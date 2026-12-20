// Детерминированное распределение целых сценариев по измеренной длительности.
import { timings } from "./timings.mjs";

export function duration(name, device) {
  const values = timings[name];
  if (!values) return 5000; // новые сценарии получают вес до следующего замера
  return device && values[device] ? values[device] : Math.max(...Object.values(values));
}

export function partition(entries, count, device) {
  if (!Number.isSafeInteger(count) || count < 1 || count > entries.length) {
    throw new Error("число частей должно быть от 1 до числа сценариев");
  }
  const loads = Array(count).fill(0);
  const assignment = new Map();
  const ordered = entries.map(([name], index) => ({ name, index, ms: duration(name, device) }))
    .sort((a, b) => b.ms - a.ms || a.index - b.index);
  for (const { name, ms } of ordered) {
    const part = loads.indexOf(Math.min(...loads));
    assignment.set(name, part);
    loads[part] += ms;
  }
  // Порядок внутри части остается исходным.
  return Array.from({ length: count }, (_, part) => entries.filter(([name]) => assignment.get(name) === part));
}
