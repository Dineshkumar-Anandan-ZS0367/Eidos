<script lang="ts">
	// Pause / Resume / Kill buttons for one run (only the allowed ones are enabled).
	import { runCan, type Run } from '$lib/api';
	import { runCache } from '$lib/stores/runs';
	import Icon from '$lib/components/ui/Icon.svelte';
	import { runAction, type RunVerb } from './actions';

	let {
		run,
		compact = false,
		onChanged
	}: { run: Run | null | undefined; compact?: boolean; onChanged?: (r: Run | null) => void } = $props();

	const r = $derived(run?.id && $runCache[run.id] ? ({ ...run, ...$runCache[run.id] } as Run) : run);
	const can = $derived(runCan(r));
	let busy = $state<RunVerb | null>(null);

	const act = async (verb: RunVerb) => {
		if (!r) return;
		busy = verb;
		const out = await runAction(r, verb);
		busy = null;
		if (out) onChanged?.(out);
	};

	const btn = $derived(
		compact
			? 'inline-flex items-center justify-center rounded-lg p-1.5 text-base-600 transition hover:bg-base-100 disabled:opacity-30 dark:text-base-300 dark:hover:bg-base-800'
			: 'inline-flex items-center gap-1.5 rounded-full border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 disabled:opacity-40 dark:border-base-750 dark:hover:bg-base-800'
	);
</script>

{#if r}
	<div class="inline-flex items-center gap-1">
		{#if can.resume}
			<button class={btn} disabled={!!busy} title="Resume" aria-label="Resume" onclick={() => act('resume')}>
				<Icon name="play" class="size-3.5" />{#if !compact}Resume{/if}
			</button>
		{:else}
			<button
				class={btn}
				disabled={!can.pause || !!busy}
				title="Pause"
				aria-label="Pause"
				onclick={() => act('pause')}
			>
				<Icon name="pause" class="size-3.5" />{#if !compact}Pause{/if}
			</button>
		{/if}
		<button
			class="{btn} hover:!bg-red-500/10 hover:text-red-600 dark:hover:text-red-400"
			disabled={!can.kill || !!busy}
			title="Kill"
			aria-label="Kill"
			onclick={() => act('kill')}
		>
			<Icon name="square" class="size-3.5" />{#if !compact}Kill{/if}
		</button>
	</div>
{/if}
