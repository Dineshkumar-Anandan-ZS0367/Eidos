<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Right panel for a selected node (port of graph.py _node_panel).
		import {
		graphNode,
		nodeCardImage,
		pageViewerHref,
		type KgNode,
		type KgNodeCard
	} from '$lib/api';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import { MORE, STYLE, humanize, kindLabel, shortRel } from './kg';
	import { formatValue } from '../util';


	let {
		vid,
		node,
		shown = {},
		expanded = false,
		busy = false,
		onExpand,
		onLoadGroup,
		onLoadMore
	}: {
		vid: string;
		node: KgNode;
		shown?: Record<string, number>;
		expanded?: boolean;
		busy?: boolean;
		onExpand: () => void;
		onLoadGroup: (rel: string, dir: 'in' | 'out') => void;
		onLoadMore: () => void;
	} = $props();

	const cache = new Map<string, KgNodeCard>();

	let card = $state<KgNodeCard | null>(null);
	let loading = $state(false);
	let error = $state('');
	let imgFailed = $state(false);
	let textOpen = $state(false);

	$effect(() => {
		const key = `${vid}|${node.kind}|${node.id}`;
		if (node.kind === MORE) {
			card = null;
			return;
		}
		imgFailed = false;
		error = '';
		const hit = cache.get(key);
		if (hit) {
			card = hit;
			textOpen = (hit.text?.length ?? 0) < 400;
			return;
		}
		card = null;
		loading = true;
		graphNode(vid, node.kind, node.id)
			.then((c) => {
				cache.set(key, c);
				if (`${vid}|${node.kind}|${node.id}` === key) {
					card = c;
					textOpen = (c.text?.length ?? 0) < 400;
				}
			})
			.catch((e) => (error = (e as Error).message))
			.finally(() => (loading = false));
	});

	const color = $derived(STYLE[card?.group ?? node.group]?.color ?? '#64748b');
	const image = $derived(card ? nodeCardImage(card) : null);
	const fields = $derived(
		Object.entries(card?.fields ?? {}).filter(
			([k, v]) => k !== 'image_uri' && v !== null && v !== undefined && v !== ''
		)
	);
	const pageNo = $derived(card?.page_number ?? node.page_number ?? null);
</script>

{#if node.kind === MORE}
	<div class="space-y-3">
		<div class="font-medium">{node.full_name ?? node.name}</div>
		<button
			class="rounded-xl bg-base-900 px-3 py-1.5 text-sm text-white transition hover:bg-base-850 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-0 disabled:opacity-50"
			disabled={busy}
			onclick={onLoadMore}>{$i18n.t('Load next page')}</button
		>
	</div>
{:else}
	<div class="space-y-3">
		<div class="border-l-4 pl-2.5" style="border-color: {color}">
			<div class="font-medium leading-snug break-words">
				{card?.full_name || card?.name || node.full_name || node.name}
			</div>
			<div class="text-xs text-base-500">
				{card?.group ?? node.group} · {kindLabel(node.kind)}{pageNo ? ` · page ${pageNo}` : ''}
			</div>
		</div>

		<div class="flex flex-wrap gap-1.5">
			{#if !expanded}
				<button
					class="rounded-xl bg-base-900 px-3 py-1.5 text-xs text-white transition hover:bg-base-850 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-0 disabled:opacity-50"
					disabled={busy}
					onclick={onExpand}>{$i18n.t('Expand')}</button
				>
			{/if}
			{#if pageNo !== null && pageNo !== undefined}
				<a
					class="rounded-xl border border-base-200 px-3 py-1.5 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					href={pageViewerHref(vid, pageNo, card?.bbox ?? node.bbox, card?.name ?? node.name)}
					>{$i18n.t('Open page')}</a
				>
			{/if}
		</div>

		{#if loading}
			<div class="py-4"><Spinner className="size-5" /></div>
		{:else if error}
			<div class="text-xs text-red-500">{error}</div>
		{/if}

		{#if card}
			{#if image && !imgFailed}
				<img
					src={image}
					alt={card.name}
					class="w-full rounded-lg border border-base-100 bg-white dark:border-base-800"
					loading="lazy"
					onerror={() => (imgFailed = true)}
				/>
			{/if}

			{#if fields.length}
				<dl class="grid grid-cols-[minmax(6rem,auto)_1fr] gap-x-3 gap-y-1 text-xs">
					{#each fields as [k, v] (k)}
						<dt class="text-base-500">{humanize(k)}</dt>
						<dd class="min-w-0 break-words">{formatValue(v)}</dd>
					{/each}
				</dl>
			{/if}

			{#if card.text}
				<div class="rounded-xl border border-base-100 dark:border-base-800">
					<button
						class="flex w-full items-center justify-between px-3 py-1.5 text-xs font-medium"
						onclick={() => (textOpen = !textOpen)}
					>
						<span>{$i18n.t('Text')}</span>
						<span class="text-base-500">{textOpen ? '−' : '+'}</span>
					</button>
					{#if textOpen}
						<pre
							class="max-h-72 overflow-auto whitespace-pre-wrap break-words px-3 pb-2 font-mono text-[11px]">{card.text.slice(
								0,
								3000
							)}</pre>
					{/if}
				</div>
			{/if}

			{#if card.relations?.length}
				<div>
					<div class="mb-1 text-xs font-medium">{$i18n.t('Relationships')}</div>
					<div class="space-y-1">
						{#each card.relations as r, i (`${r.rel_type}|${r.dir}|${r.other_kind}|${i}`)}
							{@const loaded = Math.min(shown[`${r.rel_type}|${r.dir}`] ?? 0, r.total)}
							<div class="flex items-center gap-2 text-xs">
								<div class="min-w-0 flex-1">
									<span class="text-base-500">{r.dir === 'out' ? '→' : '←'}</span>
									<code class="rounded bg-base-100 px-1 dark:bg-base-800"
										>{shortRel(r.rel_type)}</code
									>
									· {r.total}
									{kindLabel(r.other_kind).toLowerCase()}
									<span class="text-base-500"
										>· {humanize(r.family)}{loaded ? ` · ${loaded} shown` : ''}</span
									>
								</div>
								{#if loaded < r.total}
									<button
										class="shrink-0 rounded-lg border border-base-200 px-2 py-0.5 transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850 disabled:opacity-50"
										disabled={busy}
										onclick={() => onLoadGroup(r.rel_type, r.dir)}
										>{loaded ? $i18n.t('More') : $i18n.t('Show')}</button
									>
								{/if}
							</div>
						{/each}
					</div>
				</div>
			{/if}
		{/if}
	</div>
{/if}
