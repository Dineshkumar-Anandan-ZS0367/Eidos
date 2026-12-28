<script lang="ts">
	import type { Snippet } from 'svelte';
	import Icon, { type IconName } from './Icon.svelte';

	let {
		icon,
		label,
		hint = '',
		danger = false,
		disabled = false,
		href,
		title,
		onclick,
		trailing
	}: {
		icon?: IconName;
		label: string;
		hint?: string;
		danger?: boolean;
		disabled?: boolean;
		href?: string;
		title?: string;
		onclick?: (e: MouseEvent) => void;
		trailing?: Snippet;
	} = $props();

	const cls = $derived(
		`flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition disabled:opacity-40 disabled:cursor-not-allowed ${
			danger
				? 'text-red-600 hover:bg-red-500/10 dark:text-red-400'
				: 'text-base-800 hover:bg-base-100 dark:text-base-100 dark:hover:bg-base-750'
		}`
	);
</script>

{#if href && !disabled}
	<a {href} class={cls} role="menuitem" {title} onclick={(e) => onclick?.(e)}>
		{#if icon}<Icon name={icon} class="size-4 shrink-0 opacity-80" />{/if}
		<span class="min-w-0 flex-1">
			<span class="block truncate">{label}</span>
			{#if hint}<span class="block truncate text-xs text-base-500">{hint}</span>{/if}
		</span>
		{@render trailing?.()}
	</a>
{:else}
	<button class={cls} role="menuitem" {disabled} {title} onclick={(e) => onclick?.(e)}>
		{#if icon}<Icon name={icon} class="size-4 shrink-0 opacity-80" />{/if}
		<span class="min-w-0 flex-1">
			<span class="block truncate">{label}</span>
			{#if hint}<span class="block truncate text-xs text-base-500">{hint}</span>{/if}
		</span>
		{@render trailing?.()}
	</button>
{/if}
