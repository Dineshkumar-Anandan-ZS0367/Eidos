<script lang="ts">
	// Square file tile (PDF or image) with an optional run / upload ring in the corner.
	import type { RunState } from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';
	import RunRing from '$lib/components/ui/RunRing.svelte';

	let {
		kind = 'pdf',
		state = null,
		pct = 0,
		size = 'size-9'
	}: {
		kind?: 'pdf' | 'image';
		state?: RunState | 'uploading' | 'staged' | 'error' | null;
		pct?: number;
		size?: string;
	} = $props();
</script>

<span
	class="relative flex {size} shrink-0 items-center justify-center rounded-lg text-white {kind === 'image'
		? 'bg-sky-500'
		: 'bg-rose-500'}"
>
	<Icon name={kind === 'image' ? 'image' : 'document'} class="size-[18px]" strokeWidth={1.8} />
	{#if state && state !== 'staged'}
		<span class="absolute -right-1.5 -bottom-1.5 rounded-full bg-base-0 p-px dark:bg-base-800">
			<RunRing {state} {pct} size={16} />
		</span>
	{/if}
</span>
