<script lang="ts">
	// Files card of a project: upload (button or drop), and per file the run state ring, the frozen lock and a
	// menu with processing, pause / resume / kill, chat and unlink.
	import {
		chatHref,
		isActiveRun,
		libraryHref,
		linkProjectFiles,
		runCan,
		unlinkProjectFile,
		uploadProjectFiles,
		type ProjectFile,
		type Run
	} from '$lib/api';
	import { runCache, watchRuns } from '$lib/stores/runs';
	import { refreshProjects } from '$lib/stores/projects';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Menu from '$lib/components/ui/Menu.svelte';
	import MenuItem from '$lib/components/ui/MenuItem.svelte';
	import ProgressBar from '$lib/components/eidos/ProgressBar.svelte';
	import FileTile from '$lib/components/chat/FileTile.svelte';
	import RunStateChip from '$lib/components/runs/RunStateChip.svelte';
	import { FROZEN_TIP, runAction, startRun } from '$lib/components/runs/actions';
	import { acceptList, filterFiles } from '$lib/components/chat/files';
	import { kindOf } from '$lib/components/chat/types';
	import LibraryPicker from '$lib/components/chat/LibraryPicker.svelte';

	let {
		projectId,
		files = [],
		onChanged
	}: { projectId: string; files: ProjectFile[]; onChanged: () => void } = $props();

	let input = $state<HTMLInputElement>();
	let uploading = $state<{ n: number; progress: number } | null>(null);
	let menus = $state<Record<string, boolean>>({});
	let pickerOpen = $state(false);

	const link = async (vid: string) => {
		try {
			const res = await linkProjectFiles(projectId, [vid]);
			watchRuns((res?.files ?? []).map((f) => f.run));
			refreshProjects();
			onChanged();
		} catch (e) {
			toast.error(`Add: ${(e as Error).message}`);
		}
	};

	const fresh = (r: Run | null) => (r?.id && $runCache[r.id] ? ({ ...r, ...$runCache[r.id] } as Run) : r);

	export const upload = async (list: File[]) => {
		const ok = filterFiles(list);
		if (!ok.length) return;
		uploading = { n: ok.length, progress: 0 };
		try {
			const res = await uploadProjectFiles(projectId, ok, {}, (p) => {
				if (uploading) uploading.progress = p;
			}).promise;
			watchRuns(res?.runs ?? []);
			const dups = (res?.files ?? []).filter((f) => f.duplicate).length;
			toast.success(
				`${ok.length} file${ok.length > 1 ? 's' : ''} added · processing started${dups ? ` (${dups} already in the library)` : ''}`
			);
			refreshProjects();
			onChanged();
		} catch (e) {
			toast.error(`Upload: ${(e as Error).message}`);
		} finally {
			uploading = null;
		}
	};

	const unlink = async (f: ProjectFile) => {
		const ok = await confirmAction({
			title: 'Remove from project?',
			message: `“${f.filename}” is removed from this project only. It stays in the Library.`,
			confirmLabel: 'Remove'
		});
		if (!ok) return;
		try {
			await unlinkProjectFile(projectId, f.version_id);
			refreshProjects();
			onChanged();
		} catch (e) {
			toast.error(`Remove: ${(e as Error).message}`);
		}
	};
</script>

<LibraryPicker bind:show={pickerOpen} allowAll={false} onPick={(d) => d && link(d.version_id)} />

