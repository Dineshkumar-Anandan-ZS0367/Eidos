<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Knowledge graph explorer: click-to-expand canvas over the organised document graph
	// (port of Eidos/ui/views/graph.py). Nothing is loaded up front.
	import { onDestroy, onMount } from 'svelte';
	import { toast } from '$lib/stores/toast';
	import { graphFamilies, graphSearch, type KgSearchHit } from '$lib/api';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import KgCanvas from './KgCanvas.svelte';
	import NodePanel from './NodePanel.svelte';
	import EdgePanel from './EdgePanel.svelte';
	import { MORE, STYLE, humanize, kindLabel, shortRel, toElements } from './kg';
	import {
		addNode,
		bumpRelayout,
		canvasFor,
		expandNode,
		kgCanvases,
		kgOptions,
		kgRev,
		loadGroup,
		loadMore,
		removeNode,
		resetCanvas,
		saveView,
		select,
		startFromToc
	} from './state';


	let {
		vid,
		initialKind = null,
		initialId = null
	}: { vid: string; initialKind?: string | null; initialId?: string | null } = $props();

	// ------------------------------------------------------------------------------------------ canvas view
	const view = $derived.by(() => {
		void $kgRev;
		void $kgCanvases;
		const c = canvasFor(vid);
		return {
			c,
			elements: toElements(c.nodes, c.edges, $kgOptions.tidy),
			selected: c.selected,
			focus: c.focus,
			relayout: c.relayout,
			rev: c.rev,
			nReal: Object.values(c.nodes).filter((n) => n.kind !== MORE).length,
			nEdges: Object.values(c.edges).filter((e) => e.origin !== 'stub').length
		};
	});

	let busy = $state(0);
	const run = async (label: string, fn: () => Promise<unknown>) => {
		busy++;
		try {
			await fn();
		} catch (e) {
			toast.error(`${label}: ${(e as Error).message}`);
		} finally {
			busy--;
		}
	};

	const onEvent = (action: 'select' | 'expand' | 'remove' | 'edge', id: string) => {
		const c = canvasFor(vid);
		if (action === 'expand') {
			run($i18n.t('Expand'), async () => {
				await expandNode(vid, id);
				if (id in c.nodes) select(vid, { type: 'node', id });
			});
		} else if (action === 'remove') {
			removeNode(vid, id);
		} else if (action === 'select') {
			if (c.nodes[id]?.kind === MORE) run($i18n.t('Load more'), () => loadMore(vid, id));
			else select(vid, { type: 'node', id });
		} else if (action === 'edge') {
			select(vid, { type: 'edge', id });
		}
	};

	// ------------------------------------------------------------------------------------------ preselect
	let handledKey = '';
	$effect(() => {
		const key = initialKind && initialId ? `${vid}|${initialKind}|${initialId}` : '';
		if (!key || key === handledKey) return;
		handledKey = key;
		const kind = initialKind!;
		const id = initialId!;
		run($i18n.t('Open node'), async () => {
			const ok = await addNode(vid, kind, id, true);
			if (!ok) toast.error($i18n.t('That node was not found in this document.'));
		});
	});

	// ------------------------------------------------------------------------------------------ search
	let query = $state('');
	let hits = $state<KgSearchHit[]>([]);
	let searching = $state(false);
	let searchOpen = $state(false);
	let searchTimer: ReturnType<typeof setTimeout> | null = null;
	let searchSeq = 0;
	let searchBox: HTMLDivElement;

	const doSearch = (q: string) => {
		if (searchTimer) clearTimeout(searchTimer);
		if (!q.trim()) {
			hits = [];
			searching = false;
			return;
		}
		searching = true;
		searchTimer = setTimeout(async () => {
			const seq = ++searchSeq;
			try {
				const r = await graphSearch(vid, q.trim());
				if (seq === searchSeq) hits = r ?? [];
			} catch (e) {
				if (seq === searchSeq) {
					hits = [];
					toast.error(`${$i18n.t('Search')}: ${(e as Error).message}`);
				}
			} finally {
				if (seq === searchSeq) searching = false;
			}
		}, 300);
	};

	const pickHit = (h: KgSearchHit) => {
		searchOpen = false;
		query = '';
		hits = [];
		run($i18n.t('Add to canvas'), () => addNode(vid, h.kind, String(h.id), true));
	};

	// ------------------------------------------------------------------------------------------ options
	let optionsOpen = $state(false);
	let optionsBox: HTMLDivElement;
	let families = $state<string[]>([]);

	onMount(async () => {
		try {
			families = Object.keys((await graphFamilies()) ?? {}).sort();
		} catch {
			families = [];
		}
	});

	const toggleFamily = (f: string) =>
		kgOptions.update((o) => ({
			...o,
			families: o.families.includes(f) ? o.families.filter((x) => x !== f) : [...o.families, f]
		}));

	const onWindowClick = (e: MouseEvent) => {
		const t = e.target as Node;
		if (optionsOpen && optionsBox && !optionsBox.contains(t)) optionsOpen = false;
		if (searchOpen && searchBox && !searchBox.contains(t)) searchOpen = false;
	};

	onDestroy(() => {
		if (searchTimer) clearTimeout(searchTimer);
	});

	// ------------------------------------------------------------------------------------------ layout
	let innerHeight = $state(900);
	const canvasHeight = $derived(Math.max(460, Math.min(1000, innerHeight - 250)));

	const selNode = $derived(
		view.selected?.type === 'node' ? (view.c.nodes[view.selected.id] ?? null) : null
	);
	const selEdge = $derived(
		view.selected?.type === 'edge' ? (view.c.edges[view.selected.id] ?? null) : null
	);
	const legend = Object.entries(STYLE).filter(([g]) => g !== 'Version' && g !== 'More');

	let linksOpen = $state(false);
	const names = $derived(
		Object.fromEntries(
			Object.values(view.c.nodes).map((n) => [n.id, (n.full_name as string) || n.name])
		)
	);
