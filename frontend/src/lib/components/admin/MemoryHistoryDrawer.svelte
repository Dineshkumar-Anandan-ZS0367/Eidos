<script lang="ts">
	// History drawer of one memory note: where it came from (source + refs), who reviewed it, and every version
	// (create / confirm / approve / reject / disable / enable / edit, with the comment and the text before an edit).
	import { MEMORY_SCOPE_LABEL, MEMORY_SOURCE_LABEL, type MemoryEntry } from '$lib/api/memory';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import { STATUS_TONE } from './memory';

	let { entry, onClose }: { entry: MemoryEntry; onClose: () => void } = $props();

	const when = (s: string | null | undefined) => (s ? new Date(s).toLocaleString() : '');
	const history = $derived([...(entry.history ?? [])].reverse());
	const refs = $derived(entry.source?.refs && Object.keys(entry.source.refs).length ? entry.source.refs : null);
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && onClose()} />

<div class="fixed inset-0 z-[90] bg-black/20 dark:bg-black/40" role="presentation" onpointerdown={onClose}></div>
<div
	class="fixed top-0 right-0 z-[95] flex h-dvh w-full max-w-[32rem] flex-col bg-base-0 shadow-2xl outline-none dark:bg-base-850"
	role="dialog"
	aria-modal="true"
	aria-label="Memory note history"
>
	<div class="flex items-center gap-2 border-b border-base-100 px-4 py-3 dark:border-base-750">
		<div class="min-w-0 flex-1">
			<div class="flex items-center gap-2">
				<span class="truncate text-sm font-medium">{entry.topic}</span>
				<StatusBadge label={entry.status} tone={STATUS_TONE[entry.status] ?? 'gray'} />
			</div>
			<div class="truncate text-xs text-base-500">
				{MEMORY_SCOPE_LABEL[entry.scope_kind] ?? entry.scope_kind} · {entry.scope_label ?? entry.scope_key}
			</div>
		</div>
		<button class="rounded-lg p-1.5 text-base-500 hover:bg-base-100 dark:hover:bg-base-750" aria-label="Close" onclick={onClose}
			><Icon name="x" /></button
		>
	</div>

	<div class="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4 text-sm">
		<div class="rounded-2xl bg-base-50 p-3 whitespace-pre-wrap dark:bg-base-900/60">{entry.content}</div>

		<dl class="grid grid-cols-[8rem_1fr] gap-x-3 gap-y-1 text-xs">
			<dt class="text-base-500">Source</dt>
			<dd>{MEMORY_SOURCE_LABEL[entry.source?.kind ?? ''] ?? entry.source?.kind ?? '—'}</dd>
			{#if entry.source?.reason_code}
				<dt class="text-base-500">Reason</dt>
				<dd>{entry.source.reason_code}</dd>
			{/if}
			<dt class="text-base-500">Created by</dt>
			<dd>{entry.created_by ?? '—'} · {when(entry.created_at)}</dd>
			<dt class="text-base-500">Reviewed by</dt>
			<dd>{entry.reviewed_by ? `${entry.reviewed_by} · ${when(entry.reviewed_at)}` : '—'}</dd>
			{#if entry.review_comment}
				<dt class="text-base-500">Last comment</dt>
				<dd>{entry.review_comment}</dd>
			{/if}
			<dt class="text-base-500">Proposed / seen</dt>
			<dd>{entry.hits}×</dd>
			<dt class="text-base-500">Version</dt>
			<dd>{entry.version}</dd>
			<dt class="text-base-500">Scope key</dt>
			<dd class="font-mono break-all">{entry.scope_key}</dd>
		</dl>

		{#if refs}
			<div>
				<div class="mb-1 text-xs font-medium text-base-500">Where it came from</div>
				<pre class="overflow-x-auto rounded-xl bg-base-50 p-3 text-xs whitespace-pre-wrap break-words dark:bg-base-900">{JSON.stringify(
						refs,
						null,
						2
					)}</pre>
			</div>
		{/if}

		<div>
			<div class="mb-2 text-xs font-medium text-base-500">History</div>
			<ol class="space-y-2">
				{#each history as h, i (i)}
					<li class="rounded-xl border border-base-150 px-3 py-2 dark:border-base-750">
						<div class="flex flex-wrap items-center gap-2 text-xs">
							<span class="font-mono text-base-500">v{h.version}</span>
							<span class="font-medium">{h.action}</span>
							<StatusBadge label={String(h.status)} tone={STATUS_TONE[h.status as keyof typeof STATUS_TONE] ?? 'gray'} />
							<span class="ml-auto text-base-500">{h.actor} · {when(h.at)}</span>
						</div>
						{#if h.comment}<div class="mt-1 text-xs">“{h.comment}”</div>{/if}
						{#if h.previous}
							<div class="mt-1 text-xs text-base-500">Before: <span class="line-through">{h.previous}</span></div>
						{/if}
					</li>
				{:else}
					<li class="text-xs text-base-500">No history recorded.</li>
				{/each}
			</ol>
		</div>
	</div>
</div>
