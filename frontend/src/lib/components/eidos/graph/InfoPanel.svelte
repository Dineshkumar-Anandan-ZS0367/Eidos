<script lang="ts" module>
	import type { NodeInfo } from '$lib/api/graph';
	// shared across mounts: the panel is re-created when the selection changes
	const infoCache = new Map<string, NodeInfo>();
</script>

<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Right panel for one graph node: everything /api/graph/node/{kind}/{id}/info links to it, as sections.
	// Every listed item is clickable and asks the parent to select or reveal it in the canvas.
	import { graphNodeInfo, infoImage, pageViewerHref, type InfoItem, type KgEdge } from '$lib/api/graph';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import EdgePanel from './EdgePanel.svelte';
	import { humanize, kindLabel } from './kg';
	import { COVERAGE_COLOR, pct, provOf, tierOf } from './classified';
	import { formatValue } from '../util';

	let {
		vid,
		kind,
		id,
		label = '',
		color = '#64748b',
		currentPageId = null,
		onReveal,
		onFree,
		onPageFocus
	}: {
		vid: string;
		kind: string;
		id: string;
		label?: string;
		color?: string;
		currentPageId?: string | null;
		onReveal: (item: InfoItem) => void;
		onFree?: (kind: string, id: string) => void;
		onPageFocus?: (pageId: string) => void;
	} = $props();

	let info = $state<NodeInfo | null>(null);
	let loading = $state(false);
	let error = $state('');
	let imgFailed = $state<Record<string, boolean>>({});
	let textOpen = $state(true);
	let openGroups = $state<Record<string, boolean>>({});
	let openEdge = $state<string | null>(null);

	$effect(() => {
		const key = `${kind}|${id}`;
		error = '';
		imgFailed = {};
		openEdge = null;
		openGroups = {};
		const hit = infoCache.get(key);
		if (hit) {
			info = hit;
			textOpen = (hit.text?.length ?? 0) < 600;
			return;
		}
		info = null;
		loading = true;
		graphNodeInfo(kind, id)
			.then((r) => {
				infoCache.set(key, r);
				if (`${kind}|${id}` === key) {
					info = r;
					textOpen = (r.text?.length ?? 0) < 600;
				}
			})
			.catch((e) => {
				if (`${kind}|${id}` === key) error = (e as Error).message;
			})
			.finally(() => {
				if (`${kind}|${id}` === key) loading = false;
			});
	});

	const h = $derived(info?.header ?? null);
	const prov = $derived(provOf(h?.provenance));
	const headImg = $derived(h ? infoImage(h) : null);
	const provDetail = $derived(
		h?.provenance
			? [
					h.provenance.model,
					h.provenance.stage ? `stage ${h.provenance.stage}` : null,
					h.provenance.prompt_version ? `prompt ${h.provenance.prompt_version}` : null,
					h.provenance.run_id ? `run ${String(h.provenance.run_id).slice(0, 8)}` : null
				]
					.filter(Boolean)
					.join(' · ')
			: ''
	);
	const relTotal = $derived(info?.relationships.reduce((a, g) => a + g.items.length, 0) ?? 0);
	const childTotal = $derived(info?.children.reduce((a, g) => a + g.count, 0) ?? 0);

	const STATUS_TONE: Record<string, string> = {
		confirmed: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
		verified: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
		candidate: 'bg-amber-500/15 text-amber-700 dark:text-amber-300',
		rejected: 'bg-red-500/15 text-red-700 dark:text-red-300',
		open: 'bg-red-500/15 text-red-700 dark:text-red-300'
	};
	const tone = (s: string | null | undefined) =>
		STATUS_TONE[(s ?? '').toLowerCase()] ?? 'bg-base-500/15 text-base-700 dark:text-base-300';

	const relName = (r: string) => r.replace(/_/g, ' ').toLowerCase();

	const edgeOf = (edgeId: string, rel: string, tier: string, status: string | null): KgEdge => ({
		id: edgeId,
		source: '',
		target: '',
		rel_type: rel,
		tier,
		status,
		confidence: null,
		origin: 'stored',
		family: null
	});

	const itemLine = (it: InfoItem) =>
		[it.type ? humanize(it.type) : kindLabel(it.kind), it.page_number ? `p.${it.page_number}` : null]
			.filter(Boolean)
			.join(' · ');
