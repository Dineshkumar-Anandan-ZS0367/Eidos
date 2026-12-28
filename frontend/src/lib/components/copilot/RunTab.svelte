<script lang="ts">
	// Run: pick the evidence documents (processed versions) and sheets, start the background copilot run,
	// follow it live (polled every 2 s) with pause / resume / kill, its status breakdown and recent events.
	import { onDestroy, onMount } from 'svelte';
	import {
		EidosApiError,
		copilotUnavailable,
		getCopilotRun,
		killCopilotRun,
		listCopilotRunEvents,
		listDocuments,
		pauseCopilotRun,
		resumeCopilotRun,
		runCan,
		startCopilotRun,
		type CopilotRun,
		type CopilotRunEvent,
		type DocumentRow,
		type Run,
		type WorkbookDetail
	} from '$lib/api';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import { formatDate, formatSeconds, statusInfo } from '$lib/components/eidos/util';
	import ProgressBar from '$lib/components/eidos/ProgressBar.svelte';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import RunRing from '$lib/components/ui/RunRing.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Switch from '$lib/components/ui/Switch.svelte';
	import Unavailable from './Unavailable.svelte';
	import {
		ANSWER_STATUS,
		answerStatus,
		btn,
		btnPrimary,
		card,
		copilotRunPct,
		input,
		rememberRun,
		rememberedRun,
		runFromDetail,
		statusAtLeast
	} from './util';

	let {
		workbook,
		onRefresh,
		onGoto
	}: {
		workbook: WorkbookDetail;
		onRefresh: () => void | Promise<void>;
		onGoto: (t: 'understanding' | 'applicability' | 'run' | 'results' | 'export') => void;
	} = $props();

	const RUN_LABEL: Record<string, string> = {
		queued: 'Queued',
		running: 'Running',
		pausing: 'Pausing…',
		paused: 'Paused',
		killing: 'Stopping…',
		killed: 'Killed',
		completed: 'Done',
		failed: 'Failed'
	};
	const LIVE = ['queued', 'running', 'pausing', 'killing'];

	// ------------------------------------------------------------------------------------- documents
	let docs = $state<DocumentRow[]>([]);
	let docsLoaded = $state(false);
	let docsError = $state('');
	let picked = $state<string[]>([]);
	let docQ = $state('');
	let readyOnly = $state(true);

	const isReady = (d: DocumentRow) => d.status === 'ready' || d.status === 'needs_review' || d.status === 'done';
	const shownDocs = $derived(
		docs
			.filter((d) => !readyOnly || isReady(d) || picked.includes(d.version_id))
			.filter(
				(d) =>
					!docQ.trim() ||
					`${d.title ?? ''} ${d.filename}`.toLowerCase().includes(docQ.trim().toLowerCase())
			)
	);
	const togglePick = (vid: string, on: boolean) => {
		picked = on ? [...new Set([...picked, vid])] : picked.filter((v) => v !== vid);
	};

	// ------------------------------------------------------------------------------------- sheets
	const sheetNames = $derived((workbook.sheets ?? []).map((s) => s.name));
	let sheets = $state<string[]>([]);
	let force = $state(false);

	// ------------------------------------------------------------------------------------- run
	let run = $state<CopilotRun | null>(null);
	let events = $state<CopilotRunEvent[]>([]);
	let runUnavailable = $state(false);
	let starting = $state(false);
	let acting = $state<string | null>(null);
	let timer: ReturnType<typeof setTimeout> | null = null;
	let destroyed = false;

	const live = $derived(!!run && LIVE.includes(run.state));
	const can = $derived(runCan(run as unknown as Pick<Run, 'state' | 'can'> | null));
	const pct = $derived(copilotRunPct(run));

	const poll = async () => {
		if (timer) clearTimeout(timer);
		timer = null;
		if (!run) return;
		const wasLive = LIVE.includes(run.state);
		try {
			const r = await getCopilotRun(run.id);
			const ev = Array.isArray(r.events)
				? r.events
				: await listCopilotRunEvents(r.id).catch(() => events);
			if (destroyed) return;
			run = r;
			events = ev;
			runUnavailable = false;
			if (wasLive && !LIVE.includes(r.state)) {
				if (r.state === 'completed') toast.success('Copilot run finished: review the results');
				else if (r.state === 'failed') toast.error(`Copilot run failed${r.error ? `: ${r.error}` : ''}`);
				onRefresh();
			}
		} catch (e) {
			if (copilotUnavailable(e)) runUnavailable = true;
		}
		if (!destroyed && run && LIVE.includes(run.state)) timer = setTimeout(poll, 2000);
	};

	onMount(async () => {
		// documents
		listDocuments()
			.then((d) => {
				docs = d ?? [];
				const pre = workbook.evidence_version_ids ?? [];
				picked = pre.length ? pre.filter((v) => docs.some((x) => x.version_id === v)) : docs.filter(isReady).map((x) => x.version_id);
			})
			.catch((e) => (docsError = (e as Error).message))
			.finally(() => (docsLoaded = true));
		sheets = [...sheetNames];
		// the latest run: from the workbook detail, else the one this browser started
		const r = runFromDetail(workbook);
		if (r) {
			run = r;
			poll();
		} else {
			const rid = rememberedRun(workbook.id);
			if (rid) {
				try {
					run = await getCopilotRun(rid);
					poll();
				} catch {
					/* gone */
				}
			}
		}
	});
	onDestroy(() => {
		destroyed = true;
		if (timer) clearTimeout(timer);
	});

	const start = async () => {
		if (!picked.length) {
			toast.info('Pick at least one evidence document.');
			return;
		}
		starting = true;
		try {
			const r = await startCopilotRun(workbook.id, {
				version_ids: picked,
				sheets: sheets.length && sheets.length < sheetNames.length ? sheets : undefined,
				force: force || undefined
			});
			run = r;
			events = [];
			rememberRun(workbook.id, r.id);
			toast.success('Copilot run started');
			onRefresh();
			poll();
		} catch (e) {
			if (e instanceof EidosApiError && e.status === 409) toast.info(`A run is already active: ${e.message}`);
			else if (copilotUnavailable(e)) toast.error('Runs are not available on the server yet.');
			else toast.error(`Start: ${(e as Error).message}`);
		} finally {
			starting = false;
		}
	};

	const act = async (verb: 'pause' | 'resume' | 'kill') => {
		if (!run) return;
		if (verb === 'kill') {
			const ok = await confirmAction({
				title: 'Kill this copilot run?',
				message: 'Work stops now. Answers already stored are kept; Resume continues with the remaining requirements.',
				confirmLabel: 'Kill run'
			});
			if (!ok) return;
		}
		acting = verb;
		try {
			const fn = verb === 'pause' ? pauseCopilotRun : verb === 'resume' ? resumeCopilotRun : killCopilotRun;
			const r = await fn(run.id);
			if (r?.id) run = r;
			toast.success(verb === 'pause' ? 'Pause requested' : verb === 'resume' ? 'Run resumed' : 'Kill requested');
			poll();
		} catch (e) {
			if (e instanceof EidosApiError && e.status === 409) toast.info(`Cannot ${verb} now: ${e.message}`);
			else toast.error(`${verb[0].toUpperCase()}${verb.slice(1)}: ${(e as Error).message}`);
		} finally {
			acting = null;
		}
	};

	const duration = $derived.by(() => {
		if (!run?.started_at) return '';
		const end = run.finished_at ? new Date(run.finished_at) : new Date();
		return formatSeconds((end.getTime() - new Date(run.started_at).getTime()) / 1000);
	});
	const byStatus = $derived(
		Object.entries(run?.progress?.by_status ?? {}).sort(
			(a, b) => Object.keys(ANSWER_STATUS).indexOf(a[0]) - Object.keys(ANSWER_STATUS).indexOf(b[0])
		)
	);
	const recent = $derived(
		[...events]
			.sort((a, b) => +new Date(b.ts ?? b.at ?? 0) - +new Date(a.ts ?? a.at ?? 0) || Number(b.id ?? 0) - Number(a.id ?? 0))
			.slice(0, 60)
	);
	const ready = $derived(statusAtLeast(workbook.status, 'normalized'));
	const stateTone = $derived(
		run?.state === 'failed' ? 'red' : run?.state === 'paused' ? 'amber' : run?.state === 'completed' ? 'teal' : 'blue'
	);
