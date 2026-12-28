<script lang="ts">
	// /library — every document: status, pages, frozen lock, latest run with live progress, and actions
	// (open, chat, graph, process, pause / resume / kill, delete). Table or grid; upload by button or drop.
	import { onDestroy, onMount } from 'svelte';
	import {
		chatHref,
		DEFAULT_ACCEPT,
		deleteDocument,
		graphHref,
		isActiveRun,
		libraryHref,
		listDocuments,
		runCan,
		type DocumentRow,
		type Run,
		type UploadResult
	} from '$lib/api';
	import { runCache, watchRuns } from '$lib/stores/runs';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import { eidosConfig, formatDate, loadEidosConfig, statusInfo } from '$lib/components/eidos/util';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import DropZone from '$lib/components/chat/DropZone.svelte';
	import FileTile from '$lib/components/chat/FileTile.svelte';
	import { kindOf } from '$lib/components/chat/types';
	import UploadPanel from '$lib/components/eidos/UploadPanel.svelte';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import ProgressBar from '$lib/components/eidos/ProgressBar.svelte';
	import RunStateChip from '$lib/components/runs/RunStateChip.svelte';
	import { FROZEN_TIP, runAction, startRun } from '$lib/components/runs/actions';
	import Modal from '$lib/components/ui/Modal.svelte';
	import Menu from '$lib/components/ui/Menu.svelte';
	import MenuItem from '$lib/components/ui/MenuItem.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';

	const VIEW_KEY = 'eidos.library.view';
	let view = $state<'table' | 'grid'>('table');
	let docs = $state<DocumentRow[]>([]);
	let loaded = $state(false);
	let error = $state('');
	let q = $state('');
	let status = $state<'all' | 'processing' | 'ready' | 'review' | 'failed'>('all');
	let fresh = $state<string[]>([]);
	let showUpload = $state(false);
	let dropped = $state<File[]>([]);
	let menus = $state<Record<string, boolean>>({});
	let timer: ReturnType<typeof setTimeout> | null = null;
	let destroyed = false;

	const runOf = (d: DocumentRow): Run | null =>
		d.run?.id && $runCache[d.run.id] ? ({ ...d.run, ...$runCache[d.run.id] } as Run) : (d.run ?? null);
	const busy = (d: DocumentRow) => isActiveRun(runOf(d)?.state) || d.job?.state === 'running';

	const refresh = async () => {
		if (timer) clearTimeout(timer);
		timer = null;
		try {
			docs = (await listDocuments()) ?? [];
			error = '';
			watchRuns(docs.map((d) => d.run));
		} catch (e) {
			error = (e as Error).message;
		} finally {
			loaded = true;
		}
		if (!destroyed && docs.some(busy)) timer = setTimeout(refresh, 3000);
	};

	onMount(() => {
		try {
			view = localStorage.getItem(VIEW_KEY) === 'grid' ? 'grid' : 'table';
		} catch {
			/* ignore */
		}
		loadEidosConfig();
		refresh();
	});
	onDestroy(() => {
		destroyed = true;
		if (timer) clearTimeout(timer);
	});

	const setView = (v: 'table' | 'grid') => {
		view = v;
		try {
			localStorage.setItem(VIEW_KEY, v);
		} catch {
			/* ignore */
		}
	};

	const onUploaded = async (res: UploadResult) => {
		fresh = (res?.documents ?? []).map((d) => d.version_id);
		showUpload = false;
		dropped = [];
		await refresh();
	};

	const remove = async (d: DocumentRow) => {
		const ok = await confirmAction({
			title: 'Delete document?',
			message: `“${d.title || d.filename}” and everything extracted from it (pages, TOC, graph) will be removed from the database. The file stays on disk.`,
			confirmLabel: 'Delete'
		});
		if (!ok) return;
		try {
			await deleteDocument(d.version_id);
			toast.success(`Deleted ${d.title || d.filename}`);
			refresh();
		} catch (e) {
			toast.error(`Delete: ${(e as Error).message}`);
		}
	};

	const stages = $derived($eidosConfig?.stages ?? []);
	const matchesStatus = (d: DocumentRow) => {
		if (status === 'all') return true;
		if (status === 'processing') return busy(d);
		if (status === 'ready') return d.status === 'ready';
		if (status === 'review') return d.status === 'needs_review';
		return d.status === 'failed' || runOf(d)?.state === 'failed';
	};
	const shown = $derived(
		docs.filter(
			(d) =>
				matchesStatus(d) &&
				(!q.trim() || `${d.title ?? ''} ${d.filename}`.toLowerCase().includes(q.trim().toLowerCase()))
		)
	);
	const counts = $derived({
		processing: docs.filter(busy).length,
		ready: docs.filter((d) => d.status === 'ready').length,
		review: docs.filter((d) => d.status === 'needs_review').length,
		failed: docs.filter((d) => d.status === 'failed' || runOf(d)?.state === 'failed').length
	});
	const filters = $derived([
		{ id: 'all', label: 'All', n: docs.length },
		{ id: 'processing', label: 'Processing', n: counts.processing },
		{ id: 'ready', label: 'Ready', n: counts.ready },
		{ id: 'review', label: 'Needs review', n: counts.review },
		{ id: 'failed', label: 'Failed', n: counts.failed }
	] as const);
