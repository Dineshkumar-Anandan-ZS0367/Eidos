<script lang="ts">
	// Circular state ring for a run or an upload: queued (dashed, turning), running/uploading (arc = %),
	// paused (amber), done (green check), failed (red), killed (grey).
	import type { RunState } from '$lib/api';

	let {
		state,
		pct = 0,
		size = 18
	}: {
		state: RunState | 'uploading' | 'staged' | 'error' | null | undefined;
		pct?: number;
		size?: number;
	} = $props();

	const r = 8;
	const c = 2 * Math.PI * r;
	const p = $derived(Math.max(0, Math.min(100, Number(pct) || 0)));
	const tone = $derived(
		state === 'completed'
			? 'text-emerald-500'
			: state === 'failed' || state === 'error'
				? 'text-red-500'
				: state === 'paused' || state === 'pausing'
					? 'text-amber-500'
					: state === 'killed' || state === 'killing'
						? 'text-base-400'
						: state === 'uploading'
							? 'text-base-600 dark:text-base-300'
							: 'text-sky-500'
	);
	const arc = $derived(
		state === 'completed' || state === 'failed' || state === 'error' || state === 'killed'
			? 100
			: state === 'queued' || state === 'staged' || !state
				? 0
				: Math.max(p, 4)
	);
</script>

<svg
	width={size}
	height={size}
	viewBox="0 0 20 20"
	class="shrink-0 {tone}"
	role="img"
	aria-label={state ? `${state}${p ? ` ${Math.round(p)}%` : ''}` : 'file'}
>
	<circle cx="10" cy="10" {r} fill="none" stroke="currentColor" stroke-opacity="0.18" stroke-width="2.2" />
	{#if state === 'queued' || state === 'killing' || state === 'pausing'}
		<circle
			cx="10"
			cy="10"
			{r}
			fill="none"
			stroke="currentColor"
			stroke-width="2.2"
			stroke-dasharray="3 3.3"
			class="origin-center animate-spin [animation-duration:3s]"
		/>
	{:else if arc > 0}
		<circle
			cx="10"
			cy="10"
			{r}
			fill="none"
			stroke="currentColor"
			stroke-width="2.2"
			stroke-linecap="round"
			stroke-dasharray={c}
			stroke-dashoffset={c * (1 - arc / 100)}
			transform="rotate(-90 10 10)"
			style="transition: stroke-dashoffset 600ms ease"
		/>
	{/if}
	{#if state === 'completed'}
		<path d="M6.5 10.2l2.4 2.4 4.6-4.8" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
	{:else if state === 'failed' || state === 'error'}
		<path d="M7.5 7.5l5 5M12.5 7.5l-5 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
	{:else if state === 'paused'}
		<path d="M8.3 7v6M11.7 7v6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
	{:else if state === 'killed'}
		<rect x="7.3" y="7.3" width="5.4" height="5.4" rx="1" fill="currentColor" />
	{/if}
</svg>
