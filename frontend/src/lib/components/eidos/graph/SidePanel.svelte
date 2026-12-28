<script lang="ts" module>
	import type { InfoItem, OutsideTarget, Outline, TocChild, TreeLink } from '$lib/api/graph';

	export type SummaryChild = { id: string; label: string; sub: string; color: string };

	export type PanelTarget =
		| { type: 'none' }
		| { type: 'doc'; outline: Outline; top: SummaryChild[] }
		| {
				type: 'info';
				kind: string;
				id: string;
				label: string;
				color: string;
				toc?: TocChild | null;
				canShowPages?: boolean;
		  }
		| {
				type: 'summary';
				treeId: string;
				label: string;
				kindLabel: string;
				color: string;
				count: number;
				children: SummaryChild[];
				hidden: number;
				provMix: [string, number][];
				rels: { rel: string; tier: string; count: number; outside: number }[];
		  }
		| { type: 'links'; links: TreeLink[]; names: Record<string, string> }
		| { type: 'outside'; target: OutsideTarget; from: string[] };

	export type PanelActions = {
		onReveal: (item: InfoItem) => void;
		onSelectTree: (treeId: string) => void;
		onSelectMap: (mapId: string) => void;
		onOutside: (t: OutsideTarget) => void;
		onFree: (kind: string, id: string) => void;
		onPageFocus: (pageId: string) => void;
		onShowPages: () => void;
	};
</script>

<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Right-hand panel: dispatches to the info panel for real graph nodes and renders the classified-tree
	// summaries (document, category / group, link bundle, outside link) itself.
	import { coveragePct, type KgEdge } from '$lib/api/graph';
	import InfoPanel from './InfoPanel.svelte';
	import EdgePanel from './EdgePanel.svelte';
	import { humanize, kindLabel } from './kg';
	import { CATS, CAT_ORDER, COVERAGE_COLOR, PROV, catKey, pct, tierOf } from './classified';

	let {
		vid,
		target,
		currentPageId = null,
		actions
	}: { vid: string; target: PanelTarget; currentPageId?: string | null; actions: PanelActions } = $props();

	let openLink = $state<string | null>(null);
	$effect(() => {
		void target;
		openLink = null;
	});

	const relName = (r: string) => r.replace(/_/g, ' ').toLowerCase();

	const catTotals = (o: Record<string, number>) => {
		const by: Record<string, number> = {};
		for (const [k, v] of Object.entries(o ?? {})) {
			const c = catKey(k) ?? 'other';
			by[c] = (by[c] ?? 0) + Number(v || 0);
		}
		return by;
	};

	const linkEdge = (l: TreeLink): KgEdge => ({
		id: l.id!,
		source: l.source,
		target: l.target,
		rel_type: l.rel_type,
		tier: l.tier,
		status: l.status,
		confidence: l.confidence,
		origin: 'stored',
		family: null
	});
</script>

