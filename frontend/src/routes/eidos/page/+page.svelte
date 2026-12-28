<script lang="ts">
	import { i18n } from '$lib/i18n';
	// /eidos/page?vid=&page=&x0=&y0=&x1=&y1=&label=  (also accepts page_id= and region=)
	import { onMount } from 'svelte';
	import { page } from '$app/stores';
	import { goto } from '$app/navigation';
	import type { BBox } from '$lib/api';
	import DocPicker from '$lib/components/eidos/DocPicker.svelte';
	import PageViewer from '$lib/components/eidos/PageViewer.svelte';
	import { lastVid, rememberVid } from '$lib/components/eidos/util';
	import { classifiedGraphHref } from '$lib/api/graph';


	const sp = $derived($page.url.searchParams);
	const vid = $derived(sp.get('vid') ?? '');
	const pageNumber = $derived(Math.max(1, parseInt(sp.get('page') ?? '1') || 1));
	const pageId = $derived(sp.get('page_id'));
	const regionId = $derived(sp.get('region'));
	const label = $derived(sp.get('label'));
	// "Show in graph": the classified page tree, with the region selected when one is given
	const graphPage = $derived(classifiedGraphHref(vid, { page: pageId ?? String(pageNumber) }));
	const graphRegion = $derived(
		regionId
			? classifiedGraphHref(vid, { page: pageId ?? String(pageNumber), kind: 'region', id: regionId })
			: null
	);
	const highlight = $derived.by((): BBox | null => {
		const v = ['x0', 'y0', 'x1', 'y1'].map((k) => parseFloat(sp.get(k) ?? ''));
		if (v.some((x) => !Number.isFinite(x))) return null;
		let [x0, y0, x1, y1] = v;
		// tolerate boxes given in percent or per-mille instead of normalised 0..1
		const m = Math.max(x0, y0, x1, y1);
		const scale = m > 100 ? 1000 : m > 1.0001 ? 100 : 1;
		[x0, y0, x1, y1] = [x0, y0, x1, y1].map((x) => x / scale);
		return {
			x0: Math.min(x0, x1),
			y0: Math.min(y0, y1),
			x1: Math.max(x0, x1),
			y1: Math.max(y0, y1)
		};
	});

	onMount(() => {
		if (!$page.url.searchParams.get('vid')) {
			const v = lastVid();
			if (v) goto(`/eidos/page?vid=${encodeURIComponent(v)}&page=1`, { replaceState: true });
		}
	});

	$effect(() => {
		if (vid) rememberVid(vid);
	});
</script>

<div class="flex flex-col gap-2 py-2">
	<div class="flex flex-wrap items-center gap-2">
		<div class="min-w-0 flex-1 text-lg font-medium">{$i18n.t('Page viewer')}</div>
		{#if vid}
			{#if graphRegion}
				<a
					class="rounded-xl border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					href={graphRegion}
					title={$i18n.t('Open the classified page tree with this region selected')}
					>{$i18n.t('Show region in graph')}</a
				>
			{/if}
			<a
				class="rounded-xl border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
				href={graphPage}
				title={$i18n.t('Open the classified page tree: everything found on this page')}
				>{$i18n.t('Show in graph')}</a
			>
		{/if}
		<DocPicker
			value={vid}
			onChange={(v) => goto(`/eidos/page?vid=${encodeURIComponent(v)}&page=1`)}
		/>
	</div>

	{#if vid}
		<PageViewer {vid} {pageNumber} {pageId} {highlight} highlightLabel={label} {regionId} />
	{:else}
		<div
			class="rounded-2xl border border-dashed border-base-200 p-10 text-center text-sm text-base-500 dark:border-base-700"
		>
			{$i18n.t('Choose a document to view its pages.')}
		</div>
	{/if}
</div>
