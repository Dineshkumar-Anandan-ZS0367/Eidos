<script lang="ts">
	// Cross-model confirmation result: Supported / Partly supported / Unsupported; click shows the notes.
	import type { Verification } from '$lib/api';
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';

	let { v }: { v: Verification } = $props();
	let open = $state(false);

	const INFO: Record<string, { label: string; icon: IconName; cls: string }> = {
		supported: {
			label: 'Supported',
			icon: 'check-circle',
			cls: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
		},
		partial: {
			label: 'Partly supported',
			icon: 'alert',
			cls: 'bg-amber-500/10 text-amber-700 dark:text-amber-300'
		},
		unsupported: {
			label: 'Unsupported',
			icon: 'x-circle',
			cls: 'bg-red-500/10 text-red-700 dark:text-red-300'
		},
		skipped: {
			label: 'Not verified',
			icon: 'info',
			cls: 'bg-base-100 text-base-600 dark:bg-base-800 dark:text-base-300'
		}
	};
	const info = $derived(INFO[v.verdict] ?? INFO.skipped);
</script>

<span class="relative inline-flex">
	<button
		class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium transition hover:brightness-95 {info.cls}"
		title={`Checked by a second model${v.model ? ` (${v.model})` : ''}`}
		onclick={() => (open = !open)}
		aria-expanded={open}
	>
		<Icon name={info.icon} class="size-3.5" />
		{info.label}
	</button>
	{#if open}
		<div
			class="pop-in absolute bottom-full left-0 z-30 mb-1.5 w-80 rounded-2xl border border-base-200 bg-base-0 p-3 text-xs shadow-lg dark:border-base-750 dark:bg-base-800"
		>
			<div class="mb-1 font-medium">Cross-model confirmation{v.model ? ` · ${v.model}` : ''}</div>
			<div class="whitespace-pre-wrap text-base-600 dark:text-base-300">
				{v.notes || 'No notes.'}
			</div>
		</div>
	{/if}
</span>
