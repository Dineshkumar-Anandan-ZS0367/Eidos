<script lang="ts">
	// A file in the composer: icon with the live run ring, name, pages and state; click opens the run; ✕ removes.
	import { RUN_STATE_LABEL, libraryHref, runPct, type RunState } from '$lib/api';
	import { runCache } from '$lib/stores/runs';
	import Icon from '$lib/components/ui/Icon.svelte';
	import FileTile from './FileTile.svelte';
	import type { ComposerItem } from './types';

	let {
		item,
		onRemove,
		disabled = false
	}: { item: ComposerItem; onRemove?: () => void; disabled?: boolean } = $props();

	const att = $derived(item.attachment);
	const run = $derived(
		att?.run?.id ? { ...att.run, ...($runCache[att.run.id] ?? {}) } : (att?.run ?? null)
	);
	const ring = $derived<RunState | 'uploading' | 'staged' | 'error' | null>(
		item.phase === 'uploading'
			? 'uploading'
			: item.phase === 'error'
				? 'error'
				: item.phase === 'staged'
					? 'staged'
					: (run?.state ?? (att?.status === 'ready' || att?.status === 'needs_review' ? 'completed' : null))
	);
	const pct = $derived(item.phase === 'uploading' ? (item.progress ?? 0) * 100 : runPct(run));
	const sub = $derived.by(() => {
		if (item.phase === 'staged') return item.versionId ? 'From library' : item.kind === 'image' ? 'Image' : 'PDF';
		if (item.phase === 'uploading' && item.versionId) return 'Attaching…';
		if (item.phase === 'uploading') return `Uploading ${Math.round((item.progress ?? 0) * 100)}%`;
		if (item.phase === 'error') return item.error || 'Upload failed';
		const pages = att?.pages ? `${att.pages} p. · ` : '';
		if (run?.state === 'running') return `${pages}Processing ${Math.round(pct)}%`;
		if (run?.state) return `${pages}${RUN_STATE_LABEL[run.state] ?? run.state}`;
		return `${pages}${att?.status === 'ready' ? 'Ready' : (att?.status ?? 'Attached').replace(/_/g, ' ')}`;
	});
	const href = $derived(att?.version_id ? libraryHref(att.version_id) : undefined);
</script>

<div
	class="group sk-card relative flex w-60 max-w-full items-center gap-2.5 p-2 pr-3"
>
	<svelte:element
		this={href ? 'a' : 'div'}
		{href}
		class="flex min-w-0 flex-1 items-center gap-2.5"
		title={href ? 'Open processing' : item.name}
	>
		<FileTile kind={item.kind} state={ring} {pct} />
		<span class="min-w-0 flex-1">
			<span class="block truncate text-sm font-medium">{item.name}</span>
			<span
				class="block truncate text-xs {item.phase === 'error' || run?.state === 'failed'
					? 'text-red-600 dark:text-red-400'
					: 'text-base-500'}">{sub}</span
			>
		</span>
	</svelte:element>
	{#if onRemove}
		<button
			class="sk-raised sk-focusable absolute -top-2 -right-2 flex size-6 items-center justify-center rounded-full opacity-0 transition group-focus-within:opacity-100 group-hover:opacity-100 focus-visible:opacity-100 pointer-coarse:size-9 pointer-coarse:opacity-100"
			aria-label="Remove {item.name}"
			{disabled}
			onclick={onRemove}><Icon name="x" class="size-3" strokeWidth={2.4} /></button
		>
	{/if}
</div>
