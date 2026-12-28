// Pipeline runs (docs/WORKSPACE_CONTRACTS.md, Agent R): background processing that can be paused, resumed
// and killed. A run freezes its document version.
import { qs, request, type ProcessRequest } from './index';

export type RunState =
	| 'queued'
	| 'running'
	| 'pausing'
	| 'paused'
	| 'killing'
	| 'killed'
	| 'completed'
	| 'failed';

export type RunStageProgress = {
	label?: string | null;
	state?: string | null;
	done?: number | null;
	failed?: number | null;
	total?: number | null;
};

export type Run = {
	id: string;
	version_id: string;
	filename?: string | null;
	project_id?: string | null;
	preset?: string | null;
	stages?: string[] | null;
	state: RunState;
	control_request?: 'pause' | 'kill' | null;
	current_stage?: string | null;
	completed_stages?: string[] | null;
	/** pct is 0..100. */
	progress?: { pct?: number | null; stages?: Record<string, RunStageProgress> | null } | null;
	attempt?: number | null;
	created_at?: string | null;
	started_at?: string | null;
	paused_at?: string | null;
	finished_at?: string | null;
	error?: string | null;
	can?: { pause: boolean; resume: boolean; kill: boolean } | null;
	frozen_at?: string | null;
};

export type RunEvent = {
	id?: string | number;
	event: string;
	stage?: string | null;
	detail?: unknown;
	at: string;
};

export type RunDetail = Run & { events?: RunEvent[]; log_tail?: string[] };

/** The small run summary carried by chat attachments: {id, state, pct}. */
export type RunLite = { id: string; state: RunState; pct?: number | null };

export type RunFilter = {
	state?: RunState | '';
	version_id?: string;
	project_id?: string;
	active?: boolean;
};

const enc = encodeURIComponent;

export const listRuns = async (f: RunFilter = {}): Promise<Run[]> => {
	const r = await request<Run[] | { runs: Run[] }>(
		`/api/runs${qs({
			state: f.state || undefined,
			version_id: f.version_id,
			project_id: f.project_id,
			active: f.active ? true : undefined
		})}`
	);
	return Array.isArray(r) ? r : (r?.runs ?? []);
};

export const getRun = (id: string) => request<RunDetail>(`/api/runs/${enc(id)}`);

export const pauseRun = (id: string) => request<Run>(`/api/runs/${enc(id)}/pause`, { method: 'POST' });
export const resumeRun = (id: string) =>
	request<Run>(`/api/runs/${enc(id)}/resume`, { method: 'POST' });
export const killRun = (id: string) => request<Run>(`/api/runs/${enc(id)}/kill`, { method: 'POST' });

/** Start a run for one version (409 when one is already active). */
export const createRun = (vid: string, body: ProcessRequest) =>
	request<Run>(`/api/documents/${enc(vid)}/runs`, { method: 'POST', body: JSON.stringify(body) });

// ------------------------------------------------------------------------------------------- helpers
export const TERMINAL_RUN_STATES: RunState[] = ['completed', 'failed', 'killed'];
/** States in which work is happening or about to (the live badge counts these). */
export const LIVE_RUN_STATES: RunState[] = ['queued', 'running', 'pausing', 'killing'];

export const isTerminal = (s: RunState | null | undefined) =>
	!!s && TERMINAL_RUN_STATES.includes(s);
export const isLive = (s: RunState | null | undefined) => !!s && LIVE_RUN_STATES.includes(s);
/** Live or paused: the version is busy (no new run, no delete). */
export const isActiveRun = (s: RunState | null | undefined) => isLive(s) || s === 'paused';

/** Allowed transitions: the API's `can`, or the documented rules when it is missing. */
export const runCan = (r: Pick<Run, 'state' | 'can'> | null | undefined) => {
	if (!r) return { pause: false, resume: false, kill: false };
	if (r.can) return r.can;
	const s = r.state;
	return {
		pause: s === 'running' || s === 'queued',
		resume: s === 'paused' || s === 'killed' || s === 'failed',
		kill: s === 'queued' || s === 'running' || s === 'pausing' || s === 'paused'
	};
};

export const runPct = (r: { progress?: Run['progress']; pct?: number | null; state?: RunState } | null) => {
	if (!r) return 0;
	if (r.state === 'completed') return 100;
	const v = r.progress?.pct ?? r.pct ?? 0;
	return Math.max(0, Math.min(100, Number(v) || 0));
};

export const RUN_STATE_LABEL: Record<RunState, string> = {
	queued: 'Queued',
	running: 'Running',
	pausing: 'Pausing…',
	paused: 'Paused',
	killing: 'Stopping…',
	killed: 'Killed',
	completed: 'Done',
	failed: 'Failed'
};
