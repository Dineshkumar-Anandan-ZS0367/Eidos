<script lang="ts">
	// Centred dialog. <Modal bind:show title>…{#snippet footer()}…{/snippet}</Modal>
	import type { Snippet } from 'svelte';
	import Icon from './Icon.svelte';

	let {
		show = $bindable(false),
		title = '',
		size = 'max-w-lg',
		top = false,
		children,
		footer,
		onClose
	}: {
		show?: boolean;
		title?: string;
		size?: string;
		/** Sit near the top (search dialogs) instead of the centre. */
		top?: boolean;
		children: Snippet;
		footer?: Snippet;
		onClose?: () => void;
	} = $props();

	const close = () => {
		show = false;
		onClose?.();
	};
</script>

<svelte:window
	onkeydown={(e) => {
		if (show && e.key === 'Escape') {
			e.stopPropagation();
			close();
		}
	}}
/>

{#if show}
	<div
		class="fixed inset-0 z-[100] flex justify-center bg-black/40 p-4 backdrop-blur-[1px] dark:bg-black/60 {top
			? 'items-start pt-[12vh]'
			: 'items-center'}"
		role="presentation"
		onpointerdown={(e) => e.target === e.currentTarget && close()}
	>
		<div
			class="pop-in flex max-h-[85dvh] w-full {size} flex-col overflow-hidden rounded-3xl bg-base-0 shadow-2xl dark:bg-base-850"
			role="dialog"
			aria-modal="true"
			aria-label={title}
		>
			{#if title}
				<div class="flex items-center gap-2 px-5 pt-4 pb-2">
					<div class="min-w-0 flex-1 truncate text-base font-semibold">{title}</div>
					<button
						class="rounded-full p-1.5 text-base-500 transition hover:bg-base-100 dark:hover:bg-base-750"
						aria-label="Close"
						onclick={close}><Icon name="x" /></button
					>
				</div>
			{/if}
			<div class="min-h-0 flex-1 overflow-y-auto {title ? 'px-5 pb-4' : ''}">
				{@render children()}
			</div>
			{#if footer}
				<div class="flex justify-end gap-2 border-t border-base-100 px-5 py-3 dark:border-base-750">
					{@render footer()}
				</div>
			{/if}
		</div>
	</div>
{/if}