</script>

<svelte:head><title>Library · Eidos</title></svelte:head>

<Modal bind:show={showUpload} title="Upload files" size="max-w-2xl" onClose={() => (dropped = [])}>
	<UploadPanel
		accept={$eidosConfig?.upload?.accept?.length ? $eidosConfig.upload.accept : DEFAULT_ACCEPT}
		maxMb={$eidosConfig?.upload?.max_mb ?? null}
		initialFiles={dropped}
		{onUploaded}
	/>
</Modal>

{#snippet actionsMenu(d: DocumentRow)}
	{@const run = runOf(d)}
	{@const can = runCan(run)}
	{@const active = busy(d)}
	<Menu bind:open={menus[d.version_id]} width="w-56">
		{#snippet trigger(toggle)}
			<button
				class="rounded-lg p-1.5 text-base-500 transition hover:bg-base-100 hover:text-base-900 dark:hover:bg-base-800 dark:hover:text-base-0"
				aria-label="Document actions"
				onclick={toggle}><Icon name="more" strokeWidth={2.6} /></button
			>
		{/snippet}
		{#snippet children(close)}
			<MenuItem icon="activity" label="Processing" href={libraryHref(d.version_id)} onclick={close} />
			<MenuItem icon="chat" label="Chat about it" href={chatHref(d.version_id)} onclick={close} />
			<MenuItem icon="graph" label="Knowledge graph" href={graphHref(d.version_id)} onclick={close} />
			<div class="my-1 h-px bg-base-100 dark:bg-base-750"></div>
			{#if run && can.resume}
				<MenuItem icon="play" label="Resume" onclick={() => { close(); runAction({ ...run, filename: d.filename }, 'resume').then(refresh); }} />
			{:else if run && can.pause}
				<MenuItem icon="pause" label="Pause" onclick={() => { close(); runAction({ ...run, filename: d.filename }, 'pause').then(refresh); }} />
			{/if}
			{#if run && can.kill}
				<MenuItem icon="square" label="Kill" danger onclick={() => { close(); runAction({ ...run, filename: d.filename }, 'kill').then(refresh); }} />
			{/if}
			{#if !active}
				<MenuItem icon="play" label="Process (full)" onclick={() => { close(); startRun(d.version_id, 'full', d.filename).then(refresh); }} />
				<MenuItem icon="list" label="TOC only" onclick={() => { close(); startRun(d.version_id, 'toc', d.filename).then(refresh); }} />
				<MenuItem icon="refresh" label="Retry everything" hint="Redo finished pages too" onclick={() => { close(); startRun(d.version_id, 'retry', d.filename).then(refresh); }} />
			{/if}
			<div class="my-1 h-px bg-base-100 dark:bg-base-750"></div>
			<MenuItem
				icon="trash"
				label="Delete"
				danger
				disabled={active}
				title={active ? 'Not while a run is active' : undefined}
				onclick={() => { close(); remove(d); }}
			/>
		{/snippet}
	</Menu>
{/snippet}

<DropZone
	onFiles={(f) => {
		dropped = f;
		showUpload = true;
	}}
	label="Add files to the library"
	class="flex h-full min-h-0 flex-col"
>
	<PageHeader title="Library">
		{#snippet actions()}
			<div class="flex rounded-full bg-base-100 p-0.5 dark:bg-base-800">
				<button
					class="rounded-full p-1.5 transition {view === 'table' ? 'bg-base-0 shadow-sm dark:bg-base-700' : 'text-base-500'}"
					aria-label="Table view"
					title="Table"
					onclick={() => setView('table')}><Icon name="list" class="size-4" /></button
				>
				<button
					class="rounded-full p-1.5 transition {view === 'grid' ? 'bg-base-0 shadow-sm dark:bg-base-700' : 'text-base-500'}"
					aria-label="Grid view"
					title="Grid"
					onclick={() => setView('grid')}><Icon name="thumb" class="size-4" /></button
				>
			</div>
			<button
				class="inline-flex items-center gap-1.5 rounded-full bg-base-900 px-3.5 py-1.5 text-sm text-white transition hover:opacity-85 dark:bg-base-0 dark:text-base-900"
				onclick={() => {
					dropped = [];
					showUpload = true;
				}}><Icon name="upload" class="size-4" />Upload</button
			>
		{/snippet}
	</PageHeader>

	<div class="min-h-0 flex-1 overflow-y-auto">
		<div class="mx-auto w-full max-w-6xl px-4 pt-2 pb-12 lg:px-8">
			<div class="mb-4 flex flex-wrap items-center gap-2">
				<div class="flex flex-wrap gap-1">
					{#each filters as f (f.id)}
						<button
							class="rounded-full px-3 py-1 text-sm transition {status === f.id
								? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
								: 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'}"
							onclick={() => (status = f.id)}
						>
							{f.label}{#if f.n}<span class="ml-1 opacity-60">{f.n}</span>{/if}
						</button>
					{/each}
				</div>
				<div
					class="ml-auto flex w-full items-center gap-2 rounded-full border border-base-200 px-3 py-1.5 sm:w-64 dark:border-base-750"
				>
					<Icon name="search" class="size-4 text-base-400" />
					<input
						bind:value={q}
						class="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-base-400"
						placeholder="Filter documents"
					/>
				</div>
			</div>

			{#if !loaded}
				<div class="py-16"><Spinner className="size-5" /></div>
			{:else if error && !docs.length}
				<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
			{:else if !docs.length}
				<button
					class="flex w-full flex-col items-center gap-2 rounded-3xl border border-dashed border-base-300 px-6 py-16 text-center transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					onclick={() => (showUpload = true)}
				>
					<Icon name="upload" class="size-7 text-base-400" />
					<div class="text-[15px] font-medium">Your library is empty</div>
					<div class="text-sm text-base-500">Drop tender packs, PDFs or drawing images here, or click to upload.</div>
				</button>
			{:else if !shown.length}
				<div class="py-16 text-center text-sm text-base-500">No documents match.</div>
			{:else if view === 'table'}
				<div class="overflow-x-auto">
					<table class="w-full min-w-[52rem] text-left text-sm">
						<thead class="text-xs text-base-500">
							<tr class="border-b border-base-150 dark:border-base-800">
								<th class="py-2 pr-3 font-normal">Name</th>
								<th class="px-3 py-2 font-normal">Status</th>
								<th class="px-3 py-2 text-right font-normal">Pages</th>
								<th class="w-[15rem] px-3 py-2 font-normal">Latest run</th>
								<th class="px-3 py-2 font-normal">Added</th>
								<th class="w-10 py-2"></th>
							</tr>
						</thead>
						<tbody>
							{#each shown as d (d.version_id)}
								{@const run = runOf(d)}
								{@const st = statusInfo(d.status, busy(d), stages)}
								<tr
									class="group border-b border-base-100 transition last:border-0 hover:bg-base-50 dark:border-base-850 dark:hover:bg-base-850/60 {fresh.includes(d.version_id)
										? 'bg-sky-500/5'
										: ''}"
								>
									<td class="max-w-[22rem] py-2.5 pr-3">
										<a href={libraryHref(d.version_id)} class="flex items-center gap-3">
											<FileTile kind={kindOf(d.filename)} size="size-8" />
											<span class="min-w-0">
												<span class="flex items-center gap-1.5">
													<span class="truncate font-medium">{d.title || d.filename}</span>
													{#if d.frozen_at}
														<span class="shrink-0 text-base-400" title={FROZEN_TIP}><Icon name="lock" class="size-3.5" /></span>
													{/if}
												</span>
												{#if d.title}<span class="block truncate text-xs text-base-500">{d.filename}</span>{/if}
											</span>
										</a>
									</td>
									<td class="px-3 py-2.5"><StatusBadge label={st.label} tone={st.tone} pulse={busy(d)} /></td>
									<td class="px-3 py-2.5 text-right tabular-nums">{d.pages ?? '–'}</td>
									<td class="px-3 py-2.5">
										{#if run}
											<div class="flex items-center gap-2">
												<RunStateChip {run} href={libraryHref(d.version_id)} />
											</div>
											{#if run.state === 'running' || run.state === 'pausing'}
												<ProgressBar value={(run.progress?.pct ?? 0) / 100} tone="blue" className="mt-1.5 h-1" />
											{/if}
										{:else if d.progress && d.progress.total_stages}
											<span class="text-xs text-base-500">{d.progress.done_stages}/{d.progress.total_stages} steps</span>
										{:else}
											<span class="text-xs text-base-400">–</span>
										{/if}
									</td>
									<td class="px-3 py-2.5 text-xs whitespace-nowrap text-base-500">{formatDate(d.created_at)}</td>
									<td class="py-2.5 text-right">{@render actionsMenu(d)}</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{:else}
				<div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
					{#each shown as d (d.version_id)}
						{@const run = runOf(d)}
						{@const st = statusInfo(d.status, busy(d), stages)}
						<div
							class="group relative flex flex-col rounded-3xl border border-base-200 p-4 transition hover:shadow-md dark:border-base-800 dark:hover:bg-base-850/50 {fresh.includes(d.version_id)
								? 'ring-1 ring-sky-500/40'
								: ''}"
						>
							<div class="flex items-start gap-3">
								<FileTile
									kind={kindOf(d.filename)}
									state={run?.state ?? null}
									pct={run?.progress?.pct ?? 0}
									size="size-11"
								/>
								<a href={libraryHref(d.version_id)} class="min-w-0 flex-1">
									<span class="flex items-center gap-1.5">
										<span class="truncate font-medium">{d.title || d.filename}</span>
										{#if d.frozen_at}<span class="shrink-0 text-base-400" title={FROZEN_TIP}><Icon name="lock" class="size-3.5" /></span>{/if}
									</span>
									<span class="block text-xs text-base-500">{d.pages ?? '?'} pages · {formatDate(d.created_at)}</span>
								</a>
								{@render actionsMenu(d)}
							</div>
							<div class="mt-4 flex items-center gap-2">
								<StatusBadge label={st.label} tone={st.tone} pulse={busy(d)} />
								{#if run && run.state !== 'completed'}<RunStateChip {run} />{/if}
							</div>
							{#if run && (run.state === 'running' || run.state === 'pausing')}
								<ProgressBar value={(run.progress?.pct ?? 0) / 100} tone="blue" className="mt-3 h-1" />
							{/if}
						</div>
					{/each}
				</div>
			{/if}
		</div>
	</div>
</DropZone>
