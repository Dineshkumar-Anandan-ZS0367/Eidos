<script lang="ts">
	// Files sent with a user message, shown above the bubble (right-aligned), each with its live run ring.
	import { libraryHref, RUN_STATE_LABEL, runPct, type ChatAttachment } from '$lib/api';
	import { runCache } from '$lib/stores/runs';
	import FileTile from './FileTile.svelte';
	import { kindOf } from './types';

	let { attachments = [] }: { attachments: ChatAttachment[] } = $props();
</script>

<div class="flex flex-wrap justify-end gap-2">
	{#each attachments as a (a.id || a.version_id)}
		{@const run = a.run?.id ? { ...a.run, ...($runCache[a.run.id] ?? {}) } : a.run}
		{@const pct = runPct(run)}
		<a
			href={libraryHref(a.version_id)}
			class="flex w-60 max-w-full items-center gap-2.5 rounded-2xl border border-base-200 p-2 pr-3 transition hover:bg-base-50 dark:border-base-750 dark:hover:bg-base-850"
			title="Open processing"
		>
			<FileTile
				kind={kindOf(a.filename)}
				state={run?.state ?? (a.status === 'ready' || a.status === 'needs_review' ? 'completed' : null)}
				{pct}
			/>
			<span class="min-w-0 flex-1">
				<span class="block truncate text-sm font-medium">{a.filename}</span>
				<span class="block truncate text-xs text-base-500">
					{a.pages ? `${a.pages} pages · ` : ''}{run?.state
						? run.state === 'running'
							? `Processing ${Math.round(pct)}%`
							: RUN_STATE_LABEL[run.state]
						: (a.status ?? '').replace(/_/g, ' ')}
				</span>
			</span>
		</a>
	{/each}
</div>
