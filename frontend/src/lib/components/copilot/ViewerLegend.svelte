<script lang="ts">
	// Legend of the workbook viewer, entirely from the viewer config: status styles, fill-method markers, the
	// edited mark and the needs-recheck style for dependents; plus the spec check row markers when the sheet has any
	// (labels and colours from the spec check payload). colorBy "answer": the spec answer statuses (copilot_status)
	// with the sheet's by_spec_status counts instead of the review statuses.
	import type { ViewerConfig } from '$lib/api';
	import { configCss, cssColor, fillMethodMarker, humanize, type GridColorBy, type SpecLegendItem } from './viewerUtil';
	import { specStatusStyles } from './answerTrace';

	let {
		config,
		counts = null,
		spec = null,
		colorBy = 'status',
		answerCounts = null
	}: {
		config: ViewerConfig;
		counts?: Record<string, number> | null;
		spec?: SpecLegendItem[] | null;
		colorBy?: GridColorBy;
		answerCounts?: Record<string, number> | null;
	} = $props();

	const statuses = $derived(colorBy === 'answer' ? Object.entries(specStatusStyles(config)) : Object.entries(config.status_styles));
	const shownCounts = $derived(colorBy === 'answer' ? answerCounts : counts);
	const methods = $derived(Object.entries(config.fill_methods));
	const dep = $derived(config.dependent_style);
	const depBorder = $derived(cssColor(dep?.border) ?? cssColor(dep?.fg));
</script>

<div class="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-base-600 dark:text-base-300" role="group" aria-label="Legend">
	{#if statuses.length}
		<ul class="flex flex-wrap items-center gap-x-3 gap-y-1" aria-label={colorBy === 'answer' ? 'Answer status colours' : 'Status colours'}>
			{#each statuses as [k, s] (k)}
				<li class="inline-flex items-center gap-1.5">
					<span class="inline-block h-3.5 w-5 rounded-[3px]" style={configCss(s, 'swatch')} aria-hidden="true"></span>
					{s.label || humanize(k)}
					{#if shownCounts && shownCounts[k]}<span class="text-base-400 tabular-nums">{shownCounts[k]}</span>{/if}
				</li>
			{/each}
		</ul>
	{/if}
	{#if methods.length}
		<ul class="flex flex-wrap items-center gap-x-3 gap-y-1 border-base-200 sm:border-l sm:pl-4 dark:border-base-750" aria-label="Fill methods">
			{#each methods as [k, m] (k)}
				<li class="inline-flex items-center gap-1" title={m.description ?? ''}>
					<span class="inline-flex size-3.5 items-center justify-center rounded-[3px] border border-base-300 text-[8px] font-semibold dark:border-base-700" aria-hidden="true">{fillMethodMarker(config, k)}</span>
					{m.label || humanize(k)}
				</li>
			{/each}
		</ul>
	{/if}
	{#if spec?.length}
		<ul class="flex flex-wrap items-center gap-x-3 gap-y-1 border-base-200 sm:border-l sm:pl-4 dark:border-base-750" aria-label="Spec check (row markers)">
			<li class="text-base-500">Spec check:</li>
			{#each spec as x (x.status)}
				{@const c = cssColor(x.color)}
				<li class="inline-flex items-center gap-1.5">
					<span class="inline-block h-3.5 w-[5px] rounded-[2px] {c ? '' : 'bg-current'}" style={c ? `background:${c}` : undefined} aria-hidden="true"></span>
					{x.label || humanize(x.status)}
					{#if x.count}<span class="text-base-400 tabular-nums">{x.count}</span>{/if}
				</li>
			{/each}
		</ul>
	{/if}
	<ul class="flex flex-wrap items-center gap-x-3 gap-y-1 border-base-200 sm:border-l sm:pl-4 dark:border-base-750" aria-label="Marks">
		<li class="inline-flex items-center gap-1.5">
			<span class="relative inline-block h-3.5 w-5 rounded-[3px] border border-base-300 dark:border-base-700" aria-hidden="true">
				<span class="absolute top-0 right-0 size-0 border-t-[6px] border-l-[6px] border-t-current border-l-transparent"></span>
			</span>Edited by reviewer
		</li>
		<li class="inline-flex items-center gap-1.5">
			<span
				class="inline-flex h-3.5 w-5 items-center justify-end rounded-[3px] pr-px text-[9px] leading-none font-bold"
				style="{dep?.bg ? `background:${cssColor(dep.bg)};` : ''}{dep?.fg ? `color:${cssColor(dep.fg)};` : ''}{depBorder ? `outline:1.5px dashed ${depBorder};outline-offset:-1.5px` : ''}"
				aria-hidden="true">↻</span
			>{dep?.label || 'Needs recheck (an input changed)'}
		</li>
	</ul>
</div>
