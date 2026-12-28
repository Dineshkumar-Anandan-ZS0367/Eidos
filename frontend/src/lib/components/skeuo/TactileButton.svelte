<script lang="ts">
	// Raised button that physically depresses on press (spring, inner shadow). Icon-only buttons need `label`
	// (aria-label + tooltip). variant: default | primary (cool) | warm | ghost. Renders <a> when href is set.
	import type { Snippet } from 'svelte';
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';

	let {
		variant = 'default',
		size = 'md',
		round = false,
		icon,
		label,
		href,
		type = 'button',
		disabled = false,
		pressed,
		class: className = '',
		onclick,
		children,
		...rest
	}: {
		variant?: 'default' | 'primary' | 'warm' | 'ghost';
		size?: 'sm' | 'md';
		round?: boolean;
		icon?: IconName;
		/** accessible name (required when there is no visible text) */
		label?: string;
		href?: string;
		type?: 'button' | 'submit';
		disabled?: boolean;
		/** toggle buttons: aria-pressed */
		pressed?: boolean;
		class?: string;
		onclick?: (e: MouseEvent) => void;
		children?: Snippet;
		[k: string]: unknown;
	} = $props();

	const cls = $derived(
		[
			'sk-btn',
			variant !== 'default' ? `sk-btn--${variant}` : '',
			size === 'sm' ? 'sk-btn--sm' : '',
			round ? 'sk-btn--round' : '',
			className
		]
			.filter(Boolean)
			.join(' ')
	);
	const iconSize = $derived(size === 'sm' ? 'size-4' : 'size-[18px]');
</script>

{#if href && !disabled}
	<a {href} class={cls} aria-label={label} title={label} {...rest}>
		{#if icon}<Icon name={icon} class={iconSize} strokeWidth={2} />{/if}
		{@render children?.()}
	</a>
{:else}
	<button
		{type}
		class={cls}
		{disabled}
		aria-label={label}
		title={label}
		aria-pressed={pressed}
		{onclick}
		{...rest}
	>
		{#if icon}<Icon name={icon} class={iconSize} strokeWidth={2} />{/if}
		{@render children?.()}
	</button>
{/if}
