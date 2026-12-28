<script lang="ts">
	// Modal confirmation: <ConfirmDialog bind:show title message confirmLabel onConfirm />
	import { tick } from 'svelte';

	let {
		show = $bindable(false),
		title = 'Are you sure?',
		message = '',
		confirmLabel = 'Confirm',
		cancelLabel = 'Cancel',
		danger = true,
		onConfirm
	}: {
		show?: boolean;
		title?: string;
		message?: string;
		confirmLabel?: string;
		cancelLabel?: string;
		danger?: boolean;
		onConfirm: () => void | Promise<void>;
	} = $props();

	let confirmBtn = $state<HTMLButtonElement>();

	$effect(() => {
		if (show) tick().then(() => confirmBtn?.focus());
	});

	const confirm = async () => {
		show = false;
		await onConfirm();
	};
</script>

<svelte:window onkeydown={(e) => show && e.key === 'Escape' && (show = false)} />

{#if show}
	<div
		class="fixed inset-0 z-[100] flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
		role="presentation"
		onclick={(e) => e.target === e.currentTarget && (show = false)}
	>
		<div
			class="w-full max-w-md rounded-3xl bg-base-0 p-5 shadow-2xl dark:bg-base-900"
			role="alertdialog"
			aria-modal="true"
			aria-label={title}
		>
			<div class="text-base font-medium">{title}</div>
			{#if message}<div class="mt-2 text-sm text-base-600 dark:text-base-400">{message}</div>{/if}
			<div class="mt-5 flex justify-end gap-2">
				<button
					class="rounded-xl border border-base-200 px-3.5 py-1.5 text-sm transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					onclick={() => (show = false)}>{cancelLabel}</button
				>
				<button
					bind:this={confirmBtn}
					class="rounded-xl px-3.5 py-1.5 text-sm text-white transition {danger
						? 'bg-red-600 hover:bg-red-700'
						: 'bg-base-900 hover:bg-base-800 dark:bg-base-100 dark:text-base-900'}"
					onclick={confirm}>{confirmLabel}</button
				>
			</div>
		</div>
	</div>
{/if}
