<script lang="ts">
	// Stage timeline built from the run's progress (state and pages done / total per stage), on top of the
	// document's stage rows (labels, counts, seconds, messages).
	import type { Run, StageRow } from '$lib/api';
	import ProgressBar from '$lib/components/eidos/ProgressBar.svelte';
	import { formatSeconds, formatValue, humanize } from '$lib/components/eidos/util';

	let { stages = [], run = null }: { stages: StageRow[]; run?: Run | null } = $props();

	type UiState = 'pending' | 'running' | 'done' | 'failed' | 'paused' | 'stale';
	type Row = {
		name: string;
		label: string;
		state: UiState;
		done: number | null;
		failed: number | null;
		total: number | null;
		seconds: number | null;
		counts: string;
		message: string | null;
	};

	const norm = (s: string | null | undefined): UiState | null => {
		switch ((s ?? '').toLowerCase()) {
			case 'running':
				return 'running';
			case 'done':
			case 'completed':
			case 'complete':
				return 'done';
			case 'failed':
			case 'error':
				return 'failed';
			case 'paused':
			case 'pausing':
				return 'paused';
			case 'killed':
			case 'interrupted':
			case 'stale':
				return 'stale';
			case 'pending':
			case 'queued':
			case 'skipped':
				return 'pending';
			default:
				return null;
		}
	};

	const countText = (c: Record<string, unknown> | null) =>
		Object.entries(c ?? {})
			.filter(([k, v]) => k !== 'seconds' && v !== null && v !== undefined && typeof v !== 'object')
			.map(([k, v]) => `${humanize(k).toLowerCase()}: ${formatValue(v)}`)
			.join(' · ');

	const rows = $derived.by((): Row[] => {
		const prog = run?.progress?.stages ?? {};
		const byName = new Map(stages.map((s) => [s.name, s]));
		const names = [...[...stages].sort((a, b) => a.order - b.order).map((s) => s.name)];
		for (const n of Object.keys(prog)) if (!byName.has(n)) names.push(n);
		return names.map((name) => {
			const s = byName.get(name);
			const p = prog[name];
			let state: UiState = norm(p?.state) ?? norm(s?.state) ?? 'pending';
			if (run && run.current_stage === name) {
				if (run.state === 'running' || run.state === 'pausing') state = 'running';
				else if (run.state === 'paused') state = 'paused';
				else if (run.state === 'killed' || run.state === 'killing') state = 'stale';
				else if (run.state === 'failed') state = 'failed';
			}
			if (run?.completed_stages?.includes(name)) state = 'done';
			return {
				name,
				label: p?.label || s?.label || name.replace(/_/g, ' '),
				state,
				done: p?.done ?? s?.pages_done ?? null,
				failed: p?.failed ?? s?.pages_failed ?? null,
				total: p?.total ?? null,
				seconds: s?.seconds ?? null,
				counts: countText(s?.counts ?? null),
				message: s?.message ?? null
			};
		});
	});

	const DOT: Record<UiState, string> = {
		pending: 'border-base-300 text-base-400 dark:border-base-600',
		running: 'border-sky-500 text-sky-500',
		done: 'border-emerald-500 bg-emerald-500 text-white',
		failed: 'border-red-500 bg-red-500 text-white',
		paused: 'border-amber-500 text-amber-500',
		stale: 'border-base-400 text-base-500'
	};
	const LABEL: Record<UiState, string> = {
		pending: 'Not run',
		running: 'Running',
		done: 'Done',
		failed: 'Failed',
		paused: 'Paused',
		stale: 'Interrupted'
	};
</script>

<ol>
	{#each rows as s, i (s.name)}
		<li class="relative flex gap-3 pb-4 last:pb-0">
			{#if i < rows.length - 1}
				<span
					class="absolute top-6 bottom-0 left-[11px] w-px {s.state === 'done'
						? 'bg-emerald-500/50'
						: 'bg-base-200 dark:bg-base-750'}"
				></span>
			{/if}
			<span
				class="relative z-10 mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full border-2 bg-base-0 dark:bg-base-900 {DOT[
					s.state
				]}"
			>
				{#if s.state === 'done'}
					<svg viewBox="0 0 20 20" class="size-3.5" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 10.5l3.2 3.2L15 7" /></svg>
				{:else if s.state === 'failed'}
					<svg viewBox="0 0 20 20" class="size-3" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><path d="M6 6l8 8M14 6l-8 8" /></svg>
				{:else if s.state === 'running'}
					<span class="size-3 animate-spin rounded-full border-2 border-current border-t-transparent"></span>
				{:else if s.state === 'paused'}
					<svg viewBox="0 0 20 20" class="size-3" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><path d="M7.5 5v10M12.5 5v10" /></svg>
				{:else if s.state === 'stale'}
					<span class="text-xs leading-none font-bold">!</span>
				{:else}
					<span class="size-1.5 rounded-full bg-current"></span>
				{/if}
			</span>
			<div class="min-w-0 flex-1">
				<div class="flex flex-wrap items-baseline gap-x-2">
					<span class="font-medium">{s.label}</span>
					<span class="text-xs {s.state === 'failed'
							? 'text-red-600 dark:text-red-300'
							: s.state === 'running'
								? 'text-sky-600 dark:text-sky-300'
								: s.state === 'paused'
									? 'text-amber-600 dark:text-amber-300'
									: 'text-base-500'}">{LABEL[s.state]}</span
					>
					{#if s.seconds !== null}
						<span class="text-xs text-base-500">· {formatSeconds(s.seconds)}</span>
					{/if}
				</div>
				{#if s.total}
					<div class="mt-1 flex items-center gap-2">
						<ProgressBar
							value={(s.done ?? 0) / s.total}
							tone={s.failed ? 'red' : s.state === 'running' ? 'blue' : s.state === 'paused' ? 'amber' : 'teal'}
							className="h-1"
						/>
						<span class="shrink-0 text-xs text-base-500 tabular-nums"
							>{s.done ?? 0}/{s.total}{#if s.failed}<span class="text-red-600 dark:text-red-300"> · {s.failed} failed</span>{/if}</span
						>
					</div>
				{:else if s.done || s.failed}
					<div class="text-xs text-base-500">
						pages done: {s.done ?? 0}{#if s.failed}
							· <span class="text-red-600 dark:text-red-300">failed: {s.failed}</span>{/if}
					</div>
				{/if}
				{#if s.counts}
					<div class="truncate text-xs text-base-500" title={s.counts}>{s.counts}</div>
				{/if}
				{#if s.message}
					<div class="mt-0.5 text-xs break-words whitespace-pre-wrap {s.state === 'failed' ? 'text-red-600 dark:text-red-300' : 'text-base-500'}">
						{s.message}
					</div>
				{/if}
			</div>
		</li>
	{/each}
</ol>
