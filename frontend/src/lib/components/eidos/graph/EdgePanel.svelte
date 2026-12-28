<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Right panel for a selected link: tier, status and evidence (port of graph.py _edge_panel).
		import {
		evidenceImage,
		graphEdge,
		pageViewerHref,
		type KgEdge,
		type KgEdgeDetail
	} from '$lib/api';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import { humanize } from './kg';
	import { formatValue } from '../util';


	let { vid, edge }: { vid: string; edge: KgEdge } = $props();

	let detail = $state<KgEdgeDetail | null>(null);
	let loading = $state(false);
	let error = $state('');
	let failedImgs = $state<Record<number, boolean>>({});
	let attrsOpen = $state(false);

	$effect(() => {
		const id = edge.id;
		detail = null;
		error = '';
		failedImgs = {};
		if (edge.origin === 'stub') return;
		loading = true;
		graphEdge(id)
			.then((d) => {
				if (edge.id !== id) return;
				detail = d;
				if (!d) error = 'This relationship was rebuilt; click it again after refreshing.';
			})
			.catch((e) => (error = (e as Error).message))
			.finally(() => (loading = false));
	});

	const conf = (c: number | null | undefined) =>
		c === null || c === undefined ? '' : `${Math.round(Number(c) * 100)}%`;

	const kv = $derived(
		detail
			? (
					[
						['Tier', humanize(detail.tier)],
						['Status', humanize(detail.status)],
						['Read by', humanize(detail.method)],
						['Confidence', conf(detail.confidence)],
						['Found by step', detail.stage],
						['Origin', humanize(detail.origin)],
						['Qualifier', detail.qualifier]
					] as [string, unknown][]
				).filter(([, v]) => v !== null && v !== undefined && v !== '')
			: []
	);
</script>

{#if edge.origin === 'stub'}
	<div class="text-sm text-base-500">{$i18n.t('Select a node or a relationship.')}</div>
{:else if loading}
	<div class="py-4"><Spinner className="size-5" /></div>
{:else if error}
	<div class="text-xs text-red-500">{error}</div>
{:else if detail}
	<div class="space-y-3">
		<div class="text-sm leading-snug break-words">
			<span class="font-medium">{detail.src?.label ?? detail.src_id}</span>
			<span class="text-base-500">→</span>
			<code class="rounded bg-base-100 px-1 text-xs dark:bg-base-800">{detail.rel_type}</code>
			<span class="text-base-500">→</span>
			<span class="font-medium">{detail.tgt?.label ?? detail.tgt_id}</span>
		</div>

		<dl class="grid grid-cols-[minmax(6rem,auto)_1fr] gap-x-3 gap-y-1 text-xs">
			{#each kv as [k, v] (k)}
				<dt class="text-base-500">{$i18n.t(k)}</dt>
				<dd class="min-w-0 break-words">{formatValue(v)}</dd>
			{/each}
		</dl>

		{#if detail.attributes && Object.keys(detail.attributes).length}
			<div class="rounded-xl border border-base-100 dark:border-base-800">
				<button
					class="flex w-full items-center justify-between px-3 py-1.5 text-xs font-medium"
					onclick={() => (attrsOpen = !attrsOpen)}
				>
					<span>{$i18n.t('Attributes')}</span><span class="text-base-500"
						>{attrsOpen ? '−' : '+'}</span
					>
				</button>
				{#if attrsOpen}
					<pre class="max-h-60 overflow-auto px-3 pb-2 font-mono text-[11px]">{JSON.stringify(
							detail.attributes,
							null,
							2
						)}</pre>
				{/if}
			</div>
		{/if}

		{#if detail.also_seen?.length}
			<div class="text-xs text-base-500">
				{$i18n.t('Also found by {{n}} other step(s).', { n: detail.also_seen.length })}
			</div>
		{/if}

		<div class="text-xs font-medium">{$i18n.t('Evidence')}</div>
		{#if !detail.evidence?.length}
			<div class="text-xs text-base-500">
				{$i18n.t('No evidence recorded for this relationship.')}
			</div>
		{/if}
		{#each (detail.evidence ?? []).slice(0, 8) as ev, i (ev.evidence_id ?? i)}
			{@const img = evidenceImage(ev)}
			<div class="space-y-1 rounded-xl border border-base-100 p-2 dark:border-base-800">
				{#if img && !failedImgs[i]}
					<img
						src={img}
						alt={ev.evidence_type}
						loading="lazy"
						class="w-full rounded-lg bg-white"
						onerror={() => (failedImgs = { ...failedImgs, [i]: true })}
					/>
				{/if}
				<div class="text-[11px] text-base-500">
					{humanize(ev.evidence_type)}{ev.page_number !== null && ev.page_number !== undefined
						? ` · page ${ev.page_number}`
						: ''}{ev.rule ? ` · rule ${ev.rule}` : ''}
				</div>
				{#if ev.source_text}
					<div class="whitespace-pre-wrap break-words font-mono text-[11px]">
						{String(ev.source_text).slice(0, 400)}
					</div>
				{/if}
				{#if ev.page_number !== null && ev.page_number !== undefined}
					<a
						class="inline-block rounded-lg border border-base-200 px-2 py-0.5 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
						href={pageViewerHref(vid, ev.page_number, ev.bbox_normalized, detail.rel_type)}
						>{$i18n.t('Open page {{n}}', { n: ev.page_number })}</a
					>
				{/if}
			</div>
		{/each}
	</div>
{/if}
