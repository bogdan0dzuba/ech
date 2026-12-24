import type { SiteReach } from "../api/types";
import { reachNotes } from "../siteReach";

export function SiteReachNote({ reach, what }: { reach: SiteReach | null | undefined; what: "edits" | "merges" }) {
  const notes = reachNotes(reach, what);
  return notes.length ? <p className="small" role="status" data-role="site-reach">{notes.join(" ")}</p> : null;
}
