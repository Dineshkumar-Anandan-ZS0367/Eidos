// Pause / resume / kill / re-run with toasts, a kill confirmation and a refresh of the shared run state.
import { get } from 'svelte/store';
import {
	createRun,
	EidosApiError,
	killRun,
	pauseRun,
	resumeRun,
	type ProcessPreset,
	type Run,
	type RunLite
} from '$lib/api';
import { runCache, refreshRuns, watchRuns } from '$lib/stores/runs';
import { confirmAction } from '$lib/stores/confirm';
import { toast } from '$lib/stores/toast';

export type RunVerb = 'pause' | 'resume' | 'kill';

/** The freshest copy of a run: the shared poller's, else the one given. */
export const freshRun = <T extends Run | RunLite>(r: T | null | undefined): T | null => {
	if (!r?.id) return r ?? null;
	const c = get(runCache)[r.id];
	return c ? ({ ...r, ...c } as T) : r;
};

export const runAction = async (
	run: Pick<Run, 'id'> & { filename?: string | null },
	verb: RunVerb
): Promise<Run | null> => {
	if (verb === 'kill') {
		const ok = await confirmAction({
			title: 'Kill this run?',
			message: `Processing of “${run.filename || 'this document'}” stops now. Pages already done are kept; Resume continues from the interrupted step.`,
			confirmLabel: 'Kill run'
		});
		if (!ok) return null;
	}
	try {
		const fn = verb === 'pause' ? pauseRun : verb === 'resume' ? resumeRun : killRun;
		const r = await fn(run.id);
		if (r?.id) watchRuns([r]);
		toast.success(
			verb === 'pause' ? 'Pause requested' : verb === 'resume' ? 'Run resumed' : 'Kill requested'
		);
		refreshRuns();
		return r ?? null;
	} catch (e) {
		if (e instanceof EidosApiError && e.status === 409)
			toast.info(`Cannot ${verb} now: ${e.message}`);
		else toast.error(`${verb[0].toUpperCase()}${verb.slice(1)}: ${(e as Error).message}`);
		return null;
	}
};

export const startRun = async (
	vid: string,
	preset: ProcessPreset,
	name?: string | null
): Promise<Run | null> => {
	try {
		const r = await createRun(vid, { preset, force: preset === 'retry' ? true : undefined });
		if (r?.id) watchRuns([r]);
		toast.success(`Processing started${name ? `: ${name}` : ''}`);
		refreshRuns();
		return r ?? null;
	} catch (e) {
		if (e instanceof EidosApiError && e.status === 409)
			toast.info('A run is already active for this document.');
		else toast.error(`Process: ${(e as Error).message}`);
		return null;
	}
};

export const FROZEN_TIP = 'Frozen: processing in background (input locked)';
