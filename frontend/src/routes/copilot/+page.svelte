<script lang="ts">
	// /copilot — BOQ Copilot: every uploaded BOQ/MTO workbook with its lifecycle status; upload .xlsx by button
	// or by dropping files anywhere on the screen. Polls while a workbook is running.
	import { onDestroy, onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import {
		COPILOT_ACCEPT,
		copilotHref,
		copilotUnavailable,
		listWorkbooks,
		uploadWorkbooks,
		type Workbook
	} from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import { formatBytes, formatDate } from '$lib/components/eidos/util';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import ProgressBar from '$lib/components/eidos/ProgressBar.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Unavailable from '$lib/components/copilot/Unavailable.svelte';
	import { WORKBOOK_STATUS, btnPrimary, workbookStatus } from '$lib/components/copilot/util';

	let workbooks = $state<Workbook[]>([]);
	let loaded = $state(false);
	let error = $state('');
	let unavailable = $state(false);
	let q = $state('');
	let status = $state('all');
	let fresh = $state<string[]>([]);
	let uploading = $state<{ names: string[]; pct: number; abort: () => void } | null>(null);
	let depth = $state(0);
	let fileInput = $state<HTMLInputElement>();
	let timer: ReturnType<typeof setTimeout> | null = null;
	let destroyed = false;

	const refresh = async () => {
		if (timer) clearTimeout(timer);
		timer = null;
		try {
			workbooks = (await listWorkbooks()) ?? [];
			error = '';
			unavailable = false;
		} catch (e) {
			if (copilotUnavailable(e)) unavailable = true;
			else error = (e as Error).message;
		} finally {
			loaded = true;
		}
		if (!destroyed && workbooks.some((w) => w.status === 'running')) timer = setTimeout(refresh, 4000);
	};

	onMount(refresh);
	onDestroy(() => {
		destroyed = true;
		if (timer) clearTimeout(timer);
	});

	const extOf = (n: string) => {
		const i = n.lastIndexOf('.');
		return i >= 0 ? n.slice(i).toLowerCase() : '';
	};

	const upload = async (list: FileList | File[] | null | undefined) => {
		const all = Array.from(list ?? []);
		const files = all.filter((f) => COPILOT_ACCEPT.includes(extOf(f.name)));
		const skipped = all.filter((f) => !files.includes(f)).map((f) => f.name);
		if (skipped.length) toast.error(`Not an Excel workbook: ${skipped.join(', ')}. Use .xlsx or .xlsm.`);
		if (!files.length || uploading) return;
		const up = uploadWorkbooks(files, (f) => {
			if (uploading) uploading.pct = f;
		});
		uploading = { names: files.map((f) => f.name), pct: 0, abort: up.abort };
		try {
			const created = await up.promise;
			fresh = created.map((w) => w.id);
			toast.success(`Uploaded ${files.length} workbook${files.length === 1 ? '' : 's'}`);
			await refresh();
			if (created.length === 1) goto(copilotHref(created[0].id));
		} catch (e) {
			if (copilotUnavailable(e)) {
				unavailable = true;
				toast.error('The BOQ Copilot upload endpoint is not available on this server yet.');
			} else toast.error(`Upload: ${(e as Error).message}`);
		} finally {
			uploading = null;
			if (fileInput) fileInput.value = '';
		}
	};

	const counts = $derived.by(() => {
		const c: Record<string, number> = {};
		for (const w of workbooks) c[w.status] = (c[w.status] ?? 0) + 1;
		return c;
	});
	const filters = $derived([
		{ id: 'all', label: 'All', n: workbooks.length },
		...Object.keys(WORKBOOK_STATUS)
			.filter((s) => counts[s])
			.map((s) => ({ id: s, label: WORKBOOK_STATUS[s].label, n: counts[s] }))
	]);
	const shown = $derived(
		workbooks
			.filter((w) => status === 'all' || w.status === status)
			.filter((w) => !q.trim() || w.filename.toLowerCase().includes(q.trim().toLowerCase()))
			.sort((a, b) => +new Date(b.created_at ?? 0) - +new Date(a.created_at ?? 0))
	);

	const hasFiles = (e: DragEvent) => !!e.dataTransfer && [...e.dataTransfer.types].includes('Files');
	const sheetCount = (w: Workbook) => (Array.isArray(w.sheets) ? w.sheets.length : null);
	const answered = (w: Workbook) => {
		const c = w.answer_counts;
		if (!c) return null;
		const total = Object.values(c).reduce((a, b) => a + (Number(b) || 0), 0);
		return { total, approved: Number(c.approved ?? 0) };
	};
</script>

<svelte:head><title>BOQ Copilot · Eidos</title></svelte:head>

<input
	bind:this={fileInput}
	type="file"
	multiple
	accept={COPILOT_ACCEPT.join(',')}
	class="hidden"
	aria-label="Choose Excel workbooks"
	onchange={(e) => upload(e.currentTarget.files)}
/>

<div
	class="relative flex h-full min-h-0 flex-col"
	role="region"
	aria-label="BOQ Copilot workbooks; drop .xlsx files here"
	ondragenter={(e) => {
		if (!hasFiles(e)) return;
		e.preventDefault();
		depth += 1;
	}}
	ondragover={(e) => {
		if (!hasFiles(e)) return;
		e.preventDefault();
		if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
	}}
	ondragleave={(e) => {
		if (!hasFiles(e)) return;
		depth = Math.max(0, depth - 1);
	}}
	ondrop={(e) => {
		if (!hasFiles(e)) return;
		e.preventDefault();
		depth = 0;
		upload(e.dataTransfer?.files);
	}}
>
	<PageHeader title="BOQ Copilot">
		{#snippet actions()}
			<button class={btnPrimary} disabled={!!uploading} onclick={() => fileInput?.click()}>
				<Icon name="upload" class="size-4" />Upload workbooks
			</button>
		{/snippet}
	</PageHeader>

	<div class="min-h-0 flex-1 overflow-y-auto">
		<div class="mx-auto w-full max-w-6xl px-4 pt-2 pb-12 lg:px-8">
			<div class="mb-1 text-sm text-base-500">
				Fill engineering BOQ / MTO workbooks from the processed drawing pack. You approve how each workbook is
				read, then every answer and its evidence, before anything is written back to a copy.
			</div>

			{#if uploading}
				<div class="fade-in mt-3 flex items-center gap-3 rounded-2xl border border-sky-500/30 bg-sky-500/[0.04] px-4 py-3">
					<Spinner className="size-4" />
					<div class="min-w-0 flex-1">
						<div class="truncate text-sm">Uploading {uploading.names.join(', ')}</div>
						<ProgressBar value={uploading.pct} tone="blue" className="mt-1.5 h-1" />
					</div>
					<button
						class="rounded-lg p-1.5 text-base-500 hover:bg-base-100 dark:hover:bg-base-800"
						aria-label="Cancel upload"
						onclick={() => uploading?.abort()}><Icon name="x" /></button
					>
				</div>
			{/if}

			{#if workbooks.length}
				<div class="mt-3 mb-4 flex flex-wrap items-center gap-2">
					<div class="flex flex-wrap gap-1" role="group" aria-label="Filter by status">
						{#each filters as f (f.id)}
							<button
								class="rounded-full px-3 py-1 text-sm transition {status === f.id
									? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
									: 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'}"
								aria-pressed={status === f.id}
								onclick={() => (status = f.id)}
							>
								{f.label}<span class="ml-1 opacity-60">{f.n}</span>
							</button>
						{/each}
					</div>
					<div class="ml-auto flex w-full items-center gap-2 rounded-full border border-base-200 px-3 py-1.5 sm:w-64 dark:border-base-750">
						<Icon name="search" class="size-4 text-base-400" />
						<input
							bind:value={q}
							class="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-base-400"
							placeholder="Filter workbooks"
							aria-label="Filter workbooks by name"
						/>
					</div>
				</div>
			{/if}

			{#if !loaded}
				<div class="py-16"><Spinner className="size-5" /></div>
			{:else if unavailable}
				<div class="mt-4">
					<Unavailable
						title="BOQ Copilot is not enabled yet"
						message="The server does not expose /api/copilot yet. Once the copilot backend is deployed, upload BOQ / MTO workbooks here."
						icon="grid"
					/>
				</div>
			{:else if error && !workbooks.length}
				<div class="mt-4 rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
			{:else if !workbooks.length}
				<button
					class="mt-4 flex w-full flex-col items-center gap-2 rounded-3xl border border-dashed border-base-300 px-6 py-16 text-center transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					onclick={() => fileInput?.click()}
				>
					<Icon name="grid" class="size-7 text-base-400" />
					<div class="text-[15px] font-medium">No workbooks yet</div>
					<div class="text-sm text-base-500">Drop BOQ / MTO workbooks (.xlsx) here, or click to upload. Originals are never modified.</div>
				</button>
			{:else if !shown.length}
				<div class="py-16 text-center text-sm text-base-500">No workbooks match.</div>
			{:else}
				<div class="overflow-x-auto">
					<table class="w-full min-w-[48rem] text-left text-sm">
						<thead class="text-xs text-base-500">
							<tr class="border-b border-base-150 dark:border-base-800">
								<th class="py-2 pr-3 font-normal">Workbook</th>
								<th class="px-3 py-2 font-normal">Status</th>
								<th class="px-3 py-2 text-right font-normal">Sheets</th>
								<th class="px-3 py-2 text-right font-normal">Requirements</th>
								<th class="px-3 py-2 font-normal">Answers</th>
								<th class="px-3 py-2 font-normal">Added</th>
							</tr>
						</thead>
						<tbody>
							{#each shown as w (w.id)}
								{@const st = workbookStatus(w.status)}
								{@const ans = answered(w)}
								<tr
									class="border-b border-base-100 transition last:border-0 hover:bg-base-50 dark:border-base-850 dark:hover:bg-base-850/60 {fresh.includes(w.id)
										? 'bg-sky-500/5'
										: ''}"
								>
									<td class="max-w-[24rem] py-2.5 pr-3">
										<a href={copilotHref(w.id)} class="flex items-center gap-3">
											<span class="flex size-8 shrink-0 items-center justify-center rounded-lg bg-emerald-600 text-white">
												<Icon name="grid" class="size-[18px]" strokeWidth={1.8} />
											</span>
											<span class="min-w-0">
												<span class="block truncate font-medium hover:underline">{w.filename}</span>
												<span class="block truncate text-xs text-base-500">
													{[w.discipline, w.size_bytes ? formatBytes(w.size_bytes) : ''].filter(Boolean).join(' · ')}
												</span>
											</span>
										</a>
									</td>
									<td class="px-3 py-2.5" title={w.error || st.hint}>
										<StatusBadge label={st.label} tone={st.tone} pulse={w.status === 'running'} />
									</td>
									<td class="px-3 py-2.5 text-right tabular-nums">{sheetCount(w) ?? '–'}</td>
									<td class="px-3 py-2.5 text-right tabular-nums">{w.requirement_count ?? '–'}</td>
									<td class="px-3 py-2.5 text-xs text-base-500 tabular-nums">
										{#if ans && ans.total}{ans.approved}/{ans.total} approved{:else}–{/if}
									</td>
									<td class="px-3 py-2.5 text-xs whitespace-nowrap text-base-500">{formatDate(w.created_at)}</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{/if}
		</div>
	</div>

	{#if depth > 0}
		<div class="pointer-events-none absolute inset-0 z-40 flex items-center justify-center bg-base-0/85 backdrop-blur-sm dark:bg-base-900/85">
			<div class="fade-in flex flex-col items-center gap-3 text-center">
				<span class="flex size-14 items-center justify-center rounded-2xl bg-emerald-600 text-white shadow-lg">
					<Icon name="grid" class="size-7" />
				</span>
				<div class="text-lg font-semibold">Add BOQ / MTO workbooks</div>
				<div class="text-sm text-base-500">Excel files (.xlsx, .xlsm). The originals are stored unchanged.</div>
			</div>
		</div>
	{/if}
</div>
