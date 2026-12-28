// Small shared helpers for the Eidos screens.
import { writable } from 'svelte/store';
import { getConfig, type EidosConfig } from '$lib/api';

export { humanize } from './graph/kg';

export const formatBytes = (n: number): string => {
	if (!Number.isFinite(n)) return '';
	if (n < 1024) return `${n} B`;
	if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
	if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
	return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
};

export const formatDate = (s: string | null | undefined): string => {
	if (!s) return '';
	const d = new Date(s);
	if (Number.isNaN(d.getTime())) return String(s);
	return d.toLocaleString(undefined, {
		year: 'numeric',
		month: 'short',
		day: '2-digit',
		hour: '2-digit',
		minute: '2-digit'
	});
};

export const formatSeconds = (s: number | null | undefined): string => {
	if (s === null || s === undefined || !Number.isFinite(Number(s))) return '';
	const v = Number(s);
	if (v < 60) return `${v.toFixed(v < 10 ? 1 : 0)} s`;
	const m = Math.floor(v / 60);
	const r = Math.round(v % 60);
	if (m < 60) return `${m} min ${r} s`;
	return `${Math.floor(m / 60)} h ${m % 60} min`;
};

export const formatValue = (v: unknown): string => {
	if (v === null || v === undefined) return '';
	if (typeof v === 'number')
		return Number.isInteger(v) ? v.toLocaleString() : String(+v.toFixed(3));
	if (typeof v === 'boolean') return v ? 'yes' : 'no';
	if (typeof v === 'object') {
		const s = JSON.stringify(v);
		return s.length > 300 ? `${s.slice(0, 300)}…` : s;
	}
	return String(v);
};

export type Tone = 'green' | 'amber' | 'red' | 'blue' | 'gray';

export const TONE_CLASS: Record<Tone, string> = {
	green: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
	amber: 'bg-amber-500/15 text-amber-700 dark:text-amber-300',
	red: 'bg-red-500/15 text-red-700 dark:text-red-300',
	blue: 'bg-sky-500/15 text-sky-700 dark:text-sky-300',
	gray: 'bg-base-500/15 text-base-700 dark:text-base-300'
};

/** Version status -> label + tone. A status equal to a stage name means "processing reached that stage". */
export const statusInfo = (
	status: string | null | undefined,
	running: boolean,
	stages: { name: string; label: string }[] = []
): { label: string; tone: Tone } => {
	const s = (status ?? '').toLowerCase();
	const stage = stages.find((x) => x.name === s);
	if (running) return { label: stage ? `Running · ${stage.label}` : 'Running', tone: 'blue' };
	if (s === 'ready' || s === 'done' || s === 'processed') return { label: 'Ready', tone: 'green' };
	if (s === 'needs_review') return { label: 'Needs review', tone: 'amber' };
	if (s === 'failed' || s === 'error') return { label: 'Failed', tone: 'red' };
	if (s === 'registered' || s === 'new' || s === 'pending' || s === 'uploaded')
		return { label: 'Not processed', tone: 'gray' };
	if (stage) return { label: `Stopped at ${stage.label}`, tone: 'amber' };
	return { label: s ? s.replace(/_/g, ' ') : 'Unknown', tone: 'gray' };
};

// ---------------------------------------------------------------------------------------------- config cache
export const eidosConfig = writable<EidosConfig | null>(null);
let configPromise: Promise<EidosConfig | null> | null = null;

/** /api/config, fetched once per API base (call again with force after the base changes). */
export const loadEidosConfig = (force = false): Promise<EidosConfig | null> => {
	if (!configPromise || force) {
		configPromise = getConfig()
			.then((c) => {
				eidosConfig.set(c);
				return c;
			})
			.catch(() => {
				configPromise = null;
				return null;
			});
	}
	return configPromise;
};

// ---------------------------------------------------------------------------------------------- last document
const LAST_VID_KEY = 'eidos.lastVid';
export const rememberVid = (vid: string) => {
	try {
		localStorage.setItem(LAST_VID_KEY, vid);
	} catch {
		/* ignore */
	}
};
export const lastVid = (): string | null => {
	try {
		return localStorage.getItem(LAST_VID_KEY);
	} catch {
		return null;
	}
};
