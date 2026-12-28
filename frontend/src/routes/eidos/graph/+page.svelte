<script lang="ts">
	import { i18n } from '$lib/i18n';
	// /eidos/graph?vid=&mode=&page=&kind=&id=  — classified knowledge graph for one document version.
	//   mode: map (default) | page | free     page: page id or 1-based page number     kind+id: node to reveal
	import { onMount } from 'svelte';
	import { page } from '$app/stores';
	import { goto } from '$app/navigation';
	import DocPicker from '$lib/components/eidos/DocPicker.svelte';
	import ClassifiedGraph, { type GraphParams } from '$lib/components/eidos/graph/ClassifiedGraph.svelte';
	import { classifiedGraphHref } from '$lib/api/graph';
	import { lastVid, rememberVid } from '$lib/components/eidos/util';

	const sp = $derived($page.url.searchParams);
	const vid = $derived(sp.get('vid') ?? '');
	const params = $derived<GraphParams>({
		mode: sp.get('mode'),
		page: sp.get('page'),
		kind: sp.get('kind'),
		id: sp.get('id')
	});

	const onUrl = (p: GraphParams, push: boolean) => {
		const href = classifiedGraphHref(vid, {
			mode: p.mode ?? undefined,
			page: p.page ?? undefined,
			kind: p.kind ?? undefined,
			id: p.id ?? undefined
		});
		goto(href, { replaceState: !push, noScroll: true, keepFocus: true });
	};

	onMount(() => {
		if (!$page.url.searchParams.get('vid')) {
			const v = lastVid();
			if (v) goto(`/eidos/graph?vid=${encodeURIComponent(v)}`, { replaceState: true });
		}
	});

	$effect(() => {
		if (vid) rememberVid(vid);
	});
</script>

<div class="flex flex-col gap-2 py-2">
	<div class="flex flex-wrap items-center gap-2">
		<div class="min-w-0 flex-1">
			<div class="text-lg font-medium">{$i18n.t('Knowledge graph')}</div>
			<div class="text-xs text-base-500">
				{$i18n.t(
					'The document map shows the TOC down to pages; a page opens as a classified tree of everything found on it. Click anything to see all that is linked to it.'
				)}
			</div>
		</div>
		<DocPicker value={vid} onChange={(v) => goto(`/eidos/graph?vid=${encodeURIComponent(v)}`)} />
	</div>

	{#if vid}
		{#key vid}
			<ClassifiedGraph {vid} {params} {onUrl} />
		{/key}
	{:else}
		<div
			class="rounded-2xl border border-dashed border-base-200 p-10 text-center text-sm text-base-500 dark:border-base-700"
		>
			{$i18n.t('Choose a document to explore its knowledge graph.')}
		</div>
	{/if}
</div>
