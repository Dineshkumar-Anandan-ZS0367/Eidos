<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Page viewer: the page render with region boxes, an optional highlighted box (from a chat source, a graph
	// node or an evidence row), prev/next navigation and a side list of regions.
	import { tick } from 'svelte';
	import { goto } from '$app/navigation';
	import {
		findPageByNumber,
		getDocument,
		getPage,
		graphHref,
		pageImageUrl,
		type BBox,
		type PageDetail,
		type PageRegion
	} from '$lib/api';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import { humanize } from './util';


	let {
		vid,
		pageNumber,
		pageId = null,
		highlight = null,
		highlightLabel = null,
		regionId = null
	}: {
		vid: string;
		pageNumber: number;
		pageId?: string | null;
		highlight?: BBox | null;
		highlightLabel?: string | null;
		regionId?: string | null;
	} = $props();

	let detail = $state<PageDetail | null>(null);
	let totalPages = $state<number | null>(null);
	let docTitle = $state('');
	let loading = $state(true);
	let error = $state('');
	let imgLoaded = $state(false);
	let imgError = $state(false);
	let selectedRegion = $state<string | null>(null);
	let hoverRegion = $state<string | null>(null);
	let showRegions = $state(true);
	let showLabels = $state(true);
	let zoom = $state(1);
	let pageInput = $state('');
	let scroller: HTMLDivElement;

	// -------------------------------------------------------------------------------------- loading
	$effect(() => {
		const v = vid;
		getDocument(v)
			.then((d) => {
				totalPages = d.pages ?? null;
				docTitle = d.title || d.filename;
			})
			.catch(() => {
				totalPages = null;
			});
	});

	$effect(() => {
		const v = vid;
		const n = pageNumber;
		const pid = pageId;
		pageInput = String(n);
		loading = true;
		error = '';
		detail = null;
		imgLoaded = false;
		imgError = false;
		selectedRegion = regionId;
		(async () => {
			try {
				let id = pid;
				if (!id) {
					const p = await findPageByNumber(v, n);
					if (!p) throw new Error($i18n.t('Page {{n}} was not found in this document.', { n }));
					id = p.page_id;
				}
				const d = await getPage(id);
				if (v === vid && n === pageNumber) detail = d;
			} catch (e) {
				error = (e as Error).message;
			} finally {
				loading = false;
			}
		})();
	});

	// -------------------------------------------------------------------------------------- regions
	const COLORS: [RegExp, string][] = [
		[/^view|drawing_view/, '#22c55e'],
		[/title/, '#eab308'],
		[/note|text|paragraph|spec/, '#3b82f6'],
		[/table|schedule|legend|bom|list/, '#f97316'],
		[/drawing_area|sheet|frame|border/, '#0d9488'],
		[/residual/, '#ef4444'],
		[/revision|rev_/, '#a855f7'],
		[/detail|section/, '#06b6d4'],
		[/stamp|logo|signature/, '#db2777']
	];
	const colorFor = (t: string | null | undefined) => {
		const s = (t ?? '').toLowerCase();
		for (const [re, c] of COLORS) if (re.test(s)) return c;
		return '#64748b';
	};

	const regions = $derived(
		(detail?.regions ?? [])
			.filter((r) => r.bbox)
			.slice()
			.sort(
				(a, b) =>
					a.region_type.localeCompare(b.region_type) || (a.bbox?.y0 ?? 0) - (b.bbox?.y0 ?? 0)
			)
	);
	const regionName = (r: PageRegion) =>
		r.label || humanize(r.region_subtype) || humanize(r.region_type);

	// area-descending draw order so small boxes stay clickable on top of big ones
	const drawOrder = $derived(
		regions
			.slice()
			.sort(
				(a, b) =>
					(b.bbox!.x1 - b.bbox!.x0) * (b.bbox!.y1 - b.bbox!.y0) -
					(a.bbox!.x1 - a.bbox!.x0) * (a.bbox!.y1 - a.bbox!.y0)
			)
	);

	const pct = (v: number) => `${Math.max(0, Math.min(1, v)) * 100}%`;

	const scrollToBox = async (b: BBox | null | undefined) => {
		if (!b || !scroller) return;
		await tick();
		const img = scroller.querySelector('img');
		if (!img) return;
		const w = img.clientWidth;
		const h = img.clientHeight;
		const cx = ((b.x0 + b.x1) / 2) * w;
		const cy = ((b.y0 + b.y1) / 2) * h;
		scroller.scrollTo({
			left: Math.max(0, cx - scroller.clientWidth / 2),
			top: Math.max(0, cy - scroller.clientHeight / 2),
			behavior: 'smooth'
		});
	};

	const pickRegion = (r: PageRegion) => {
		selectedRegion = selectedRegion === r.id ? null : r.id;
		if (selectedRegion) scrollToBox(r.bbox);
	};

	// -------------------------------------------------------------------------------------- navigation
	const go = (n: number) => {
		if (!Number.isFinite(n) || n < 1) return;
		if (totalPages && n > totalPages) return;
		goto(`/eidos/page?vid=${encodeURIComponent(vid)}&page=${n}`);
	};

	const setZoom = (z: number) => (zoom = Math.max(0.5, Math.min(4, z)));
</script>

<div class="flex flex-col gap-2">
	<!-- toolbar -->
	<div class="flex flex-wrap items-center gap-2">
		<div class="flex items-center gap-1">
			<button
				class="rounded-lg border border-base-200 p-1.5 transition hover:bg-base-50 disabled:opacity-40 dark:border-base-700 dark:hover:bg-base-850"
				aria-label={$i18n.t('Previous page')}
				disabled={pageNumber <= 1}
				onclick={() => go(pageNumber - 1)}><Icon name="chevron-left" class="size-4" /></button
			>
			<input
				class="w-16 rounded-lg border border-base-200 bg-transparent px-2 py-1 text-center text-sm dark:border-base-700"
				type="number"
				min="1"
				max={totalPages ?? undefined}
				bind:value={pageInput}
				onkeydown={(e) => e.key === 'Enter' && go(parseInt(pageInput))}
				onblur={() => parseInt(pageInput) !== pageNumber && go(parseInt(pageInput))}
				aria-label={$i18n.t('Page number')}
			/>
			<span class="text-sm text-base-500">/ {totalPages ?? '?'}</span>
			<button
				class="rounded-lg border border-base-200 p-1.5 transition hover:bg-base-50 disabled:opacity-40 dark:border-base-700 dark:hover:bg-base-850"
				aria-label={$i18n.t('Next page')}
				disabled={totalPages !== null && pageNumber >= totalPages}
				onclick={() => go(pageNumber + 1)}><Icon name="chevron-right" class="size-4" /></button
			>
		</div>

		<div class="flex items-center gap-1 text-sm">
			<button
				class="rounded-lg border border-base-200 px-2 py-0.5 dark:border-base-700"
				onclick={() => setZoom(zoom / 1.25)}
				aria-label={$i18n.t('Zoom out')}>−</button
			>
			<button
				class="w-14 rounded-lg px-1 py-0.5 text-xs text-base-500"
				onclick={() => setZoom(1)}
				title={$i18n.t('Fit width')}>{Math.round(zoom * 100)}%</button
			>
			<button
				class="rounded-lg border border-base-200 px-2 py-0.5 dark:border-base-700"
				onclick={() => setZoom(zoom * 1.25)}
				aria-label={$i18n.t('Zoom in')}>+</button
			>
		</div>

		<label class="flex items-center gap-1 text-xs">
			<input type="checkbox" bind:checked={showRegions} />{$i18n.t('Regions')}
		</label>
		<label class="flex items-center gap-1 text-xs">
			<input type="checkbox" bind:checked={showLabels} />{$i18n.t('Labels')}
		</label>

		<div class="ml-auto min-w-0 truncate text-xs text-base-500">
			{#if docTitle}{docTitle} ·
			{/if}{$i18n.t('page')}
			{pageNumber}{detail?.printed_label ? ` (${detail.printed_label})` : ''}{detail?.family
				? ` · ${humanize(detail.family)}`
				: ''}
		</div>
	</div>

	{#if detail?.toc_path?.length}
		<div class="flex flex-wrap items-center gap-1 text-xs text-base-500">
			{#each detail.toc_path as t, i (t.id)}
				{#if i > 0}<span>›</span>{/if}
				<a class="hover:underline" href={graphHref(vid, 'toc_node', t.id)}
					>{t.doc_number ? `${t.doc_number} ` : ''}{t.title ?? ''}</a
				>
			{/each}
		</div>
	{/if}

	<div class="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_18rem]">
		<!-- page image -->
		<div
			bind:this={scroller}
			class="relative h-[calc(100dvh-13rem)] min-h-[420px] overflow-auto rounded-2xl border border-base-100 bg-base-50 dark:border-base-800 dark:bg-base-950"
		>
			{#if loading}
				<div class="flex h-full items-center justify-center"><Spinner className="size-6" /></div>
			{:else if error}
				<div class="p-6 text-sm text-red-500">{error}</div>
			{:else if detail}
				<div class="relative mx-auto" style="width: {zoom * 100}%">
					<img
						src={pageImageUrl(detail.page_id, 2000)}
						alt={`${$i18n.t('Page')} ${detail.page_number}`}
						class="block w-full select-none bg-white"
						draggable="false"
						onload={() => {
							imgLoaded = true;
							scrollToBox(highlight ?? regions.find((r) => r.id === selectedRegion)?.bbox ?? null);
						}}
						onerror={() => (imgError = true)}
					/>
					{#if imgLoaded}
						<svg
							class="pointer-events-none absolute inset-0 h-full w-full"
							viewBox="0 0 1 1"
							preserveAspectRatio="none"
						>
							{#if showRegions}
								{#each drawOrder as r (r.id)}
									{@const c = colorFor(r.region_type)}
									{@const on = selectedRegion === r.id || hoverRegion === r.id}
									<rect
										x={r.bbox!.x0}
										y={r.bbox!.y0}
										width={Math.max(0, r.bbox!.x1 - r.bbox!.x0)}
										height={Math.max(0, r.bbox!.y1 - r.bbox!.y0)}
										fill={c}
										fill-opacity={on ? 0.18 : 0.05}
										stroke={c}
										stroke-width={on ? 3 : 1.5}
										vector-effect="non-scaling-stroke"
										class="pointer-events-auto cursor-pointer"
										role="button"
										tabindex="-1"
										aria-label={regionName(r)}
										onclick={() => pickRegion(r)}
										onkeydown={() => {}}
										onmouseenter={() => (hoverRegion = r.id)}
										onmouseleave={() => (hoverRegion = null)}
									/>
								{/each}
							{/if}
							{#if highlight}
								<rect
									x={highlight.x0}
									y={highlight.y0}
									width={Math.max(0, highlight.x1 - highlight.x0)}
									height={Math.max(0, highlight.y1 - highlight.y0)}
									fill="#facc15"
									fill-opacity="0.12"
									stroke="#f59e0b"
									stroke-width="3"
									vector-effect="non-scaling-stroke"
									class="eidos-pulse"
								/>
							{/if}
						</svg>
						{#if showRegions && showLabels}
							{#each regions as r (r.id)}
								{@const c = colorFor(r.region_type)}
								<div
									class="pointer-events-none absolute max-w-[40%] -translate-y-full truncate rounded-t px-1 text-[10px] leading-4 text-white"
									style="left: {pct(r.bbox!.x0)}; top: {pct(
										r.bbox!.y0
									)}; background: {c}; opacity: {selectedRegion === r.id || hoverRegion === r.id
										? 1
										: 0.8}"
								>
									{regionName(r)}
								</div>
							{/each}
						{/if}
						{#if highlight && highlightLabel}
							<div
								class="pointer-events-none absolute max-w-[50%] -translate-y-full truncate rounded-t bg-amber-500 px-1.5 text-[11px] leading-4 font-medium text-white"
								style="left: {pct(highlight.x0)}; top: {pct(highlight.y0)}"
							>
								{highlightLabel}
							</div>
						{/if}
					{/if}
				</div>
				{#if imgError}
					<div class="p-6 text-sm text-red-500">
						{$i18n.t('The page image could not be loaded.')}
					</div>
				{/if}
			{/if}
		</div>

		<!-- regions list -->
		<aside
			class="min-w-0 overflow-y-auto rounded-2xl border border-base-100 p-2 dark:border-base-800 lg:h-[calc(100dvh-13rem)]"
		>
			<div class="flex items-center justify-between px-1 pb-1.5">
				<span class="text-sm font-medium">{$i18n.t('Regions')} ({regions.length})</span>
				{#if detail}
					<a
						class="text-xs text-base-500 hover:underline"
						href={graphHref(vid, 'page', detail.page_id)}>{$i18n.t('Page in graph')}</a
					>
				{/if}
			</div>
			{#if detail && !regions.length}
				<div class="px-1 text-xs text-base-500">
					{$i18n.t('No regions on this page yet (process the document first).')}
				</div>
			{/if}
			<div class="space-y-0.5">
				{#each regions as r (r.id)}
					<div
						class="group flex items-center gap-2 rounded-lg px-1.5 py-1 text-xs transition {selectedRegion ===
						r.id
							? 'bg-base-100 dark:bg-base-850'
							: 'hover:bg-base-50 dark:hover:bg-base-850/60'}"
						onmouseenter={() => (hoverRegion = r.id)}
						onmouseleave={() => (hoverRegion = null)}
						role="listitem"
					>
						<span
							class="inline-block size-2.5 shrink-0 rounded-sm"
							style="background: {colorFor(r.region_type)}"
						></span>
						<button class="min-w-0 flex-1 text-left" onclick={() => pickRegion(r)}>
							<div class="truncate">{regionName(r)}</div>
							<div class="truncate text-[11px] text-base-500">
								{humanize(r.region_type)}{r.region_subtype
									? ` · ${humanize(r.region_subtype)}`
									: ''}
							</div>
						</button>
						<a
							class="shrink-0 rounded-md px-1.5 py-0.5 text-[11px] text-base-500 opacity-70 transition hover:bg-base-100 hover:opacity-100 dark:hover:bg-base-800"
							href={graphHref(vid, 'region', r.id)}
							title={$i18n.t('Open this region in the knowledge graph')}>{$i18n.t('Show in graph')}</a
						>
					</div>
				{/each}
			</div>
		</aside>
	</div>
</div>

<style>
	:global(.eidos-pulse) {
		animation: eidos-pulse 1.4s ease-in-out infinite;
	}
	@keyframes eidos-pulse {
		0%,
		100% {
			stroke-opacity: 1;
			fill-opacity: 0.12;
		}
		50% {
			stroke-opacity: 0.35;
			fill-opacity: 0.3;
		}
	}
</style>
