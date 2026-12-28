<script lang="ts">
	// Ring + state label (+ % and step while running). Uses the shared poller's fresher copy when there is one.
	import { RUN_STATE_LABEL, runPct, type Run, type RunLite } from '$lib/api';
	import { runCache } from '$lib/stores/runs';
	import RunRing from '$lib/components/ui/RunRing.svelte';

	let {
		run,
		showStage = false,
		href,
		size = 'sm'
	}: {
		run: Run | RunLite | null | undefined;
		showStage?: boolean;
		href?: string;
		size?: 'sm' | 'md';
	} = $props();

	const r = $derived(run?.id && $runCache[run.id] ? { ...run, ...$runCache[run.id] } : run);
	const pct = $derived(r ? runPct(r as Run) : 0);
	const stage = $derived((r as Run | undefined)?.current_stage ?? null);
	const label = $derived(
		r
			? `${RUN_STATE_LABEL[r.state] ?? r.state}${r.state === 'running' ? ` ${Math.round(pct)}%` : ''}`
			: 'Not processed'
	);
	const stageLabel = $derived(
		stage ? ((r as Run).progress?.stages?.[stage]?.label ?? stage.replace(/_/g, ' ')) : ''
	);
</script>

<svelte:element
	this={href ? 'a' : 'span'}
	{href}
	class="inline-flex max-w-full items-center gap-1.5 whitespace-nowrap rounded-full {size === 'md'
		? 'px-2.5 py-1 text-sm'
		: 'px-2 py-0.5 text-xs'} bg-base-100 text-base-700 dark:bg-base-800 dark:text-base-200 {href
		? 'transition hover:bg-base-150 dark:hover:bg-base-750'
		: ''}"
	title={(r as Run | undefined)?.error || label}
>
	<RunRing state={r?.state ?? null} {pct} size={size === 'md' ? 16 : 14} />
	<span>{label}</span>
	{#if showStage && stageLabel && (r?.state === 'running' || r?.state === 'pausing')}
		<span class="truncate text-base-500">· {stageLabel}</span>
	{/if}
</svelte:element>