</script>

{#snippet itemButton(it: InfoItem)}
	<button
		class="flex w-full min-w-0 items-center gap-2 rounded-lg px-2 py-1 text-left text-xs transition hover:bg-base-50 dark:hover:bg-base-850"
		onclick={() => onReveal(it)}
		title={$i18n.t('Show in the graph')}
	>
		<span class="min-w-0 flex-1 truncate">{it.label}</span>
		<span class="shrink-0 text-[11px] text-base-500">{itemLine(it)}</span>
	</button>
{/snippet}

{#snippet section(title: string, count: number | null)}
	<div class="mb-1 flex items-center gap-2 text-[11px] font-semibold tracking-wide text-base-500 uppercase">
		<span>{title}</span>
		{#if count !== null}<span class="rounded-full bg-base-100 px-1.5 font-normal dark:bg-base-800">{count}</span>{/if}
	</div>
{/snippet}

<div class="space-y-4">
	<!-- header -->
	<div class="border-l-4 pl-2.5" style="border-color: {color}">
		<div class="font-medium leading-snug break-words">{h?.label || label || id}</div>
		<div class="mt-0.5 flex flex-wrap items-center gap-1 text-xs text-base-500">
			<span>{kindLabel(h?.kind ?? kind)}</span>
			{#if h?.type}<span>· {humanize(h.type)}</span>{/if}
			{#if h?.page_number}<span>· {$i18n.t('page')} {h.page_number}{h.printed_label ? ` (${h.printed_label})` : ''}</span>{/if}
		</div>
		{#if h}
			<div class="mt-1.5 flex flex-wrap items-center gap-1">
				{#if prov}
					<span
						class="inline-flex items-center gap-1 rounded-full px-2 py-px text-[11px] font-medium text-white"
						style="background: {prov.color}"
						title={provDetail || prov.label}
						>{prov.label}{h.confidence !== null ? ` · ${pct(h.confidence)}` : ''}</span
					>
				{:else if h.confidence !== null}
					<span class="rounded-full bg-base-100 px-2 py-px text-[11px] dark:bg-base-800">{pct(h.confidence)}</span>
				{/if}
				{#if h.status}
					<span class="rounded-full px-2 py-px text-[11px] {tone(h.status)}">{humanize(h.status)}</span>
				{/if}
				{#if h.observed_type && h.normalized_type && h.observed_type !== h.normalized_type}
					<span class="rounded-full bg-base-100 px-2 py-px text-[11px] dark:bg-base-800"
						>{h.observed_type} → {h.normalized_type}</span
					>
				{/if}
			</div>
			{#if provDetail}<div class="mt-1 text-[11px] text-base-500">{provDetail}</div>{/if}
		{/if}
	</div>

	<div class="flex flex-wrap gap-1.5">
		{#if h?.page_number}
			<a
				class="rounded-xl border border-base-200 px-2.5 py-1 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
				href={pageViewerHref(vid, h.page_number, h.bbox, h.label)}>{$i18n.t('Open page')}</a
			>
		{/if}
		{#if h?.page_id && h.page_id !== currentPageId && onPageFocus && kind !== 'toc_node'}
			<button
				class="rounded-xl border border-base-200 px-2.5 py-1 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
				onclick={() => onPageFocus!(h!.page_id!)}>{$i18n.t('Page focus')}</button
			>
		{/if}
		{#if onFree}
			<button
				class="rounded-xl border border-base-200 px-2.5 py-1 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
				title={$i18n.t('Explore this node in the free-expand canvas')}
				onclick={() => onFree!(kind, id)}>{$i18n.t('Free expand')}</button
			>
		{/if}
	</div>

	{#if loading}
		<div class="py-4"><Spinner className="size-5" /></div>
	{:else if error}
		<div class="text-xs text-red-500">{error}</div>
	{/if}

	{#if info && h}
		{#if headImg && !imgFailed.head}
			<img
				src={headImg}
				alt={h.label}
				loading="lazy"
				class="max-h-72 w-full rounded-lg border border-base-100 bg-white object-contain dark:border-base-800"
				onerror={() => (imgFailed = { ...imgFailed, head: true })}
			/>
		{/if}

		<!-- text and structured fields -->
		{#if info.text || info.fields.length}
			<div>
				{@render section($i18n.t('Content'), null)}
				{#if info.fields.length}
					<dl class="grid grid-cols-[minmax(6rem,auto)_1fr] gap-x-3 gap-y-1 text-xs">
						{#each info.fields as [k, v] (k)}
							<dt class="text-base-500">{humanize(k)}</dt>
							<dd class="min-w-0 break-words">{formatValue(v)}</dd>
						{/each}
					</dl>
				{/if}
				{#if info.text}
					<div class="mt-1.5 rounded-xl border border-base-100 dark:border-base-800">
						<button
							class="flex w-full items-center justify-between px-3 py-1 text-xs font-medium"
							onclick={() => (textOpen = !textOpen)}
						>
							<span>{$i18n.t('Text')} <span class="font-normal text-base-500">({info.text.length.toLocaleString()} chars)</span></span>
							<span class="text-base-500">{textOpen ? '−' : '+'}</span>
						</button>
						{#if textOpen}
							<pre class="max-h-64 overflow-auto px-3 pb-2 font-mono text-[11px] break-words whitespace-pre-wrap">{info.text.slice(0, 4000)}</pre>
						{/if}
					</div>
				{/if}
			</div>
		{/if}

		<!-- table preview -->
		{#if info.table}
			<div>
				{@render section(info.table.title ?? $i18n.t('Table'), info.table.total_rows ?? info.table.rows.length)}
				<div class="max-h-64 overflow-auto rounded-xl border border-base-100 dark:border-base-800">
					<table class="w-full text-left text-[11px]">
						{#if info.table.header.length}
							<thead class="sticky top-0 bg-orange-500/10 backdrop-blur">
								<tr>
									{#each info.table.header as c, i (i)}<th class="px-2 py-1 font-medium">{c}</th>{/each}
								</tr>
							</thead>
						{/if}
						<tbody>
							{#each info.table.rows.slice(0, 15) as r, i (i)}
								<tr class="border-t border-base-50 dark:border-base-850">
									{#each r as c, j (j)}<td class="px-2 py-0.5 align-top">{c}</td>{/each}
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
				{#if info.table.rows.length > 15}
					<div class="mt-0.5 text-[11px] text-base-500">
						{$i18n.t('{{n}} of {{t}} rows shown', { n: 15, t: info.table.total_rows ?? info.table.rows.length })}
					</div>
				{/if}
			</div>
		{/if}

		<!-- contained in -->
		{#if info.ancestors.length}
			<div>
				{@render section($i18n.t('Contained in'), null)}
				<div class="space-y-0.5">
					{#each info.ancestors as a, i (`${a.kind}|${a.id}`)}
						<div style="padding-left: {i * 10}px" class="flex items-center gap-1">
							<span class="text-[11px] text-base-400">{i ? '└' : ''}</span>
							<div class="min-w-0 flex-1">{@render itemButton(a)}</div>
						</div>
					{/each}
				</div>
			</div>
		{/if}

		<!-- contains -->
		{#if info.children.length}
			<div>
				{@render section($i18n.t('Contains'), childTotal)}
				<div class="space-y-1">
					{#each info.children as g (g.group)}
						<div class="rounded-xl border border-base-100 dark:border-base-800">
							<button
								class="flex w-full items-center justify-between px-2.5 py-1 text-xs"
								onclick={() => (openGroups = { ...openGroups, [g.group]: !openGroups[g.group] })}
							>
								<span class="font-medium">{humanize(g.group)}</span>
								<span class="text-base-500">{g.count} {openGroups[g.group] ? '−' : '+'}</span>
							</button>
							{#if openGroups[g.group]}
								<div class="max-h-60 overflow-y-auto px-1 pb-1">
									{#each g.items as it (`${it.kind}|${it.id}`)}{@render itemButton(it)}{/each}
									{#if g.count > g.items.length}
										<div class="px-2 py-0.5 text-[11px] text-base-500">
											{$i18n.t('+{{n}} more', { n: g.count - g.items.length })}
										</div>
									{/if}
								</div>
							{/if}
						</div>
					{/each}
				</div>
			</div>
		{/if}

		<!-- relationships -->
		{#if info.relationships.length}
			<div>
				{@render section($i18n.t('Relationships'), relTotal)}
				<div class="space-y-2">
					{#each info.relationships as g (`${g.rel_type}|${g.direction}`)}
						<div>
							<div class="mb-0.5 flex items-center gap-1.5 text-xs">
								<span class="text-base-500">{g.direction === 'out' ? '→' : '←'}</span>
								<code class="rounded bg-base-100 px-1 dark:bg-base-800">{relName(g.rel_type)}</code>
								<span class="text-base-500">{g.items.length}</span>
							</div>
							<div class="space-y-0.5 border-l border-base-100 pl-2 dark:border-base-800">
								{#each g.items.slice(0, 30) as r, i (`${r.edge_id ?? i}|${r.target.id}`)}
									{@const ts = tierOf(r.tier)}
									<div>
										<div class="flex items-center gap-1.5">
											<svg width="18" height="6" class="shrink-0" aria-hidden="true"
												><line
													x1="0"
													y1="3"
													x2="18"
													y2="3"
													stroke={ts.color}
													stroke-width="2"
													stroke-dasharray={ts.line === 'dashed' ? '4 3' : ts.line === 'dotted' ? '1 3' : ''}
												/></svg
											>
											<div class="min-w-0 flex-1">{@render itemButton(r.target)}</div>
											{#if r.status}
												<span class="shrink-0 rounded-full px-1.5 text-[10px] {tone(r.status)}">{r.status}</span>
											{/if}
											{#if r.edge_id}
												<button
													class="shrink-0 rounded-md px-1 text-[10px] text-base-500 hover:bg-base-100 dark:hover:bg-base-800"
													title={$i18n.t('Evidence for this link')}
													onclick={() => (openEdge = openEdge === r.edge_id ? null : r.edge_id)}
													>{r.evidence_count ? `${r.evidence_count} ev` : 'ev'}</button
												>
											{:else if r.evidence_count}
												<span class="shrink-0 text-[10px] text-base-500">{r.evidence_count} ev</span>
											{/if}
										</div>
										{#if r.edge_id && openEdge === r.edge_id}
											<div class="my-1 rounded-xl border border-base-100 p-2 dark:border-base-800">
												<EdgePanel {vid} edge={edgeOf(r.edge_id, g.rel_type, r.tier, r.status)} />
											</div>
										{/if}
									</div>
								{/each}
								{#if g.items.length > 30}
									<div class="text-[11px] text-base-500">{$i18n.t('+{{n}} more', { n: g.items.length - 30 })}</div>
								{/if}
							</div>
						</div>
					{/each}
				</div>
			</div>
		{/if}

		<!-- evidence -->
		{#if info.evidence.length}
			<div>
				{@render section($i18n.t('Evidence'), info.evidence.length)}
				<div class="space-y-1.5">
					{#each info.evidence.slice(0, 10) as ev, i (ev.id ?? i)}
						{@const img = infoImage(ev)}
						<div class="space-y-1 rounded-xl border border-base-100 p-2 dark:border-base-800">
							{#if img && !imgFailed[`ev${i}`]}
								<img
									src={img}
									alt={ev.type ?? 'evidence'}
									loading="lazy"
									class="max-h-48 w-full rounded-lg bg-white object-contain"
									onerror={() => (imgFailed = { ...imgFailed, [`ev${i}`]: true })}
								/>
							{/if}
							<div class="text-[11px] text-base-500">
								{humanize(ev.type ?? 'evidence')}{ev.rel_type ? ` · ${relName(ev.rel_type)}` : ''}{ev.page_number
									? ` · page ${ev.page_number}`
									: ''}
							</div>
							{#if ev.text}
								<div class="font-mono text-[11px] break-words whitespace-pre-wrap">{ev.text.slice(0, 400)}</div>
							{/if}
							{#if ev.page_number}
								<a
									class="inline-block rounded-lg border border-base-200 px-2 py-0.5 text-[11px] transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
									href={pageViewerHref(vid, ev.page_number, ev.bbox, h.label)}
									>{$i18n.t('Open page {{n}}', { n: ev.page_number })}</a
								>
							{/if}
						</div>
					{/each}
				</div>
			</div>
		{/if}

		<!-- entities -->
		{#if info.entities.length}
			<div>
				{@render section($i18n.t('Entities'), info.entities.length)}
				<div class="flex flex-wrap gap-1">
					{#each info.entities.slice(0, 60) as e (`${e.kind}|${e.id}`)}
						<button
							class="rounded-full border border-pink-500/40 bg-pink-500/10 px-2 py-0.5 text-[11px] transition hover:bg-pink-500/20"
							title={e.type ? humanize(e.type) : ''}
							onclick={() => onReveal(e)}>{e.label}</button
						>
					{/each}
				</div>
			</div>
		{/if}

		<!-- coverage and review -->
		{#if info.coverage.length}
			<div>
				{@render section($i18n.t('Coverage'), info.coverage.length)}
				<div class="space-y-1.5">
					{#each info.coverage as c, i (String(c.id ?? i))}
						{@const state = String(c.state ?? '')}
						<div class="rounded-xl border border-base-100 p-2 text-xs dark:border-base-800">
							<div class="flex items-center gap-2">
								<span class="size-2 shrink-0 rounded-full" style="background: {COVERAGE_COLOR[state.toLowerCase()] ?? '#94a3b8'}"></span>
								<span class="font-medium">{humanize(String(c.stage ?? $i18n.t('Coverage')))}</span>
								{#if state}<span class="text-base-500">{humanize(state)}</span>{/if}
							</div>
							<dl class="mt-1 grid grid-cols-[minmax(6rem,auto)_1fr] gap-x-3 gap-y-0.5">
								{#each Object.entries(c).filter(([k, v]) => !['id', 'stage', 'state', 'updated_at'].includes(k) && v !== null && v !== '' && !(Array.isArray(v) && !v.length)) as [k, v] (k)}
									<dt class="text-base-500">{humanize(k)}</dt>
									<dd class="min-w-0 break-words">
										{typeof v === 'number' && /pct|ratio|share/.test(k) ? pct(v) : formatValue(v)}
									</dd>
								{/each}
							</dl>
						</div>
					{/each}
				</div>
			</div>
		{/if}
		{#if info.review.length}
			<div>
				{@render section($i18n.t('Review'), info.review.length)}
				<div class="space-y-1">
					{#each info.review as r, i (r.id || i)}
						<div class="flex items-start gap-2 rounded-lg bg-red-500/5 px-2 py-1 text-xs">
							<span class="mt-1 size-1.5 shrink-0 rounded-full bg-red-500"></span>
							<span class="min-w-0 flex-1 break-words">{r.title}</span>
							{#if r.status}<span class="shrink-0 rounded-full px-1.5 text-[10px] {tone(r.status)}">{r.status}</span>{/if}
						</div>
					{/each}
				</div>
			</div>
		{/if}

		{#if !info.text && !info.fields.length && !info.children.length && !info.relationships.length && !info.evidence.length && !info.entities.length && !info.table}
			<div class="text-xs text-base-500">{$i18n.t('Nothing else is linked to this node yet.')}</div>
		{/if}
	{/if}
</div>
