<script lang="ts">
	// Compact "Spec check" card of one workbook row (from the viewer's spec_rows): status pill, finding, the checks
	// that passed, notes and a link to the specification page. Colours and labels come from the payload.
	import type { SpecRowOverlay } from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';
	import { cssColor, humanize } from './viewerUtil';

	let {
		spec,
		pageHref = null,
		onShowAll = null
	}: {
		spec: SpecRowOverlay;
		/** Page viewer link of the matched spec row's page (null when unknown). */
		pageHref?: string | null;
		/** Open the Spec check tab. */
		onShowAll?: (() => void) | null;
	} = $props();

	const color = $derived(cssColor(spec.color));
</script>

<section class="rounded-2xl border border-base-200 p-3 dark:border-base-750" aria-labelledby="spec-row-{spec.row}">
	<div class="flex items-center gap-2">
		<h3 id="spec-row-{spec.row}" class="text-xs font-medium tracking-wide text-base-500 uppercase">Spec check · row {spec.row}</h3>
		<span
			class="ml-auto inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium"
			style={color ? `border-color:${color};color:${color}` : undefined}
		>
			<span class="size-2 rounded-full {color ? '' : 'bg-current'}" style={color ? `background:${color}` : undefined} aria-hidden="true"></span>{spec.label || humanize(spec.status)}
		</span>
	</div>
	{#if spec.finding}
		<p class="mt-2 text-sm leading-snug break-words">{spec.finding}</p>
	{/if}
	{#if spec.checks_passed.length}
		<div class="mt-2 flex flex-wrap items-center gap-1 text-xs">
			<span class="text-base-500">Passed:</span>
			{#each spec.checks_passed as c (c)}
				<span class="inline-flex items-center gap-0.5 rounded-full bg-emerald-500/10 px-1.5 py-px text-emerald-700 dark:text-emerald-300"><Icon name="check" class="size-3" />{humanize(c)}</span>
			{/each}
		</div>
	{/if}
	{#if spec.notes.length}
		<ul class="mt-2 space-y-0.5 text-xs text-base-600 dark:text-base-300">
			{#each spec.notes as n, i (i)}<li class="flex gap-1.5"><Icon name="info" class="mt-px size-3.5 shrink-0 text-base-400" />{n}</li>{/each}
		</ul>
	{/if}
	{#if spec.spec_page || onShowAll}
		<div class="mt-2 flex flex-wrap items-center gap-3 text-xs">
			{#if spec.spec_page && pageHref}
				<a class="inline-flex items-center gap-1 underline-offset-2 hover:underline" href={pageHref} target="_blank" rel="noopener" title="Open the specification page in the page viewer">
					<Icon name="external" class="size-3" />Spec page {spec.spec_page}
				</a>
			{:else if spec.spec_page}
				<span class="text-base-500">Spec page {spec.spec_page}</span>
			{/if}
			{#if onShowAll}
				<button class="inline-flex items-center gap-1 underline-offset-2 hover:underline" onclick={onShowAll}>All findings<Icon name="arrow-right" class="size-3" /></button>
			{/if}
		</div>
	{/if}
</section>
