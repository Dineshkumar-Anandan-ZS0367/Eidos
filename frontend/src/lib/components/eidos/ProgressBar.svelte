<script lang="ts">
	let {
		value = 0,
		tone = 'teal',
		className = 'h-1.5',
		indeterminate = false
	}: {
		value?: number;
		tone?: 'teal' | 'red' | 'amber' | 'blue';
		className?: string;
		indeterminate?: boolean;
	} = $props();

	const TONES = {
		teal: 'bg-teal-500',
		red: 'bg-red-500',
		amber: 'bg-amber-500',
		blue: 'bg-sky-500'
	};
	const pct = $derived(Math.max(0, Math.min(100, (Number(value) || 0) * 100)));
</script>

<div
	class="w-full overflow-hidden rounded-full bg-base-100 dark:bg-base-800 {className}"
	role="progressbar"
	aria-valuemin="0"
	aria-valuemax="100"
	aria-valuenow={Math.round(pct)}
>
	<div
		class="h-full rounded-full transition-[width] duration-500 {TONES[tone]} {indeterminate
			? 'animate-pulse'
			: ''}"
		style="width: {indeterminate && pct === 0 ? 100 : pct}%"
	></div>
</div>
