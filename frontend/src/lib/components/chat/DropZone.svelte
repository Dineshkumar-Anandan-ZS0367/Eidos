<script lang="ts">
	// Drag files anywhere over the wrapped area: an overlay invites the drop, accepted files go to onFiles.
	import type { Snippet } from 'svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import { filterFiles } from './files';

	let {
		onFiles,
		disabled = false,
		label = 'Add files to the chat',
		hint = 'PDFs and images (PNG, JPG, TIFF)',
		spreadsheets = false,
		class: className = '',
		children
	}: {
		onFiles: (files: File[]) => void;
		disabled?: boolean;
		label?: string;
		hint?: string;
		/** Also accept .xlsx / .xlsm (chat: linked to processed BOQ Copilot workbooks). */
		spreadsheets?: boolean;
		class?: string;
		children: Snippet;
	} = $props();

	let depth = $state(0);
	const hasFiles = (e: DragEvent) => !!e.dataTransfer && [...e.dataTransfer.types].includes('Files');
</script>

<div
	class="relative {className}"
	role="region"
	aria-label="Drop files here"
	ondragenter={(e) => {
		if (disabled || !hasFiles(e)) return;
		e.preventDefault();
		depth += 1;
	}}
	ondragover={(e) => {
		if (disabled || !hasFiles(e)) return;
		e.preventDefault();
		if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
	}}
	ondragleave={(e) => {
		if (disabled || !hasFiles(e)) return;
		depth = Math.max(0, depth - 1);
	}}
	ondrop={(e) => {
		if (disabled || !hasFiles(e)) return;
		e.preventDefault();
		depth = 0;
		const ok = filterFiles(e.dataTransfer?.files, spreadsheets);
		if (ok.length) onFiles(ok);
	}}
>
	{@render children()}
	{#if depth > 0}
		<div
			class="pointer-events-none absolute inset-0 z-40 flex items-center justify-center bg-base-0/85 backdrop-blur-sm dark:bg-base-900/85"
		>
			<div class="fade-in flex flex-col items-center gap-3 text-center">
				<div class="flex -space-x-3">
					<span class="flex size-12 -rotate-12 items-center justify-center rounded-xl bg-rose-500 text-white shadow-lg"
						><Icon name="document" class="size-6" /></span
					>
					<span class="z-10 flex size-12 items-center justify-center rounded-xl bg-sky-500 text-white shadow-lg"
						><Icon name="image" class="size-6" /></span
					>
					<span class="flex size-12 rotate-12 items-center justify-center rounded-xl bg-emerald-500 text-white shadow-lg"
						><Icon name="layers" class="size-6" /></span
					>
				</div>
				<div class="text-lg font-semibold">{label}</div>
				<div class="text-sm text-base-500">{hint}</div>
			</div>
		</div>
	{/if}
</div>