</script>

<div class="space-y-4 pt-3">
	{#if !ready && !run}
		<div class="flex items-start gap-2 rounded-2xl bg-amber-500/10 px-4 py-3 text-sm text-amber-800 dark:text-amber-200">
			<Icon name="info" class="mt-0.5 size-4 shrink-0" />
			<span class="flex-1">Approve the workbook schema and normalize it into requirements before running.</span>
			<button class="text-sm underline" onclick={() => onGoto('understanding')}>Go to Understanding</button>
		</div>
	{/if}

	<!-- current run -->
	{#if runUnavailable}
		<Unavailable title="Run status unavailable" message="The copilot runs endpoint is not available on this server yet." icon="activity" />
	{:else if run}
		<section class="{card} {live ? 'border-sky-500/30 bg-sky-500/[0.03]' : ''}" aria-label="Current run" aria-live="polite">
			<div class="flex flex-wrap items-center gap-3">
				<span class="flex size-10 shrink-0 items-center justify-center rounded-xl bg-base-100 dark:bg-base-800">
					<RunRing state={run.state as Run['state']} {pct} size={22} />
				</span>
				<div class="min-w-0 flex-1">
					<div class="font-medium">
						{RUN_LABEL[run.state] ?? run.state}{run.state === 'running' ? ` ${Math.round(pct)}%` : ''}
						{#if run.phase && live}<span class="font-normal text-base-500"> · {run.phase.replace(/_/g, ' ')}</span>{/if}
					</div>
					<div class="text-xs text-base-500">
						{run.started_at ? `started ${formatDate(run.started_at)}` : `queued ${formatDate(run.created_at)}`}
						{#if duration}· {duration}{/if}
						{#if run.options?.version_ids?.length}· {run.options.version_ids.length} evidence document{run.options.version_ids.length === 1 ? '' : 's'}{/if}
						{#if live}· refreshing every 2 s{/if}
					</div>
				</div>
				{#if run.control_request}
					<span class="rounded-full bg-amber-500/15 px-2 py-0.5 text-xs text-amber-700 dark:text-amber-300">{run.control_request} requested</span>
				{/if}
				<div class="flex items-center gap-1">
					{#if can.resume}
						<button class={btn} disabled={!!acting} onclick={() => act('resume')}><Icon name="play" class="size-3.5" />Resume</button>
					{:else}
						<button class={btn} disabled={!can.pause || !!acting} onclick={() => act('pause')}><Icon name="pause" class="size-3.5" />Pause</button>
					{/if}
					<button
						class="{btn} hover:!bg-red-500/10 hover:text-red-600 dark:hover:text-red-400"
						disabled={!can.kill || !!acting}
						onclick={() => act('kill')}><Icon name="square" class="size-3.5" />Kill</button
					>
				</div>
			</div>
			<ProgressBar value={pct / 100} tone={stateTone} className="mt-3 h-1.5" />
			<div class="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-base-500 tabular-nums">
				{#if run.progress?.total !== undefined && run.progress?.total !== null}
					<span>{run.progress.done ?? 0} / {run.progress.total} requirements</span>
				{/if}
				{#if run.progress?.failed}<span class="text-red-600 dark:text-red-400">{run.progress.failed} failed</span>{/if}
			</div>
			{#if byStatus.length}
				<div class="mt-3 flex flex-wrap gap-1.5" aria-label="Answers by status">
					{#each byStatus as [s, n] (s)}
						{@const info = answerStatus(s)}
						<span class="inline-flex items-center gap-1.5 rounded-full bg-base-100 px-2.5 py-0.5 text-xs dark:bg-base-850">
							<span class="size-2 rounded-full {info.dot}"></span>{info.label}<span class="font-medium tabular-nums">{n}</span>
						</span>
					{/each}
				</div>
			{/if}
			{#if run.error}
				<div class="mt-3 rounded-xl bg-red-500/10 px-3 py-2 text-sm whitespace-pre-wrap text-red-700 dark:text-red-300">{run.error}</div>
			{/if}
			{#if run.state === 'completed'}
				<div class="mt-3 flex justify-end">
					<button class={btnPrimary} onclick={() => onGoto('results')}>Review results<Icon name="arrow-right" class="size-4" /></button>
				</div>
			{/if}
		</section>
	{/if}

	<!-- new run -->
	<section class={card} aria-labelledby="cop-newrun">
		<div class="mb-1 flex flex-wrap items-center gap-2">
			<h2 id="cop-newrun" class="text-[15px] font-semibold">{run ? 'Start another run' : 'Start a run'}</h2>
			<span class="text-xs text-base-500">{picked.length} evidence document{picked.length === 1 ? '' : 's'} selected</span>
		</div>
		<p class="mb-3 text-sm text-base-500">
			The copilot plans queries for every requirement that is run work (Extract, Calculate or Validate existing in the
			<button class="underline underline-offset-2 hover:text-base-800 dark:hover:text-base-200" onclick={() => onGoto('applicability')}>Applicability</button>
			matrix), retrieves evidence from these processed documents, calculates and validates each answer. Cached answers are
			reused unless the evidence changed.
		</p>

		<div class="grid gap-4 lg:grid-cols-[1fr_16rem]">
			<!-- documents -->
			<div>
				<div class="mb-2 flex flex-wrap items-center gap-2">
					<div class="text-sm font-medium">Evidence documents</div>
					<label class="ml-auto inline-flex items-center gap-1.5 text-xs text-base-600 dark:text-base-300">
						<input type="checkbox" bind:checked={readyOnly} class="accent-base-900 dark:accent-base-0" />Processed only
					</label>
					<button class="text-xs text-base-500 hover:underline" onclick={() => (picked = [...new Set([...picked, ...shownDocs.map((d) => d.version_id)])])}>Select shown</button>
					<button class="text-xs text-base-500 hover:underline" onclick={() => (picked = [])}>Clear</button>
					<input class="{input} w-44 text-xs" placeholder="Filter documents" aria-label="Filter documents" bind:value={docQ} />
				</div>
				{#if !docsLoaded}
					<div class="py-6"><Spinner /></div>
				{:else if docsError}
					<div class="rounded-2xl bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300">{docsError}</div>
				{:else if !docs.length}
					<div class="rounded-2xl border border-dashed border-base-300 px-4 py-6 text-center text-sm text-base-500 dark:border-base-700">
						No documents in the library. Upload and process the drawing pack in the <a href="/library" class="underline">Library</a> first.
					</div>
				{:else}
					<ul class="max-h-80 divide-y divide-base-100 overflow-y-auto rounded-2xl border border-base-200 dark:divide-base-850 dark:border-base-800">
						{#each shownDocs as d (d.version_id)}
							{@const st = statusInfo(d.status, d.job?.state === 'running')}
							<li>
								<label class="flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-base-50 dark:hover:bg-base-850/60">
									<input
										type="checkbox"
										class="size-4 accent-sky-600"
										checked={picked.includes(d.version_id)}
										onchange={(e) => togglePick(d.version_id, e.currentTarget.checked)}
									/>
									<span class="min-w-0 flex-1">
										<span class="block truncate">{d.title || d.filename}</span>
										{#if d.title}<span class="block truncate text-xs text-base-500">{d.filename}</span>{/if}
									</span>
									<span class="text-xs text-base-500 tabular-nums">{d.pages ?? '?'} p.</span>
									<StatusBadge label={st.label} tone={st.tone} />
								</label>
							</li>
						{:else}
							<li class="px-3 py-6 text-center text-xs text-base-500">No documents match.</li>
						{/each}
					</ul>
				{/if}
			</div>

			<!-- sheets + options -->
			<div class="space-y-4">
				<div>
					<div class="mb-2 text-sm font-medium">Sheets</div>
					<div class="space-y-1">
						{#each sheetNames as s (s)}
							<label class="flex items-center gap-2 text-sm">
								<input
									type="checkbox"
									class="size-4 accent-sky-600"
									checked={sheets.includes(s)}
									onchange={(e) => (sheets = e.currentTarget.checked ? [...sheets, s] : sheets.filter((x) => x !== s))}
								/>
								<span class="truncate">{s}</span>
							</label>
						{:else}
							<div class="text-xs text-base-500">All approved sheets.</div>
						{/each}
					</div>
					<div class="mt-1 text-xs text-base-400">Only target columns approved in Understanding are processed.</div>
				</div>
				<div class="flex items-center justify-between gap-2">
					<div>
						<div class="text-sm">Re-answer everything</div>
						<div class="text-xs text-base-500">Ignore cached answers</div>
					</div>
					<Switch bind:checked={force} label="Re-answer everything" />
				</div>
				<button class="{btnPrimary} w-full justify-center" disabled={starting || live || !picked.length || (sheetNames.length > 0 && !sheets.length)} onclick={start}>
					{#if starting}<Spinner className="size-3.5" />{:else}<Icon name="play" class="size-4" />{/if}Start run
				</button>
				{#if live}<div class="text-center text-xs text-base-500">A run is in progress.</div>{/if}
			</div>
		</div>
	</section>

	<!-- events -->
	{#if run}
		<section class={card} aria-labelledby="cop-events">
			<h2 id="cop-events" class="mb-2 text-[15px] font-semibold">Recent events</h2>
			{#if !recent.length}
				<div class="py-4 text-center text-xs text-base-500">No events yet.</div>
			{:else}
				<div class="max-h-96 overflow-y-auto">
					<table class="w-full text-left text-xs">
						<tbody>
							{#each recent as ev, i (`${ev.id ?? i}`)}
								<tr class="border-b border-base-100 align-top last:border-0 dark:border-base-850">
									<td class="py-1.5 pr-3 whitespace-nowrap text-base-500 tabular-nums">{formatDate(ev.ts ?? ev.at)}</td>
									<td class="py-1.5 pr-3 whitespace-nowrap font-medium">{(ev.kind ?? ev.event ?? '').replace(/_/g, ' ')}</td>
									<td class="py-1.5 text-base-700 dark:text-base-300">
										{ev.message ?? ''}
										{#if ev.data && Object.keys(ev.data).length}
											<span class="ml-1 font-mono text-[11px] text-base-400" title={JSON.stringify(ev.data)}>{JSON.stringify(ev.data).slice(0, 140)}</span>
										{/if}
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{/if}
		</section>
	{/if}
</div>
