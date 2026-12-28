<script lang="ts">
	// Top bar of a screen (translucent glass, skeuo): the "open sidebar" button when the sidebar is hidden, a title
	// area and actions (they wrap below the title on narrow screens).
	import type { Snippet } from 'svelte';
	import SidebarToggle from './SidebarToggle.svelte';

	let {
		title = '',
		children,
		actions,
		border = false
	}: { title?: string; children?: Snippet; actions?: Snippet; border?: boolean } = $props();
</script>

<header class="sk-glass relative z-20 flex min-h-14 shrink-0 flex-wrap items-center gap-2 px-3 py-1.5" class:border-b={border}>
	<SidebarToggle />
	<div class="flex min-w-0 flex-1 items-center gap-2">
		{#if children}
			{@render children()}
		{:else if title}
			<div class="truncate px-1 text-[15px] font-medium">{title}</div>
		{/if}
	</div>
	{#if actions}<div class="flex shrink-0 flex-wrap items-center justify-end gap-1.5">{@render actions()}</div>{/if}
</header>
