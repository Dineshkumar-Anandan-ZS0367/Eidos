<script lang="ts">
	import { TONE_CLASS, type Tone } from './util';

	let {
		label,
		tone = 'gray',
		pulse = false
	}: { label: string; tone?: Tone; pulse?: boolean } = $props();
</script>

<span
	class="inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium {TONE_CLASS[
		tone
	]}"
>
	{#if pulse}
		<span class="relative flex size-1.5">
			<span
				class="absolute inline-flex h-full w-full animate-ping rounded-full bg-current opacity-60"
			></span>
			<span class="relative inline-flex size-1.5 rounded-full bg-current"></span>
		</span>
	{/if}
	{label}
</span>