</script>

<svelte:window bind:innerHeight onclick={onWindowClick} />

<div class="flex flex-col gap-2">
	<!-- toolbar -->
	<div class="flex flex-wrap items-center gap-2">
		<div class="relative min-w-[16rem] flex-1" bind:this={searchBox}>
			<input
				class="w-full rounded-xl border border-base-100 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-base-300 dark:border-base-800 dark:focus:border-base-600"
				placeholder={$i18n.t('Find a starting node: tag (P-101A), document number, view label…')}
				bind:value={query}
				oninput={() => {
					searchOpen = true;
					doSearch(query);
				}}
				onfocus={() => (searchOpen = true)}
				onkeydown={(e) => {
					if (e.key === 'Enter' && hits.length) pickHit(hits[0]);
					if (e.key === 'Escape') searchOpen = false;
				}}
			/>
			{#if searchOpen && query.trim()}
				<div
					class="absolute left-0 right-0 top-full z-30 mt-1 max-h-80 overflow-y-auto rounded-xl border border-base-100 bg-base-0 p-1 shadow-lg dark:border-base-800 dark:bg-base-900"
				>
					{#if searching}
						<div class="p-3"><Spinner className="size-4" /></div>
					{:else if !hits.length}
						<div class="px-3 py-2 text-xs text-base-500">
							{$i18n.t('Nothing matches. Try part of a tag, a document number or a view label.')}
						</div>
					{:else}
						{#each hits as h (`${h.kind}|${h.id}`)}
							<button
								class="flex w-full flex-col items-start rounded-lg px-2.5 py-1.5 text-left hover:bg-base-50 dark:hover:bg-base-850"
								onclick={() => pickHit(h)}
							>
								<span class="text-sm">{h.label}</span>
								<span class="text-xs text-base-500"
									>{kindLabel(h.kind)}{h.detail ? ` · ${h.detail}` : ''}{h.page_number
										? ` · p.${h.page_number}`
										: ''}</span
								>
							</button>
						{/each}
					{/if}
				</div>
			{/if}
		</div>

		<button
			class="rounded-xl bg-base-900 px-3 py-1.5 text-sm text-white transition hover:bg-base-850 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-0 disabled:opacity-50"
			title={$i18n.t('Pack and its top-level sections')}
			disabled={busy > 0}
			onclick={() =>
				run($i18n.t('Start from TOC'), async () => {
					const n = await startFromToc(vid);
					if (!n && !Object.keys(canvasFor(vid).nodes).length)
						toast.info($i18n.t('This document has no TOC yet. Process it first.'));
				})}>{$i18n.t('Start from TOC')}</button
		>
		<button
			class="rounded-xl border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
			onclick={() => resetCanvas(vid)}>{$i18n.t('Clear canvas')}</button
		>

		<div class="relative" bind:this={optionsBox}>
			<button
				class="rounded-xl border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
				onclick={() => (optionsOpen = !optionsOpen)}>{$i18n.t('Options')}</button
			>
			{#if optionsOpen}
				<div
					class="absolute right-0 top-full z-30 mt-1 w-80 space-y-3 rounded-2xl border border-base-100 bg-base-0 p-3 text-sm shadow-lg dark:border-base-800 dark:bg-base-900"
				>
					<label class="flex items-center justify-between gap-2">
						<span title={$i18n.t('How many neighbours one click loads per relationship')}
							>{$i18n.t('Nodes per relationship')}</span
						>
						<input
							type="number"
							min="3"
							max="60"
							class="w-20 rounded-lg border border-base-100 bg-transparent px-2 py-1 dark:border-base-800"
							value={$kgOptions.limit}
							onchange={(e) =>
								kgOptions.update((o) => ({
									...o,
									limit: Math.max(
										3,
										Math.min(60, parseInt((e.currentTarget as HTMLInputElement).value) || 12)
									)
								}))}
						/>
					</label>
					<div>
						<div class="mb-1">{$i18n.t('Relationship families')}</div>
						<div class="text-xs text-base-500 mb-1">
							{$i18n.t('Limit what double-click loads. None selected = all families.')}
						</div>
						<div class="flex flex-wrap gap-1">
							{#each families as f (f)}
								<button
									class="rounded-full border px-2 py-0.5 text-xs transition {$kgOptions.families.includes(
										f
									)
										? 'border-teal-500 bg-teal-500/15'
										: 'border-base-200 dark:border-base-700'}"
									onclick={() => toggleFamily(f)}>{humanize(f)}</button
								>
							{:else}
								<span class="text-xs text-base-500">{$i18n.t('No families available')}</span>
							{/each}
						</div>
					</div>
					<label class="flex items-center justify-between gap-2">
						<span title={$i18n.t("Off: only the selected node's links are named")}
							>{$i18n.t('Names on every link')}</span
						>
						<input
							type="checkbox"
							checked={$kgOptions.showLabels}
							onchange={(e) =>
								kgOptions.update((o) => ({
									...o,
									showLabels: (e.currentTarget as HTMLInputElement).checked
								}))}
						/>
					</label>
					<label class="flex items-center justify-between gap-2">
						<span
							title={$i18n.t(
								'One link per node pair, and no view → page link when view → sheet → page is shown'
							)}>{$i18n.t('Hide duplicate and shortcut links')}</span
						>
						<input
							type="checkbox"
							checked={$kgOptions.tidy}
							onchange={(e) =>
								kgOptions.update((o) => ({
									...o,
									tidy: (e.currentTarget as HTMLInputElement).checked
								}))}
						/>
					</label>
				</div>
			{/if}
		</div>
		{#if busy > 0}<Spinner className="size-4" />{/if}
	</div>

	<div class="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_22rem]">
		<!-- canvas -->
		<div class="min-w-0">
			{#if view.nReal === 0 && Object.keys(view.c.nodes).length === 0}
				<div
					class="flex flex-col items-center justify-center rounded-2xl border border-dashed border-base-200 p-10 text-center dark:border-base-700"
					style="height: {canvasHeight}px"
				>
					<div class="text-base font-medium">{$i18n.t('Empty canvas')}</div>
					<div class="mt-1 max-w-md text-sm text-base-500">
						{$i18n.t(
							'Press “Start from TOC” to begin at the pack, or search a tag, document number or drawing view and add it. Then click nodes to explore their relationships.'
						)}
					</div>
				</div>
			{:else}
				{#key `${vid}|${view.rev}`}
					<KgCanvas
						elements={view.elements}
						focus={view.focus}
						selected={view.selected?.id ?? null}
						showLabels={$kgOptions.showLabels}
						relayout={view.relayout}
						positions={view.c.positions}
						viewport={view.c.viewport}
						height={canvasHeight}
						{onEvent}
						token={`${vid}|${view.rev}`}
						onPersist={(t, p, vp) => {
							const i = t.lastIndexOf('|');
							saveView(t.slice(0, i), Number(t.slice(i + 1)), p, vp);
						}}
					/>
				{/key}
			{/if}

			<div class="mt-1.5 text-xs text-base-500">
				{view.nReal}
				{$i18n.t('nodes')} · {view.nEdges}
				{$i18n.t('links loaded')} · {$i18n.t('solid grey = read from the document')} · {$i18n.t(
					'dashed amber = inferred'
				)} · {$i18n.t('dotted red = ambiguous (needs review)')} · {$i18n.t(
					'dashed circle = load more'
				)}
			</div>
			<div class="mt-1 flex flex-wrap gap-1">
				{#each legend as [g, s] (g)}
					<span
						class="inline-block rounded-full px-2 py-px text-[11px] text-white"
						style="background: {s.color}">{g}</span
					>
				{/each}
			</div>

			{#if view.nEdges}
				<div class="mt-2 rounded-xl border border-base-100 dark:border-base-800">
					<button
						class="flex w-full items-center justify-between px-3 py-1.5 text-xs font-medium"
						onclick={() => (linksOpen = !linksOpen)}
					>
						<span>{$i18n.t('Links on the canvas')} ({view.nEdges})</span>
						<span class="text-base-500">{linksOpen ? '−' : '+'}</span>
					</button>
					{#if linksOpen}
						<div class="max-h-72 overflow-auto px-2 pb-2">
							<table class="w-full text-left text-xs">
								<thead class="text-base-500">
									<tr>
										<th class="px-1 py-1 font-normal">{$i18n.t('From')}</th>
										<th class="px-1 py-1 font-normal">{$i18n.t('Relation')}</th>
										<th class="px-1 py-1 font-normal">{$i18n.t('To')}</th>
										<th class="px-1 py-1 font-normal">{$i18n.t('Tier')}</th>
										<th class="px-1 py-1 font-normal">{$i18n.t('Status')}</th>
									</tr>
								</thead>
								<tbody>
									{#each Object.values(view.c.edges).filter((e) => e.origin !== 'stub') as e (e.id)}
										<tr
											class="cursor-pointer border-t border-base-50 hover:bg-base-50 dark:border-base-850 dark:hover:bg-base-850"
											onclick={() => select(vid, { type: 'edge', id: e.id })}
										>
											<td class="px-1 py-0.5">{names[e.source] ?? ''}</td>
											<td class="px-1 py-0.5">{shortRel(e.rel_type)}</td>
											<td class="px-1 py-0.5">{names[e.target] ?? ''}</td>
											<td class="px-1 py-0.5">{e.tier ?? ''}</td>
											<td class="px-1 py-0.5">{e.status ?? ''}</td>
										</tr>
									{/each}
								</tbody>
							</table>
						</div>
					{/if}
				</div>
			{/if}
		</div>

		<!-- detail panel -->
		<aside
			class="min-w-0 self-start overflow-y-auto rounded-2xl border border-base-100 p-3 dark:border-base-800 lg:sticky lg:top-0"
			style="max-height: {canvasHeight + 40}px"
		>
			{#if selNode}
				<NodePanel
					{vid}
					node={selNode}
					shown={view.c.shown[selNode.id] ?? {}}
					expanded={!!view.c.expanded[selNode.id]}
					busy={busy > 0}
					onExpand={() => onEvent('expand', selNode.id)}
					onLoadGroup={(rel, dir) =>
						run($i18n.t('Load relationship'), () => loadGroup(vid, selNode.id, rel, dir))}
					onLoadMore={() => run($i18n.t('Load more'), () => loadMore(vid, selNode.id))}
				/>
			{:else if selEdge}
				<EdgePanel {vid} edge={selEdge} />
			{:else}
				<div class="text-sm text-base-500">
					{$i18n.t(
						'Click a node to see its details and relationships; click a link to see its evidence.'
					)}
				</div>
			{/if}
		</aside>
	</div>
</div>