<section class="rounded-3xl border border-base-200 p-4 dark:border-base-800">
	<div class="mb-3 flex items-center gap-2">
		<div class="flex-1">
			<div class="text-[15px] font-semibold">Files</div>
			<div class="text-xs text-base-500">Chats in this project answer from these.</div>
		</div>
		<button
			class="rounded-full p-2 text-base-500 transition hover:bg-base-100 hover:text-base-800 dark:hover:bg-base-850 dark:hover:text-base-100"
			title="Add from library"
			aria-label="Add from library"
			onclick={() => (pickerOpen = true)}><Icon name="library" class="size-4" /></button
		>
		<button
			class="inline-flex items-center gap-1.5 rounded-full border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 disabled:opacity-40 dark:border-base-750 dark:hover:bg-base-850"
			disabled={!!uploading}
			onclick={() => input?.click()}><Icon name="plus" class="size-4" />Add</button
		>
		<input
			bind:this={input}
			type="file"
			multiple
			accept={acceptList().join(',')}
			class="hidden"
			onchange={(e) => {
				upload(Array.from((e.currentTarget as HTMLInputElement).files ?? []));
				(e.currentTarget as HTMLInputElement).value = '';
			}}
		/>
	</div>

	{#if uploading}
		<div class="mb-3 flex items-center gap-2 text-xs text-base-500">
			<ProgressBar value={uploading.progress} className="h-1.5" tone="blue" />
			<span class="shrink-0"
				>{uploading.progress >= 1 ? 'Registering…' : `Uploading ${uploading.n} · ${Math.round(uploading.progress * 100)}%`}</span
			>
		</div>
	{/if}

	{#if !files.length}
		<button
			class="flex w-full flex-col items-center gap-1.5 rounded-2xl border border-dashed border-base-300 px-4 py-6 text-center text-sm text-base-500 transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
			onclick={() => input?.click()}
		>
			<Icon name="upload" class="size-5" />
			Drop PDFs or drawing images here, or click to add
		</button>
	{:else}
		<ul class="-mx-1.5 space-y-px">
			{#each files as f (f.version_id)}
				{@const run = fresh(f.run)}
				{@const can = runCan(run)}
				{@const active = isActiveRun(run?.state)}
				<li class="group flex items-center gap-2.5 rounded-xl px-1.5 py-1.5 hover:bg-base-50 dark:hover:bg-base-850">
					<FileTile
						kind={kindOf(f.filename)}
						state={run?.state ?? (f.status === 'ready' || f.status === 'needs_review' ? 'completed' : null)}
						pct={run?.progress?.pct ?? 0}
						size="size-8"
					/>
					<a href={libraryHref(f.version_id)} class="min-w-0 flex-1">
						<span class="flex items-center gap-1">
							<span class="truncate text-sm font-medium">{f.filename}</span>
							{#if f.frozen_at || run?.frozen_at}
								<span title={FROZEN_TIP} class="shrink-0 text-base-400"><Icon name="lock" class="size-3.5" /></span>
							{/if}
						</span>
						<span class="flex items-center gap-1 text-xs text-base-500">
							{#if f.pages}{f.pages} p. ·{/if}
							{#if run && active}
								<RunStateChip {run} />
							{:else if run?.state === 'failed' || run?.state === 'killed'}
								<span class="text-red-600 dark:text-red-400">{run.state === 'failed' ? 'Failed' : 'Killed'}</span>
							{:else}
								{f.status === 'ready' ? 'Ready' : f.status.replace(/_/g, ' ')}
							{/if}
						</span>
					</a>
					<span class="transition {menus[f.version_id] ? 'opacity-100' : 'opacity-0 group-hover:opacity-100 focus-within:opacity-100'}">
						<Menu bind:open={menus[f.version_id]} width="w-52">
							{#snippet trigger(toggle)}
								<button
									class="rounded-md p-1 text-base-500 hover:text-base-900 dark:hover:text-base-0"
									aria-label="File options"
									onclick={toggle}><Icon name="more" strokeWidth={2.6} /></button
								>
							{/snippet}
							{#snippet children(close)}
								<MenuItem icon="activity" label="Open processing" href={libraryHref(f.version_id)} onclick={close} />
								<MenuItem icon="chat" label="Chat about this file" href={chatHref(f.version_id)} onclick={close} />
								{#if run && (can.pause || can.resume || can.kill)}
									<div class="my-1 h-px bg-base-100 dark:bg-base-750"></div>
									{#if can.resume}
										<MenuItem icon="play" label="Resume" onclick={() => { close(); runAction(run, 'resume'); }} />
									{:else if can.pause}
										<MenuItem icon="pause" label="Pause" onclick={() => { close(); runAction(run, 'pause'); }} />
									{/if}
									{#if can.kill}
										<MenuItem icon="square" label="Kill" danger onclick={() => { close(); runAction(run, 'kill'); }} />
									{/if}
								{/if}
								{#if !active}
									<MenuItem
										icon="refresh"
										label={run ? 'Process again' : 'Process'}
										onclick={async () => {
											close();
											if (await startRun(f.version_id, 'full', f.filename)) onChanged();
										}}
									/>
								{/if}
								<div class="my-1 h-px bg-base-100 dark:bg-base-750"></div>
								<MenuItem icon="x" label="Remove from project" onclick={() => { close(); unlink(f); }} />
							{/snippet}
						</Menu>
					</span>
				</li>
			{/each}
		</ul>
	{/if}
</section>
