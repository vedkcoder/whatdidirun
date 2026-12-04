import { useEffect, useState } from "react";
import { api, historyApi, type DeleteOutcome, type HistorySelector } from "../lib/api";

const input =
  "w-full rounded-lg border border-zinc-300 bg-white px-3 py-1.5 text-sm outline-none focus:border-red-500 focus:ring-2 focus:ring-red-500/20 disabled:opacity-60 dark:border-zinc-700 dark:bg-zinc-950";

const RANGES = [
  { label: "Any time", since: undefined },
  { label: "Last hour", since: 3600 },
  { label: "Last 24 hours", since: 86400 },
  { label: "Last 7 days", since: 7 * 86400 },
  { label: "Last 30 days", since: 30 * 86400 },
] as const;

export function DeleteHistory({ onDeleted }: { onDeleted?: () => void }) {
  const writable = true;
  const [repos, setRepos] = useState<string[]>([]);
  useEffect(() => {
    api.facets().then((f) => setRepos(f.repos)).catch(() => {});
  }, []);
  const [match, setMatch] = useState("");
  const [repo, setRepo] = useState("");
  const [range, setRange] = useState(0);
  const [everything, setEverything] = useState(false);
  const [typed, setTyped] = useState("");
  const [found, setFound] = useState<DeleteOutcome | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const selector = (): HistorySelector | null => {
    if (everything) return { everything: true };
    const since = RANGES[range].since;
    const sel: HistorySelector = {
      match: match.trim() || undefined,
      repo: repo || undefined,
      since: since ? Date.now() / 1000 - since : undefined,
    };
    return sel.match || sel.repo || sel.since !== undefined ? sel : null;
  };

  // Live preview of what the current choice would delete.
  useEffect(() => {
    setFound(null);
    const sel = selector();
    if (!sel || !writable) return;
    let stale = false;
    const t = setTimeout(() => {
      historyApi
        .preview(sel)
        .then((r) => !stale && setFound(r))
        .catch((e) => !stale && setMessage({ ok: false, text: (e as Error).message }));
    }, 300);
    return () => {
      stale = true;
      clearTimeout(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [match, repo, range, everything, writable]);

  const armed = !!found && found.runs > 0 && (!everything || typed === "delete everything");

  const run = async () => {
    const sel = selector();
    if (!sel) return;
    setBusy(true);
    setMessage(null);
    try {
      const out = await historyApi.remove(sel);
      setMessage({ ok: true, text: `Deleted ${out.runs} ${out.runs === 1 ? "run" : "runs"} of ${out.commands} unique ${out.commands === 1 ? "command" : "commands"}.` });
      setMatch("");
      setRepo("");
      setRange(0);
      setEverything(false);
      setTyped("");
      setFound(null);
      onDeleted?.();
    } catch (e) {
      setMessage({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="rounded-xl border border-red-200 bg-white p-5 dark:border-red-900/60 dark:bg-zinc-900">
      <h3 className="text-sm font-semibold">Delete history</h3>
      <p className="mt-1 text-xs text-zinc-500">
        Removes recorded commands from the database and the search index. Filters combine. This can't be undone. To stop recording a single command, start it with a space.
      </p>
      <div className="mt-4 space-y-3">
        <div className="grid gap-3 sm:grid-cols-3">
          <label className="block text-xs text-zinc-500">
            Command contains
            <input className={`${input} mt-1`} value={match} disabled={!writable || everything} onChange={(e) => setMatch(e.target.value)} placeholder="e.g. mysql -p" />
          </label>
          <label className="block text-xs text-zinc-500">
            Repo
            <select className={`${input} mt-1`} value={repo} disabled={!writable || everything} onChange={(e) => setRepo(e.target.value)}>
              <option value="">Any repo</option>
              {repos.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </label>
          <label className="block text-xs text-zinc-500">
            When
            <select className={`${input} mt-1`} value={range} disabled={!writable || everything} onChange={(e) => setRange(Number(e.target.value))}>
              {RANGES.map((r, i) => (
                <option key={r.label} value={i}>
                  {r.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={everything} disabled={!writable} onChange={(e) => { setEverything(e.target.checked); setTyped(""); }} />
          Everything (the whole history)
        </label>
        {everything && (
          <input className={input} value={typed} onChange={(e) => setTyped(e.target.value)} placeholder='Type "delete everything" to confirm' />
        )}
        {found && (
          <div className="rounded-lg bg-zinc-50 p-3 text-xs dark:bg-zinc-800/50">
            <p className="font-medium">
              {found.runs === 0
                ? "Nothing matches."
                : `${found.runs} ${found.runs === 1 ? "run" : "runs"} of ${found.commands} unique ${found.commands === 1 ? "command" : "commands"} will be deleted`}
            </p>
            {found.samples.length > 0 && (
              <ul className="mt-1 space-y-0.5 font-mono text-zinc-600 dark:text-zinc-400">
                {found.samples.map((s) => (
                  <li key={s} className="truncate" title={s}>
                    {s}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        {message && <p className={`text-sm ${message.ok ? "text-emerald-700 dark:text-emerald-400" : "text-red-600 dark:text-red-400"}`}>{message.text}</p>}
        <button
          type="button"
          onClick={run}
          disabled={!writable || !armed || busy}
          className="rounded-lg bg-red-600 px-4 py-1.5 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-50"
        >
          {busy ? "Deleting…" : "Delete"}
        </button>
      </div>
    </section>
  );
}
