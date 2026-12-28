// Live run state for the whole app: the active runs (sidebar badge, Activity) and any run the screen is
// watching (attachment rings, project files). One poller: every 2 s while something is live, else every 15 s.
import { derived, get, writable } from 'svelte/store';
import { getRun, isTerminal, listRuns, LIVE_RUN_STATES, type Run, type RunLite } from '$lib/api';

/** Runs the API reports as active (`GET /api/runs?active=true`). */
export const activeRuns = writable<Run[]>([]);
/** Latest known state of every run seen, by id. */
export const runCache = writable<Record<string, Run | RunLite>>({});
export const liveRunCount = derived(
	activeRuns,
	($r) => $r.filter((r) => LIVE_RUN_STATES.includes(r.state)).length
);

const watched = new Set<string>();
let timer: ReturnType<typeof setTimeout> | null = null;
let started = false;
let busy = false;

const merge = (rows: (Run | RunLite)[]) => {
	if (!rows.length) return;
	runCache.update((c) => {
		const next = { ...c };
		for (const r of rows) if (r?.id) next[r.id] = { ...(next[r.id] ?? {}), ...r } as Run;
		return next;
	});
};

const poll = async () => {
	if (busy) return;
	busy = true;
	if (timer) clearTimeout(timer);
	timer = null;
	let anyLive = false;
	try {
		const rows = await listRuns({ active: true });
		activeRuns.set(rows);
		merge(rows);
		anyLive = rows.some((r) => !isTerminal(r.state));
		// a watched run that left the active list has ended (or paused): fetch it once for its final state
		const activeIds = new Set(rows.map((r) => r.id));
		const cache = get(runCache);
		const stale = [...watched].filter((id) => !activeIds.has(id) && !isTerminal(cache[id]?.state));
		const fetched = await Promise.all(stale.map((id) => getRun(id).catch(() => null)));
		const ok = fetched.filter((r): r is NonNullable<typeof r> => !!r);
		merge(ok.map(({ events: _e, log_tail: _l, ...r }) => r));
		for (const r of ok) if (isTerminal(r.state) || r.state === 'paused') watched.delete(r.id);
	} catch {
		/* the API may be down or not yet have /api/runs; keep the last values */
	} finally {
		busy = false;
	}
	if (started) timer = setTimeout(poll, anyLive || watched.size ? 2000 : 15000);
};

/** Start the shared poller (from the root layout). Returns a stop function. */
export const startRunPolling = () => {
	started = true;
	poll();
	return () => {
		started = false;
		if (timer) clearTimeout(timer);
		timer = null;
	};
};

/** Poll now (after an action such as pause, or an upload that started runs). */
export const refreshRuns = () => poll();

/** Follow these runs until they end (attachment rings, project files). */
export const watchRuns = (runs: (Run | RunLite | null | undefined)[]) => {
	const fresh = runs.filter((r): r is Run | RunLite => !!r?.id);
	merge(fresh);
	let added = false;
	for (const r of fresh)
		if (!isTerminal(r.state) && !watched.has(r.id)) {
			watched.add(r.id);
			added = true;
		}
	if (added) poll();
};