{#snippet section(title: string, count: number | null)}
	<div class="mb-1 flex items-center gap-2 text-[11px] font-semibold tracking-wide text-base-500 uppercase">
		<span>{title}</span>
		{#if count !== null}<span class="rounded-full bg-base-100 px-1.5 font-normal dark:bg-base-800">{count}</span>{/if}
	</div>
{/snippet}

{#snippet childList(list: SummaryChild[], onPick: (id: string) => void)}
	<div class="space-y-0.5">
		{#each list as c (c.id)}
			<button
				class="flex w-full min-w-0 items-center gap-2 rounded-lg px-2 py-1 text-left text-xs transition hover:bg-base-50 dark:hover:bg-base-850"
				onclick={() => onPick(c.id)}
			>
				<span class="size-2 shrink-0 rounded-sm" style="background: {c.color}"></span>
				<span class="min-w-0 flex-1 truncate">{c.label}</span>
				<span class="shrink-0 text-[11px] text-base-500">{c.sub}</span>
			</button>
		{/each}
	</div>
{/snippet}

{#if target.type === 'none'}
	<div class="text-sm text-base-500">
		{$i18n.t('Click a node to see everything linked to it; click a link to see its evidence.')}
	</div>
{:else if target.type === 'info'}
	{#key `${target.kind}|${target.id}`}
		{#if target.toc}
			{@const t = target.toc}
			{@const cp = coveragePct(t.coverage)}
			<div class="mb-3 grid grid-cols-3 gap-1.5 text-center">
				<div class="rounded-xl bg-base-50 px-1 py-1.5 dark:bg-base-850">
					<div class="text-sm font-semibold">{t.pages_count.toLocaleString()}</div>
					<div class="text-[10px] text-base-500">{$i18n.t('pages')}</div>
				</div>
				<div class="rounded-xl bg-base-50 px-1 py-1.5 dark:bg-base-850">
					<div class="text-sm font-semibold">{t.objects_count.toLocaleString()}</div>
					<div class="text-[10px] text-base-500">{$i18n.t('objects')}</div>
				</div>
				<div class="rounded-xl bg-base-50 px-1 py-1.5 dark:bg-base-850">
					<div class="text-sm font-semibold">{cp === null ? '—' : `${Math.round(cp)}%`}</div>
					<div class="text-[10px] text-base-500">{$i18n.t('covered')}</div>
				</div>
			</div>
			{#if t.span || t.doc_number}
				<div class="mb-2 text-xs text-base-500">
					{t.doc_number ? `${t.doc_number} · ` : ''}{t.span ?? ''}{t.level ? ` · ${humanize(t.level)}` : ''}
				</div>
			{/if}
			{#if target.canShowPages}
				<button
					class="mb-3 rounded-xl border border-base-200 px-2.5 py-1 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					onclick={actions.onShowPages}>{$i18n.t('Show its pages in the map')}</button
				>
			{/if}
		{/if}
		<InfoPanel
			{vid}
			kind={target.kind}
			id={target.id}
			label={target.label}
			color={target.color}
			{currentPageId}
			onReveal={actions.onReveal}
			onFree={actions.onFree}
			onPageFocus={actions.onPageFocus}
		/>
	{/key}
{:else if target.type === 'doc'}
	{@const m = target.outline.meta}
	{@const cats = catTotals(m.objects_by_category)}
	{@const catMax = Math.max(1, ...Object.values(cats))}
	{@const cov = m.coverage}
	{@const covParts = cov
		? (['complete', 'partial', 'failed', 'missing'] as const).map((k) => [k, Number(cov[k] ?? 0)] as const).filter(([, v]) => v > 0)
		: []}
	{@const covTotal = covParts.reduce((a, [, v]) => a + v, 0)}
	<div class="space-y-4">
		<div class="border-l-4 border-violet-600 pl-2.5">
			<div class="font-medium leading-snug break-words">{target.outline.label}</div>
			<div class="text-xs text-base-500">{$i18n.t('Document')}</div>
		</div>
		<div class="grid grid-cols-3 gap-1.5 text-center">
			{#each [[m.pages, 'pages'], [m.documents, 'documents'], [m.entities, 'entities']] as [v, l] (l)}
				<div class="rounded-xl bg-base-50 px-1 py-1.5 dark:bg-base-850">
					<div class="text-sm font-semibold">{v === null || v === undefined ? '—' : Number(v).toLocaleString()}</div>
					<div class="text-[10px] text-base-500">{$i18n.t(String(l))}</div>
				</div>
			{/each}
		</div>

		{#if covTotal}
			<div>
				{@render section($i18n.t('Page coverage'), null)}
				<div class="flex h-2.5 overflow-hidden rounded-full bg-base-100 dark:bg-base-800">
					{#each covParts as [k, v] (k)}
						<div style="width: {(v / covTotal) * 100}%; background: {COVERAGE_COLOR[k]}" title="{k}: {v}"></div>
					{/each}
				</div>
				<div class="mt-1 flex flex-wrap gap-x-3 text-[11px] text-base-500">
					{#each covParts as [k, v] (k)}
						<span><span class="mr-1 inline-block size-2 rounded-full" style="background: {COVERAGE_COLOR[k]}"></span>{humanize(k)} {v}</span>
					{/each}
				</div>
			</div>
		{/if}

		{#if Object.keys(cats).length}
			<div>
				{@render section($i18n.t('Objects by category'), null)}
				<div class="space-y-1">
					{#each [...CAT_ORDER, 'other'].filter((k) => cats[k]) as k (k)}
						{@const c = CATS[k as keyof typeof CATS]}
						<div class="flex items-center gap-2 text-xs">
							<span class="w-28 shrink-0 truncate">{c?.label ?? $i18n.t('Other')}</span>
							<div class="h-2 min-w-0 flex-1 rounded-full bg-base-100 dark:bg-base-800">
								<div class="h-2 rounded-full" style="width: {(cats[k] / catMax) * 100}%; background: {c?.color ?? '#94a3b8'}"></div>
							</div>
							<span class="w-12 shrink-0 text-right text-base-500">{cats[k].toLocaleString()}</span>
						</div>
					{/each}
				</div>
			</div>
		{/if}

		<div class="flex flex-wrap gap-1.5 text-xs">
			{#if m.open_reviews}
				<span class="rounded-full bg-red-500/15 px-2 py-0.5 text-red-700 dark:text-red-300"
					>{$i18n.t('{{n}} open reviews', { n: m.open_reviews })}</span
				>
			{/if}
			{#if m.latest_run}
				<span class="rounded-full bg-base-100 px-2 py-0.5 dark:bg-base-800"
					>{$i18n.t('Latest run')}: {humanize(m.latest_run.state ?? '')}{m.latest_run.pct !== undefined && m.latest_run.pct !== null
						? ` · ${Math.round(Number(m.latest_run.pct))}%`
						: ''}</span
				>
			{/if}
		</div>

		{#if target.top.length}
			<div>
				{@render section($i18n.t('Contents'), target.top.length)}
				{@render childList(target.top, actions.onSelectMap)}
			</div>
		{/if}
	</div>
{:else if target.type === 'summary'}
	{@const provTotal = target.provMix.reduce((a, [, v]) => a + v, 0)}
	<div class="space-y-4">
		<div class="border-l-4 pl-2.5" style="border-color: {target.color}">
			<div class="font-medium leading-snug break-words">{target.label}</div>
			<div class="text-xs text-base-500">{target.kindLabel} · {target.count.toLocaleString()} {$i18n.t('items')}</div>
		</div>

		{#if provTotal}
			<div>
				{@render section($i18n.t('Found by'), null)}
				<div class="flex h-2.5 overflow-hidden rounded-full bg-base-100 dark:bg-base-800">
					{#each target.provMix as [k, v] (k)}
						<div style="width: {(v / provTotal) * 100}%; background: {PROV[k]?.color ?? '#94a3b8'}" title="{PROV[k]?.label ?? k}: {v}"></div>
					{/each}
				</div>
				<div class="mt-1 flex flex-wrap gap-x-3 text-[11px] text-base-500">
					{#each target.provMix as [k, v] (k)}
						<span><span class="mr-1 inline-block size-2 rounded-full" style="background: {PROV[k]?.color ?? '#94a3b8'}"></span>{PROV[k]?.label ?? humanize(k)} {v}</span>
					{/each}
				</div>
			</div>
		{/if}

		{#if target.rels.length}
			<div>
				{@render section($i18n.t('Relationships from here'), target.rels.reduce((a, r) => a + r.count, 0))}
				<div class="space-y-0.5 text-xs">
					{#each target.rels as r (r.rel + r.tier)}
						{@const ts = tierOf(r.tier)}
						<div class="flex items-center gap-2 px-1">
							<svg width="18" height="6" aria-hidden="true"
								><line x1="0" y1="3" x2="18" y2="3" stroke={ts.color} stroke-width="2" stroke-dasharray={ts.line === 'dashed' ? '4 3' : ts.line === 'dotted' ? '1 3' : ''} /></svg
							>
							<code class="rounded bg-base-100 px-1 dark:bg-base-800">{relName(r.rel)}</code>
							<span class="text-base-500">{r.count}{r.outside ? ` · ${r.outside} ${$i18n.t('outside this page')}` : ''}</span>
						</div>
					{/each}
				</div>
			</div>
		{/if}

		{#if target.children.length}
			<div>
				{@render section($i18n.t('Contains'), target.count)}
				<div class="max-h-[50vh] overflow-y-auto">
					{@render childList(target.children, actions.onSelectTree)}
				</div>
				{#if target.hidden > 0}
					<div class="mt-0.5 px-2 text-[11px] text-base-500">
						{$i18n.t('+{{n}} more not loaded (use “+ more” in the graph)', { n: target.hidden })}
					</div>
				{/if}
			</div>
		{/if}
	</div>
{:else if target.type === 'links'}
	<div class="space-y-3">
		<div class="text-sm font-medium">
			{relName(target.links[0]?.rel_type ?? '')}
			<span class="font-normal text-base-500">· {target.links.length} {target.links.length === 1 ? $i18n.t('link') : $i18n.t('links')}</span>
		</div>
		{#each target.links.slice(0, 40) as l, i (`${l.id ?? i}`)}
			{@const ts = tierOf(l.tier)}
			<div class="space-y-1 rounded-xl border border-base-100 p-2 text-xs dark:border-base-800">
				<div class="flex flex-wrap items-center gap-1">
					{#if l.outside_source}
						<button class="max-w-full truncate font-medium hover:underline" onclick={() => actions.onOutside(l.outside_source!)}
							>{l.outside_source.label}{l.outside_source.page_number ? ` (p.${l.outside_source.page_number})` : ''}</button
						>
					{:else}
						<button class="max-w-full truncate font-medium hover:underline" onclick={() => actions.onSelectTree(l.source)}
							>{target.names[l.source] ?? l.source}</button
						>
					{/if}
					<span class="text-base-500">→</span>
					{#if l.outside_target}
						<button class="max-w-full truncate font-medium hover:underline" onclick={() => actions.onOutside(l.outside_target!)}
							>{l.outside_target.label}{l.outside_target.page_number ? ` (p.${l.outside_target.page_number})` : ''}</button
						>
					{:else}
						<button class="max-w-full truncate font-medium hover:underline" onclick={() => actions.onSelectTree(l.target)}
							>{target.names[l.target] ?? l.target}</button
						>
					{/if}
				</div>
				<div class="flex flex-wrap items-center gap-1.5 text-[11px] text-base-500">
					<span class="rounded-full px-1.5 text-white" style="background: {ts.color}">{humanize(l.tier.toLowerCase())}</span>
					{#if l.status}<span>{humanize(l.status)}</span>{/if}
					{#if l.confidence !== null}<span>· {pct(l.confidence)}</span>{/if}
					{#if l.evidence_count !== null}<span>· {l.evidence_count} {$i18n.t('evidence')}</span>{/if}
					{#if l.id}
						<button class="ml-auto rounded-md px-1.5 hover:bg-base-100 dark:hover:bg-base-800" onclick={() => (openLink = openLink === l.id ? null : l.id)}
							>{openLink === l.id ? $i18n.t('Hide evidence') : $i18n.t('Evidence')}</button
						>
					{/if}
				</div>
				{#if l.id && openLink === l.id}
					<div class="pt-1"><EdgePanel {vid} edge={linkEdge(l)} /></div>
				{/if}
			</div>
		{/each}
	</div>
{:else if target.type === 'outside'}
	{@const o = target.target}
	<div class="space-y-3">
		<div class="border-l-4 border-dashed border-slate-400 pl-2.5">
			<div class="font-medium break-words">{o.label}</div>
			<div class="text-xs text-base-500">
				{kindLabel(o.kind)}{o.page_number ? ` · ${$i18n.t('page')} ${o.page_number}` : ''} · {$i18n.t('outside this page')}
			</div>
		</div>
		<button
			class="rounded-xl bg-base-900 px-3 py-1.5 text-xs text-white transition hover:bg-base-850 dark:bg-base-100 dark:text-base-900"
			onclick={() => actions.onOutside(o)}>{$i18n.t('Go there')}</button
		>
		{#if target.from.length}
			<div class="text-xs text-base-500">{$i18n.t('Linked with')}: {target.from.join(', ')}</div>
		{/if}
	</div>
{/if}
