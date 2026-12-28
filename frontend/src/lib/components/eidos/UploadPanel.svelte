<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Upload: drag-and-drop or pick PDFs / images, options, and a progress bar (XHR upload progress).
	import { onDestroy, onMount } from 'svelte';
	import { toast } from '$lib/stores/toast';
	import {
		DEFAULT_ACCEPT,
		uploadDocuments,
		type ProcessChoice,
		type UploadResult
	} from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';
	import ProgressBar from './ProgressBar.svelte';
	import { formatBytes } from './util';


	let {
		accept = DEFAULT_ACCEPT,
		maxMb = null,
		initialFiles = [],
		onUploaded
	}: {
		accept?: string[];
		maxMb?: number | null;
		/** Files dropped elsewhere (the Library page) before the panel opened. */
		initialFiles?: File[];
		onUploaded: (res: UploadResult) => void;
	} = $props();

	const IMAGE_EXT = ['.png', '.jpg', '.jpeg', '.tif', '.tiff'];
	const ext = (name: string) => {
		const i = name.lastIndexOf('.');
		return i >= 0 ? name.slice(i).toLowerCase() : '';
	};

	let files = $state<File[]>([]);
	let combine = $state(false);
	let title = $state('');
	let preset = $state<ProcessChoice>('full');
	let pageOffset = $state(0);
	let dragOver = $state(false);
	let uploading = $state(false);
	let progress = $state(0);
	let abort: (() => void) | null = null;
	let input = $state<HTMLInputElement>();

	const images = $derived(files.filter((f) => IMAGE_EXT.includes(ext(f.name))));
	const canCombine = $derived(images.length >= 2);
	const totalBytes = $derived(files.reduce((s, f) => s + f.size, 0));
	const nDocs = $derived(combine && canCombine ? files.length - images.length + 1 : files.length);

	const addFiles = (list: FileList | File[] | null | undefined) => {
		if (!list) return;
		const rejected: string[] = [];
		const tooBig: string[] = [];
		const next = [...files];
		for (const f of Array.from(list)) {
			if (!accept.includes(ext(f.name))) {
				rejected.push(f.name);
				continue;
			}
			if (maxMb && f.size > maxMb * 1024 * 1024) {
				tooBig.push(f.name);
				continue;
			}
			if (!next.some((x) => x.name === f.name && x.size === f.size)) next.push(f);
		}
		files = next;
		if (rejected.length)
			toast.error(
				$i18n.t('Not supported: {{names}}. Use {{types}}.', {
					names: rejected.join(', '),
					types: accept.join(' ')
				})
			);
		if (tooBig.length)
			toast.error(
				$i18n.t('Larger than {{mb}} MB: {{names}}', { mb: maxMb, names: tooBig.join(', ') })
			);
	};

	const removeFile = (i: number) => {
		files = files.filter((_, j) => j !== i);
	};

	const upload = async () => {
		if (!files.length || uploading) return;
		uploading = true;
		progress = 0;
		const job = uploadDocuments(
			files,
			{
				combine_images: combine && canCombine,
				title: nDocs === 1 ? title : undefined,
				process: preset,
				page_offset: Number(pageOffset) || 0
			},
			(f) => (progress = f)
		);
		abort = job.abort;
		try {
			const res = await job.promise;
			const docs = res?.documents ?? [];
			const dups = docs.filter((d) => d.duplicate);
			const fresh = docs.length - dups.length;
			if (fresh)
				toast.success(
					$i18n.t('{{n}} document(s) added', { n: fresh }) +
						(res?.jobs?.length ? ` · ${$i18n.t('processing started')}` : '')
				);
			if (dups.length)
				toast.info(
					$i18n.t('Already in the library: {{names}}', {
						names: dups.map((d) => d.filename).join(', ')
					})
				);
			files = [];
			title = '';
			combine = false;
			onUploaded(res);
		} catch (e) {
			toast.error(`${$i18n.t('Upload failed')}: ${(e as Error).message}`);
		} finally {
			uploading = false;
			abort = null;
		}
	};

	onDestroy(() => abort?.());
	onMount(() => {
		if (initialFiles.length) addFiles(initialFiles);
	});
</script>

