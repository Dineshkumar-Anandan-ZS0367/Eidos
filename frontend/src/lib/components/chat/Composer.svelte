<script lang="ts">
	// Message box (ChatGPT style): attachment chips on top, an auto-growing textarea, the "+" menu (upload files,
	// add from library), an optional scope chip, and Send / Stop. Enter sends, Shift+Enter adds a newline,
	// pasted files are attached.
	import { tick } from 'svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Menu from '$lib/components/ui/Menu.svelte';
	import MenuItem from '$lib/components/ui/MenuItem.svelte';
	import AttachmentChip from './AttachmentChip.svelte';
	import { acceptList, filterFiles } from './files';
	import type { ComposerItem } from './types';

	let {
		streaming = false,
		disabled = false,
		placeholder = 'Ask anything about your documents',
		autofocus = false,
		items = [],
		scopeLabel = null,
		allowFilesOnly = false,
		spreadsheets = false,
		onSend,
		onStop,
		onFiles,
		onRemoveItem,
		onLibrary,
		onClearScope
	}: {
		streaming?: boolean;
		disabled?: boolean;
		placeholder?: string;
		autofocus?: boolean;
		items?: ComposerItem[];
		scopeLabel?: string | null;
		/** Send is enabled with files and no text (new chat: upload and open it). */
		allowFilesOnly?: boolean;
		/** Also accept .xlsx / .xlsm (linked to processed BOQ Copilot workbooks, never processed as documents). */
		spreadsheets?: boolean;
		onSend: (text: string) => void;
		onStop?: () => void;
		onFiles?: (files: File[]) => void;
		onRemoveItem?: (item: ComposerItem) => void;
		onLibrary?: () => void;
		onClearScope?: () => void;
	} = $props();

	let text = $state('');
	let ta = $state<HTMLTextAreaElement>();
	let fileInput = $state<HTMLInputElement>();
	let plusOpen = $state(false);

	const canSend = $derived(
		!disabled && !streaming && (!!text.trim() || (allowFilesOnly && items.length > 0))
	);

	const resize = () => {
		if (!ta) return;
		ta.style.height = 'auto';
		ta.style.height = `${Math.min(ta.scrollHeight, 260)}px`;
	};

	const send = async () => {
		if (!canSend) return;
		onSend(text.trim());
		text = '';
		await tick();
		resize();
	};

	export const focus = () => ta?.focus();

	$effect(() => {
		if (autofocus) ta?.focus();
	});

	const addFiles = (list: FileList | File[] | null | undefined) => {
		const ok = filterFiles(list, spreadsheets);
		if (ok.length) onFiles?.(ok);
	};
</script>

<div class="sk-composer">
	{#if items.length}
		<div class="flex flex-wrap gap-2 px-3 pt-3">
			{#each items as it (it.key)}
				<AttachmentChip
					item={it}
					onRemove={onRemoveItem ? () => onRemoveItem?.(it) : undefined}
					disabled={streaming}
				/>
			{/each}
		</div>
	{/if}

	<div class="px-4 pt-3">
		<textarea
			bind:this={ta}
			bind:value={text}
			rows="1"
			class="block max-h-[260px] min-h-6 w-full resize-none bg-transparent text-[15px] leading-6 outline-none"
			{placeholder}
			aria-label="Message"
			oninput={resize}
			onkeydown={(e) => {
				if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
					e.preventDefault();
					send();
				}
			}}
			onpaste={(e) => {
				const files = e.clipboardData?.files;
				if (onFiles && files && files.length) {
					e.preventDefault();
					addFiles(files);
				}
			}}
		></textarea>
	</div>

	<div class="flex items-center gap-1.5 px-2.5 pt-1.5 pb-2.5">
		{#if onFiles || onLibrary}
			<Menu bind:open={plusOpen} align="start" width="w-64">
				{#snippet trigger(toggle, open)}
					<button
						class="sk-btn sk-btn--round"
						title="Add files and more"
						aria-label="Add files and more"
						aria-expanded={open}
						aria-haspopup="menu"
						aria-pressed={open}
						{disabled}
						onclick={toggle}><Icon name="plus" class="size-5" strokeWidth={2} /></button
					>
				{/snippet}
				{#snippet children(close)}
					{#if onFiles}
						<MenuItem
							icon="paperclip"
							label="Upload files"
							hint="PDFs and images, several at once"
							onclick={() => {
								close();
								fileInput?.click();
							}}
						/>
					{/if}
					{#if onLibrary}
						<MenuItem
							icon="library"
							label="Add from library"
							hint="Attach a document already processed"
							onclick={() => {
								close();
								onLibrary?.();
							}}
						/>
					{/if}
				{/snippet}
			</Menu>
			<input
				bind:this={fileInput}
				type="file"
				multiple
				accept={acceptList(spreadsheets).join(',')}
				class="hidden"
				onchange={(e) => {
					addFiles((e.currentTarget as HTMLInputElement).files);
					(e.currentTarget as HTMLInputElement).value = '';
				}}
			/>
		{/if}

		{#if scopeLabel}
			<span
				class="sk-badge sk-badge--cool max-w-[16rem] py-0.5 pr-0.5 pl-2 text-xs"
				title="Answers come only from this document"
			>
				<Icon name="document" class="size-3.5 shrink-0" />
				<span class="truncate">{scopeLabel}</span>
				{#if onClearScope}
					<button
						class="sk-focusable inline-flex size-7 items-center justify-center rounded-full hover:bg-[var(--sk-cool-soft)] pointer-coarse:size-11"
						aria-label="Search all documents"
						title="Search all documents"
						onclick={onClearScope}><Icon name="x" class="size-3.5" strokeWidth={2.4} /></button
					>
				{/if}
			</span>
		{/if}

		<div class="ml-auto">
			{#if streaming}
				<button
					class="sk-btn sk-btn--warm sk-btn--round"
					title="Stop (Esc)"
					aria-label="Stop the answer"
					onclick={() => onStop?.()}
					><span class="size-3 rounded-[3px] bg-current"></span></button
				>
			{:else}
				<button
					class="sk-btn sk-btn--primary sk-btn--round"
					title="Send (Enter)"
					aria-label="Send"
					disabled={!canSend}
					onclick={send}><Icon name="send" class="size-[18px]" strokeWidth={2.4} /></button
				>
			{/if}
		</div>
	</div>
</div>
