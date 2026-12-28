<script lang="ts">
	// /admin — Models (Reasoning, Vision extraction, Cross-model confirmation, Docling; embeddings read-only)
	// and Processing switches. Values saved here override .env, which overrides the defaults. Memory: the notes
	// agents read (review, edit, add, preview).
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { getModels, type ModelConfig, type ModelRole } from '$lib/api';
	import { loadModels } from '$lib/stores/models';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import ModelCard from '$lib/components/admin/ModelCard.svelte';
	import ProcessingSettings from '$lib/components/admin/ProcessingSettings.svelte';
	import AuditLog from '$lib/components/admin/AuditLog.svelte';
	import MemoryAdmin from '$lib/components/admin/MemoryAdmin.svelte';

	const ORDER: ModelRole[] = [
		'reasoning',
		'vision',
		'verifier',
		'docling',
		'embedding',
		'visual_embedding',
		'classifier'
	];

	let models = $state<ModelConfig[] | null>(null);
	let error = $state('');
	const tab = $derived(
		(['processing', 'memory', 'audit'] as const).find((t) => t === page.url.searchParams.get('tab')) ?? 'models'
	);

	onMount(async () => {
		try {
			const m = await getModels();
			models = [...(m ?? [])].sort((a, b) => ORDER.indexOf(a.role) - ORDER.indexOf(b.role));
		} catch (e) {
			error = (e as Error).message;
		}
	});

	const onSaved = (c: ModelConfig) => {
		if (models) models = models.map((m) => (m.role === c.role ? c : m));
		if (c.role === 'reasoning') loadModels(true);
	};
</script>

<svelte:head><title>Admin · Eidos</title></svelte:head>

<PageHeader title="Admin" />

<div class="min-h-0 flex-1 overflow-y-auto">
	<div class="mx-auto w-full max-w-4xl px-4 pt-2 pb-16 lg:px-8">
		<div class="mb-5 flex items-center gap-1 border-b border-base-150 dark:border-base-800">
			{#each [{ id: 'models', label: 'Models' }, { id: 'processing', label: 'Processing' }, { id: 'memory', label: 'Memory' }, { id: 'audit', label: 'Audit' }] as t (t.id)}
				<button
					class="-mb-px border-b-2 px-3 py-2 text-sm transition {tab === t.id
						? 'border-base-900 font-medium text-base-900 dark:border-base-0 dark:text-base-0'
						: 'border-transparent text-base-500 hover:text-base-800 dark:hover:text-base-200'}"
					onclick={() => goto(t.id === 'models' ? '/admin' : `/admin?tab=${t.id}`, { replaceState: true, noScroll: true })}
					>{t.label}</button
				>
			{/each}
			<span class="ml-auto hidden pb-2 text-xs text-base-500 sm:block">
				Precedence: Admin &gt; .env &gt; default. Changes apply to new runs.
			</span>
		</div>

		{#if tab === 'models'}
			{#if error}
				<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
			{:else if !models}
				<div class="py-16"><Spinner className="size-5" /></div>
			{:else if !models.length}
				<div class="py-16 text-center text-sm text-base-500">The API reports no model roles.</div>
			{:else}
				<div class="space-y-4">
					{#each models as m (m.role)}
						<ModelCard config={m} {onSaved} />
					{/each}
				</div>
			{/if}
		{:else if tab === 'audit'}
			<AuditLog />
		{:else if tab === 'memory'}
			<MemoryAdmin />
		{:else}
			<ProcessingSettings />
		{/if}
	</div>
</div>