<div class="rounded-2xl border border-base-100 p-3 dark:border-base-800">
	<div
		class="flex cursor-pointer flex-col items-center justify-center gap-1.5 rounded-xl border-2 border-dashed px-4 py-6 text-center transition {dragOver
			? 'border-teal-500 bg-teal-500/5'
			: 'border-base-200 hover:border-base-300 dark:border-base-700 dark:hover:border-base-600'}"
		role="button"
		tabindex="0"
		aria-label={$i18n.t('Add files')}
		onclick={() => input?.click()}
		onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && input?.click()}
		ondragenter={(e) => {
			e.preventDefault();
			dragOver = true;
		}}
		ondragover={(e) => {
			e.preventDefault();
			dragOver = true;
		}}
		ondragleave={() => (dragOver = false)}
		ondrop={(e) => {
			e.preventDefault();
			dragOver = false;
			addFiles(e.dataTransfer?.files);
		}}
	>
		<Icon name="upload" class="size-6 text-base-400" />
		<div class="text-sm">
			{$i18n.t('Drop PDFs or drawing images here, or click to choose')}
		</div>
		<div class="text-xs text-base-500">
			{accept.join(' ')}{maxMb ? ` · ${$i18n.t('up to {{mb}} MB each', { mb: maxMb })}` : ''}
		</div>
		<input
			bind:this={input}
			type="file"
			multiple
			accept={accept.join(',')}
			class="hidden"
			onchange={(e) => {
				addFiles((e.currentTarget as HTMLInputElement).files);
				(e.currentTarget as HTMLInputElement).value = '';
			}}
		/>
	</div>

	{#if files.length}
		<div class="mt-2.5 flex flex-wrap gap-1.5">
			{#each files as f, i (`${f.name}|${f.size}`)}
				<span
					class="inline-flex max-w-full items-center gap-1.5 rounded-full bg-base-100 py-0.5 pl-2.5 pr-1 text-xs dark:bg-base-850"
				>
					<span class="truncate">{f.name}</span>
					<span class="shrink-0 text-base-500">{formatBytes(f.size)}</span>
					<button
						class="shrink-0 rounded-full p-0.5 hover:bg-base-200 dark:hover:bg-base-700"
						aria-label={$i18n.t('Remove')}
						disabled={uploading}
						onclick={() => removeFile(i)}><Icon name="x" class="size-3" /></button
					>
				</span>
			{/each}
		</div>
	{/if}

	<div class="mt-3 grid grid-cols-1 gap-2.5 text-sm md:grid-cols-[1fr_1fr_auto_auto] md:items-end">
		<label class="flex flex-col gap-1">
			<span class="text-xs text-base-500"
				>{$i18n.t('Title')}{nDocs > 1 ? ` (${$i18n.t('only for a single document')})` : ''}</span
			>
			<input
				class="rounded-xl border border-base-100 bg-transparent px-3 py-1.5 outline-none disabled:opacity-50 dark:border-base-800"
				placeholder={$i18n.t('Optional')}
				bind:value={title}
				disabled={nDocs > 1}
			/>
		</label>
		<label class="flex flex-col gap-1">
			<span class="text-xs text-base-500">{$i18n.t('After upload')}</span>
			<select
				class="rounded-xl border border-base-100 bg-transparent px-3 py-1.5 outline-none dark:border-base-800 dark:bg-base-900"
				bind:value={preset}
			>
				<option value="full">{$i18n.t('Full processing')}</option>
				<option value="toc">{$i18n.t('TOC only')}</option>
				<option value="none">{$i18n.t("Don't process")}</option>
			</select>
		</label>
		<label
			class="flex flex-col gap-1"
			title={$i18n.t('If this file is a slice of a bigger pack: pack page = offset + page in file')}
		>
			<span class="text-xs text-base-500">{$i18n.t('Page offset')}</span>
			<input
				type="number"
				min="0"
				class="w-24 rounded-xl border border-base-100 bg-transparent px-3 py-1.5 outline-none dark:border-base-800"
				bind:value={pageOffset}
			/>
		</label>
		<button
			class="rounded-xl bg-base-900 px-4 py-1.5 text-sm text-white transition hover:bg-base-850 disabled:opacity-40 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-0"
			disabled={!files.length || uploading}
			onclick={upload}
		>
			{uploading
				? $i18n.t('Uploading…')
				: files.length
					? $i18n.t('Upload {{n}} file(s)', { n: files.length })
					: $i18n.t('Upload')}
		</button>
	</div>

	<label
		class="mt-2 flex items-center gap-2 text-sm {canCombine ? '' : 'opacity-50'}"
		title={$i18n.t('Several images become ONE document, one page each, in upload order')}
	>
		<input type="checkbox" bind:checked={combine} disabled={!canCombine || uploading} />
		{$i18n.t('Combine images into one document')}
		{#if canCombine}<span class="text-xs text-base-500">({images.length} {$i18n.t('images')})</span
			>{/if}
	</label>

	{#if uploading}
		<div class="mt-3 flex items-center gap-2">
			<ProgressBar value={progress} className="h-2" />
			<span class="w-28 shrink-0 text-right text-xs text-base-500">
				{progress >= 1
					? $i18n.t('Registering…')
					: `${Math.round(progress * 100)}% · ${formatBytes(totalBytes * progress)}`}
			</span>
			<button class="shrink-0 text-xs text-base-500 hover:text-red-500" onclick={() => abort?.()}
				>{$i18n.t('Cancel')}</button
			>
		</div>
	{/if}
</div>
