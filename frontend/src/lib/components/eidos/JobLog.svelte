<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Live log tail of a background job (auto-scrolls while you are at the bottom).
	import { tick } from 'svelte';
	import type { Job } from '$lib/api';
	import { formatDate } from './util';


	let { job = null, lines = [] }: { job?: Job | null; lines?: string[] } = $props();

	let box: HTMLPreElement;
	let stick = true;

	$effect(() => {
		void lines;
		if (stick) tick().then(() => box && (box.scrollTop = box.scrollHeight));
	});
</script>

<div class="flex h-full min-h-0 flex-col rounded-2xl border border-base-100 dark:border-base-800">
	<div
		class="flex items-center gap-2 border-b border-base-100 px-3 py-1.5 text-xs dark:border-base-800"
	>
		<span class="font-medium">{$i18n.t('Log')}</span>
		{#if job}
			<span class="text-base-500"
				>{job.label ?? ''} · {job.state}{job.exit_code !== null && job.exit_code !== undefined
					? ` (exit ${job.exit_code})`
					: ''} · {formatDate(job.started_at)}</span
			>
		{/if}
	</div>
	{#if job?.command}
		<div
			class="truncate border-b border-base-100 px-3 py-1 font-mono text-[11px] text-base-500 dark:border-base-800"
			title={job.command}
		>
			$ {job.command}
		</div>
	{/if}
	<pre
		bind:this={box}
		onscroll={() => (stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 24)}
		class="min-h-[16rem] flex-1 overflow-auto whitespace-pre-wrap break-all bg-base-50 px-3 py-2 font-mono text-[11px] leading-relaxed dark:bg-base-950">{lines.length
			? lines.join('\n')
			: job
				? $i18n.t('(no output yet)')
				: $i18n.t('No background runs for this document yet.')}</pre>
</div>
