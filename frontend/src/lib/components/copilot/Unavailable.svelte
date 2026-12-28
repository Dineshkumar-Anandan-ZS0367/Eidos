<script lang="ts">
	// Friendly empty state when a BOQ Copilot endpoint answers 404/501 (that backend part is not wired yet).
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';

	let {
		title = 'Not available yet',
		message = 'This part of the BOQ Copilot API is not enabled on the server yet. Try again once the backend is deployed.',
		icon = 'info',
		detail = ''
	}: { title?: string; message?: string; icon?: IconName; detail?: string } = $props();
</script>

<div class="flex flex-col items-center gap-2 rounded-3xl border border-dashed border-base-300 px-6 py-12 text-center dark:border-base-700">
	<Icon name={icon} class="size-7 text-base-300 dark:text-base-600" />
	<div class="text-[15px] font-medium">{title}</div>
	<div class="max-w-md text-sm text-base-500">{message}</div>
	{#if detail}<div class="text-xs text-base-400">{detail}</div>{/if}
</div>
