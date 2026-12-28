<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Document (version) selector for the graph and page screens.
	import { onMount } from 'svelte';
	import { listDocuments, type DocumentRow } from '$lib/api';


	let { value = '', onChange }: { value?: string; onChange: (vid: string) => void } = $props();

	let docs = $state<DocumentRow[]>([]);
	let error = $state('');

	onMount(async () => {
		try {
			docs = await listDocuments();
		} catch (e) {
			error = (e as Error).message;
		}
	});
</script>

<select
	class="min-w-0 max-w-[22rem] rounded-xl border border-base-100 dark:border-base-800 bg-transparent px-2.5 py-1.5 text-sm outline-none dark:bg-base-900"
	{value}
	onchange={(e) => onChange((e.currentTarget as HTMLSelectElement).value)}
	title={error || $i18n.t('Document')}
>
	<option value="" disabled
		>{error ? $i18n.t('Cannot load documents') : $i18n.t('Choose a document…')}</option
	>
	{#each docs as d (d.version_id)}
		<option value={d.version_id}
			>{d.title || d.filename}{d.pages ? ` · ${d.pages} p.` : ''}{['ready', 'needs_review'].includes(d.status)
				? ''
				: ` · ${d.job?.state === 'running' ? $i18n.t('processing…') : $i18n.t('not processed')}`}</option
		>
	{/each}
	{#if value && !docs.some((d) => d.version_id === value)}
		<option {value}>{value.slice(0, 8)}…</option>
	{/if}
</select>
