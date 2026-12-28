<script lang="ts">
	// Embossed instrument panel: brushed-metal plate with corner screws, an engraved heading (real <h2>/<h3>),
	// optional status light and a short description. Content sits on the plate.
	import type { Snippet } from 'svelte';
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';

	let {
		title,
		icon,
		description = '',
		level = 2,
		id,
		screws = true,
		class: className = '',
		status,
		children
	}: {
		title: string;
		icon?: IconName;
		description?: string;
		level?: 2 | 3;
		id?: string;
		screws?: boolean;
		class?: string;
		status?: Snippet;
		children: Snippet;
	} = $props();
	const hid = `panel-h-${Math.random().toString(36).slice(2, 7)}`;
</script>

<section {id} class="sk-plate relative rounded-[20px] p-4 sm:p-5 {className}" aria-labelledby={hid}>
	{#if screws}
		<span class="sk-screw absolute top-2.5 left-2.5" aria-hidden="true"></span>
		<span class="sk-screw absolute top-2.5 right-2.5" aria-hidden="true"></span>
		<span class="sk-screw absolute bottom-2.5 left-2.5" aria-hidden="true"></span>
		<span class="sk-screw absolute right-2.5 bottom-2.5" aria-hidden="true"></span>
	{/if}
	<header class="mb-4 flex flex-wrap items-start gap-x-3 gap-y-1 px-2">
		<div class="min-w-0 flex-1">
			<svelte:element
				this={level === 2 ? 'h2' : 'h3'}
				id={hid}
				class="sk-ink flex items-center gap-2 {level === 2 ? 'text-lg' : 'text-[15px]'} font-semibold tracking-tight"
				style="text-shadow: 0 1px 0 var(--sk-highlight)"
			>
				{#if icon}<span class="sk-raised inline-flex size-7 items-center justify-center rounded-lg"
						><Icon name={icon} class="size-4" strokeWidth={2} /></span
					>{/if}
				{title}
			</svelte:element>
			{#if description}<p class="sk-muted mt-1 text-[13px] leading-snug">{description}</p>{/if}
		</div>
		{#if status}<div class="flex items-center gap-2 text-xs">{@render status()}</div>{/if}
	</header>
	{@render children()}
</section>
