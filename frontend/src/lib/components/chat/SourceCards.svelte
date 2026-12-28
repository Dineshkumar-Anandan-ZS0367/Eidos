<script lang="ts">
	// Sources under an answer, as physical cards: crop thumbnail printed on photo paper, section path, page, view,
	// snippet, evidence badges (icon + text); links to the page viewer and the graph.
	import {
		graphHref,
		pageViewerHref,
		resolveEidosUrl,
		type BBox,
		type ChatSource
	} from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';

	let {
		sources = [],
		open = $bindable(true),
		showHeader = true
	}: { sources: ChatSource[]; open?: boolean; showHeader?: boolean } = $props();

	let failed = $state<Record<number, boolean>>({});

	const bboxOf = (s: ChatSource): BBox | null => {
		const l = s.page_link;
		if (!l) return null;
		const v = [l.x0, l.y0, l.x1, l.y1];
		return v.every((x) => typeof x === 'number' && Number.isFinite(x))
			? { x0: l.x0!, y0: l.y0!, x1: l.x1!, y1: l.y1! }
			: null;
	};

	// Evidence engine badges
	const KIND: Record<string, string> = {
		drawing_view: 'Drawing view',
		page_image: 'Page image',
		vision_observation: 'Vision check'
	};
	const BASIS: Record<string, string> = {
		drawing_shows: 'Drawing shows',
		text_states: 'Text states',
		inferred: 'Inferred'
	};

	const pageLabel = (s: ChatSource) => {
		const p = s.printed_label || (s.page_number ?? s.page_link?.page);
		return p !== null && p !== undefined && p !== '' ? `p. ${p}` : '';
	};
</script>

{#if sources.length}
	<div class="mt-3">
		{#if showHeader}
			<button
				class="sk-focusable sk-muted flex min-h-8 items-center gap-1 rounded-lg text-xs font-medium hover:text-[var(--sk-ink)]"
				aria-expanded={open}
				onclick={() => (open = !open)}
			>
				<Icon name={open ? 'chevron-down' : 'chevron-right'} class="size-3.5" />
				Sources ({sources.length})
			</button>
		{/if}
		{#if open}
			<ul class="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2" aria-label="Sources">
				{#each sources as s, i (`${s.n}|${i}`)}
					{@const img = resolveEidosUrl(s.thumb_url ?? s.crop_url)}
					<li
						class="sk-card sk-card--lift sk-spring-in flex gap-3 p-3 text-xs"
						style="animation-delay: {Math.min(i, 8) * 35}ms"
					>
						{#if img && !failed[i]}
							<div class="print shrink-0">
								<img
									src={img}
									alt="Crop of source {s.n}{s.view_label ? `, ${s.view_label}` : ''}"
									loading="lazy"
									class="h-20 w-24 bg-white object-contain"
									onerror={() => (failed = { ...failed, [i]: true })}
								/>
							</div>
						{/if}
						<div class="min-w-0 flex-1 space-y-1">
							<div class="flex items-start gap-1.5">
								<span
									class="sk-inset sk-num mt-px inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-md px-1 text-[10.5px] font-bold"
									aria-label="Source {s.n}">{s.n}</span
								>
								<span class="sk-ink min-w-0 leading-snug font-semibold">
									{s.doc_number ? `${s.doc_number} · ` : ''}{s.title || 'Untitled'}
								</span>
								{#if s.uncertain}
									<span class="sk-badge sk-badge--warn ml-auto shrink-0" title="Reached through a candidate or ambiguous link"
										><Icon name="alert" class="size-3" />unconfirmed</span
									>
								{/if}
							</div>
							{#if (s.evidence_kind && KIND[s.evidence_kind]) || (s.basis && BASIS[s.basis])}
								<div class="flex flex-wrap gap-1">
									{#if s.evidence_kind && KIND[s.evidence_kind]}
										<span class="sk-badge sk-badge--cool"><Icon name="image" class="size-3" />{KIND[s.evidence_kind]}</span>
									{/if}
									{#if s.basis && BASIS[s.basis]}
										<span class="sk-badge {s.basis === 'inferred' ? 'sk-badge--warn' : ''}"
											><Icon name={s.basis === 'inferred' ? 'info' : s.basis === 'drawing_shows' ? 'eye' : 'document'} class="size-3" />{BASIS[s.basis]}</span
										>
									{/if}
								</div>
							{/if}
							{#if s.section_path?.length}
								<div class="sk-muted truncate" title={s.section_path.join(' › ')}>
									{s.section_path.join(' › ')}
								</div>
							{/if}
							<div class="sk-muted">
								{[pageLabel(s), s.view_label, s.object_type?.replace(/_/g, ' ')]
									.filter(Boolean)
									.join(' · ')}
							</div>
							{#if s.snippet}
								<div class="sk-ink-2 line-clamp-3">{s.snippet}</div>
							{/if}
							<div class="flex flex-wrap gap-1.5 pt-1">
								{#if s.page_link}
									<a
										class="sk-btn sk-btn--sm"
										href={pageViewerHref(
											s.page_link.vid,
											s.page_link.page,
											bboxOf(s),
											s.page_link.label ?? s.view_label
										)}
										><Icon name="page" class="size-3.5" />Open page<span class="sr-only"> of source {s.n}</span></a
									>
								{/if}
								{#if s.graph_link}
									<a class="sk-btn sk-btn--sm" href={graphHref(s.graph_link.vid, s.graph_link.kind, s.graph_link.id)}
										><Icon name="graph" class="size-3.5" />Graph<span class="sr-only"> of source {s.n}</span></a
									>
								{/if}
							</div>
						</div>
					</li>
				{/each}
			</ul>
		{/if}
	</div>
{/if}

<style>
	/* a crop printed on photo paper, pinned to the card */
	.print {
		padding: 4px;
		border-radius: 6px;
		background: #fff;
		box-shadow:
			0 0 0 1px rgb(16 24 40 / 0.12),
			0 2px 4px rgb(16 24 40 / 0.15),
			0 8px 14px -8px rgb(16 24 40 / 0.35);
		transform: rotate(-1.2deg);
	}
	.print img {
		border-radius: 2px;
	}
	@media (prefers-reduced-motion: reduce) {
		.print {
			transform: none;
		}
	}
</style>
