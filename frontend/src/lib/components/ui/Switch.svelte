<script lang="ts">
	let {
		checked = $bindable(false),
		disabled = false,
		label = ''
	}: { checked?: boolean; disabled?: boolean; label?: string } = $props();
</script>

<button
	type="button"
	role="switch"
	aria-checked={checked}
	aria-label={label}
	{disabled}
	class="relative inline-flex h-6 w-10 shrink-0 items-center rounded-full transition disabled:opacity-40 {checked
		? 'bg-base-900 dark:bg-base-0'
		: 'bg-base-200 dark:bg-base-700'}"
	onclick={() => (checked = !checked)}
>
	<span
		class="inline-block size-5 rounded-full shadow transition-transform {checked
			? 'translate-x-[18px] bg-white dark:bg-base-900'
			: 'translate-x-0.5 bg-white dark:bg-base-300'}"
	></span>
</button>
