<script lang="ts">
	// The verified drawing of an explicit drawing request (meta.drawing, backend eidos.rag.drawing_lookup): the exact
	// page image served by /api/pages/{id}/image, its page / document provenance and how it was verified. Nothing is
	// shown as "the drawing" when the lookup could not verify one (status not_verified).
	import { pageViewerHref, resolveEidosUrl, type ChatDrawing } from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';

	let { drawing }: { drawing: ChatDrawing } = $props();

	let failed = $state<Record<string, boolean>>({});

	const LEVEL: Record<string, string> = {
		title_block: 'title block',
		title_block_terms: 'title block',
		toc_title: 'TOC entry',
		view_label: 'view label',
		identifier: 'printed identifier',
		vision_title: 'vision read of the title',
		copilot_evidence: 'Copilot evidence'
	};
	const withSide = (u: string, side: number) => `${u}${u.includes('?') ? '&' : '?'}max_side=${side}`;
</script>

{#if drawing.status === 'not_verified'}
	<div class="sk-inset mt-3 flex items-start gap-2 rounded-2xl px-3.5 py-2.5 text-sm" role="status">
		<Icon name="alert" class="mt-0.5 size-4 shrink-0 text-[var(--sk-warn)]" />
		<span class="sk-ink-2">No drawing of “{drawing.entity}” could be verified, so none is shown.</span>
	</div>
{:else if drawing.pages?.length}
	<div class="mt-3 space-y-3" aria-label="Requested drawing">
		{#each drawing.pages as p (p.page_id)}
			{@const src = resolveEidosUrl(withSide(p.image_url, 1600))}
			{@const href = p.version_id ? pageViewerHref(p.version_id, p.page_number, null, p.title) : null}
			<figure class="sk-card overflow-hidden p-2">
				{#if src && !failed[p.page_id]}
					<a href={href ?? src} class="block bg-white" title="Open page {p.page_number} in the page viewer">
						<img
							{src}
							alt="Page {p.page_number}: {p.title ?? drawing.entity}"
							class="max-h-[70vh] w-full bg-white object-contain"
							loading="lazy"
							onerror={() => (failed = { ...failed, [p.page_id]: true })}
						/>
					</a>
				{:else}
					<div class="sk-muted px-2 py-6 text-center text-sm">The page image could not be loaded.</div>
				{/if}
				<figcaption class="flex flex-wrap items-center gap-1.5 px-1 pt-2 text-xs">
					<span class="sk-inset sk-num inline-flex h-5 min-w-5 items-center justify-center rounded-md px-1 font-bold"
						>{p.n}</span
					>
					<span class="sk-ink font-semibold">{p.title ?? drawing.entity}</span>
					<span class="sk-muted">· p. {p.page_number}</span>
					{#if drawing.status === 'verified'}
						<span class="sk-badge sk-badge--cool"
							><Icon name="check" class="size-3" />Verified: {LEVEL[p.level ?? ''] ?? p.level}</span
						>
					{:else}
						<span class="sk-badge sk-badge--warn"><Icon name="info" class="size-3" />One of several matches</span>
					{/if}
					{#if href}
						<a class="sk-btn sk-btn--sm ml-auto" {href}
							><Icon name="page" class="size-3.5" />Open page<span class="sr-only"> {p.page_number}</span></a
						>
					{/if}
				</figcaption>
			</figure>
		{/each}
	</div>
{/if}
