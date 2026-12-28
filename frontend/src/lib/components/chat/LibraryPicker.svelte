<script lang="ts">
	// "Add from library": pick one document; the chat then answers from it (its scope).
	import { listDocuments, type DocumentRow } from '$lib/api';
	import Modal from '$lib/components/ui/Modal.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import FileTile from './FileTile.svelte';
	import { kindOf } from './types';
	import { FROZEN_TIP } from '$lib/components/runs/actions';

	let {
		show = $bindable(false),
		selected = null,
		title = 'Add from library',
		allowAll = true,
		onPick
	}: {
		show?: boolean;
		selected?: string | null;
		title?: string;
		/** Offer "All documents" (scope picking). */
		allowAll?: boolean;
		onPick: (d: DocumentRow | null) => void;
	} = $props();

	let docs = $state<DocumentRow[]>([]);
	let loading = $state(false);
	let error = $state('');
	let q = $state('');

	$effect(() => {
		if (!show) return;
		q = '';
		loading = true;
		listDocuments()
			.then((d) => {
				docs = d ?? [];
				error = '';
			})
			.catch((e) => (error = (e as Error).message))
			.finally(() => (loading = false));
	});

	const shown = $derived(
		q.trim()
			? docs.filter((d) =>
					`${d.title ?? ''} ${d.filename}`.toLowerCase().includes(q.trim().toLowerCase())
				)
			: docs
	);
	const ready = (d: DocumentRow) => d.status === 'ready' || d.status === 'needs_review';
</script>

<Modal bind:show {title} size="max-w-xl">
	<div class="space-y-3 pt-1">
		<div class="flex items-center gap-2 rounded-full border border-base-200 px-3 py-1.5 dark:border-base-750">
			<Icon name="search" class="size-4 text-base-400" />
			<input
				bind:value={q}
				class="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-base-400"
				placeholder="Filter documents"
			/>
		</div>
		{#if loading}
			<div class="py-8"><Spinner className="size-5" /></div>
		{:else if error}
			<div class="text-sm text-red-600 dark:text-red-300">{error}</div>
		{:else if !shown.length}
			<div class="py-8 text-center text-sm text-base-500">
				{docs.length ? 'No documents match.' : 'The library is empty. Upload files with “+”.'}
			</div>
		{:else}
			<div class="-mx-2 space-y-px">
				{#if selected && allowAll}
					<button
						class="flex w-full items-center gap-3 rounded-xl px-2 py-2 text-left text-sm hover:bg-base-100 dark:hover:bg-base-750"
						onclick={() => {
							show = false;
							onPick(null);
						}}
					>
						<span class="flex size-9 items-center justify-center rounded-lg bg-base-100 dark:bg-base-750"
							><Icon name="layers" /></span
						>
						All documents
					</button>
				{/if}
				{#each shown as d (d.version_id)}
					<button
						class="flex w-full items-center gap-3 rounded-xl px-2 py-2 text-left transition hover:bg-base-100 dark:hover:bg-base-750 {selected ===
						d.version_id
							? 'bg-base-100 dark:bg-base-750'
							: ''}"
						onclick={() => {
							show = false;
							onPick(d);
						}}
					>
						<FileTile kind={kindOf(d.filename)} />
						<span class="min-w-0 flex-1">
							<span class="flex items-center gap-1.5">
								<span class="truncate text-sm font-medium">{d.title || d.filename}</span>
								{#if d.frozen_at}<span title={FROZEN_TIP}><Icon name="lock" class="size-3.5 text-base-400" /></span>{/if}
							</span>
							<span class="block truncate text-xs text-base-500">
								{d.pages ?? '?'} pages · {ready(d) ? 'Ready' : d.status.replace(/_/g, ' ')}
							</span>
						</span>
						{#if selected === d.version_id}<Icon name="check" class="size-4" />{/if}
					</button>
				{/each}
			</div>
		{/if}
	</div>
</Modal>
