<script lang="ts">
	import { i18n } from '$lib/i18n';
	// "Process ▾" menu: Full / TOC only / Retry.
		import type { ProcessPreset } from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';


	let {
		disabled = false,
		label = 'Process',
		onPick
	}: { disabled?: boolean; label?: string; onPick: (preset: ProcessPreset) => void } = $props();

	let open = $state(false);
	let box = $state<HTMLDivElement>();

	const items: { preset: ProcessPreset; label: string; hint: string }[] = [
		{ preset: 'full', label: 'Full', hint: 'All processing steps' },
		{ preset: 'toc', label: 'TOC only', hint: 'Pages and table of contents' },
		{ preset: 'extract', label: 'Extraction only', hint: 'The steps after the table of contents' },
		{ preset: 'retry', label: 'Retry', hint: 'All steps again, redoing finished pages' }
	];
</script>

<svelte:window
	onclick={(e) => {
		if (open && box && !box.contains(e.target as Node)) open = false;
	}}
/>

<div class="relative" bind:this={box}>
	<button
		class="flex items-center gap-0.5 rounded-lg border border-base-200 px-2 py-1 text-xs transition hover:bg-base-50 disabled:opacity-40 dark:border-base-700 dark:hover:bg-base-850"
		{disabled}
		onclick={() => (open = !open)}
		aria-haspopup="menu"
		aria-expanded={open}
	>
		{$i18n.t(label)}
		<Icon name="chevron-down" class="size-3" />
	</button>
	{#if open}
		<div
			class="absolute right-0 top-full z-30 mt-1 w-56 rounded-xl border border-base-100 bg-base-0 p-1 shadow-lg dark:border-base-800 dark:bg-base-900"
			role="menu"
		>
			{#each items as it (it.preset)}
				<button
					class="flex w-full flex-col items-start rounded-lg px-2.5 py-1.5 text-left hover:bg-base-50 dark:hover:bg-base-850"
					role="menuitem"
					onclick={() => {
						open = false;
						onPick(it.preset);
					}}
				>
					<span class="text-sm">{$i18n.t(it.label)}</span>
					<span class="text-xs text-base-500">{$i18n.t(it.hint)}</span>
				</button>
			{/each}
		</div>
	{/if}
</div>
