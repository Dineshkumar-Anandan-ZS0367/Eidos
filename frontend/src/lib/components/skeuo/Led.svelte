<script lang="ts">
	// Indicator light + text label (the label carries the meaning; the light only reinforces it).
	let {
		status = 'off',
		label,
		pulse = false,
		class: className = ''
	}: {
		status?: 'ok' | 'warn' | 'bad' | 'info' | 'warm' | 'off';
		label?: string;
		pulse?: boolean;
		class?: string;
	} = $props();
</script>

<span class="inline-flex items-center gap-1.5 {className}">
	<span class="sk-led sk-led--{status} {pulse ? 'sk-led--pulse' : ''}" aria-hidden="true"></span>
	{#if label}<span>{label}</span>{/if}
</span>
