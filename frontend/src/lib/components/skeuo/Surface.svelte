<script lang="ts">
	// A physical surface: raised card, inset well, glass bar, brushed-metal plate or textured canvas.
	// <Surface variant="raised" as="section" class="p-4">…</Surface>
	import type { Snippet } from 'svelte';

	let {
		variant = 'raised',
		as = 'div',
		lift = false,
		class: className = '',
		children,
		...rest
	}: {
		variant?: 'raised' | 'inset' | 'glass' | 'card' | 'plate' | 'canvas';
		as?: string;
		/** cards only: rise on hover (disabled under reduced motion) */
		lift?: boolean;
		class?: string;
		children?: Snippet;
		[k: string]: unknown;
	} = $props();
</script>

<svelte:element
	this={as}
	class="sk-{variant} {lift ? 'sk-card--lift' : ''} {className}"
	{...rest}>{@render children?.()}</svelte:element
>
