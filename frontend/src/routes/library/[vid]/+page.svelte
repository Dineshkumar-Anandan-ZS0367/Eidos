<script lang="ts">
	// /library/[vid] — processing screen: the stage timeline from the latest run's progress, the run's log and
	// events, and Pause / Resume / Kill / Re-run. Polls every 2 s while the run is live.
	import { onDestroy, untrack } from 'svelte';
	import { page } from '$app/state';
	import {
		chatHref,
		getDocument,
		getJob,
		getRun,
		graphHref,
		isActiveRun,
		isLive,
		listJobs,
		pageViewerHref,
		RUN_STATE_LABEL,
		runPct,
		type DocumentDetail,
		type Job,
		type ProcessPreset,
		type RunDetail
	} from '$lib/api';
	import { watchRuns } from '$lib/stores/runs';
	import { toast } from '$lib/stores/toast';
	import {
		eidosConfig,
		formatDate,
		formatSeconds,
		formatValue,
		loadEidosConfig,
		rememberVid,
		statusInfo
	} from '$lib/components/eidos/util';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import ProgressBar from '$lib/components/eidos/ProgressBar.svelte';
	import ProcessMenu from '$lib/components/eidos/ProcessMenu.svelte';
	import JobLog from '$lib/components/eidos/JobLog.svelte';
	import RunTimeline from '$lib/components/runs/RunTimeline.svelte';
	import RunControls from '$lib/components/runs/RunControls.svelte';
	import RunStateChip from '$lib/components/runs/RunStateChip.svelte';
	import { FROZEN_TIP, startRun } from '$lib/components/runs/actions';

	const vid = $derived(page.params.vid ?? '');

	let detail = $state<DocumentDetail | null>(null);
	let run = $state<RunDetail | null>(null);
	let job = $state<Job | null>(null);
	let error = $state('');
	let loading = $state(true);
	let tab = $state<'log' | 'events'>('log');
	let timer: ReturnType<typeof setTimeout> | null = null;
	let destroyed = false;
	let lastState: string | null = null;

	const load = async (v: string) => {
		if (timer) clearTimeout(timer);
		timer = null;
		try {
			const d = await getDocument(v);
			if (v !== vid) return;
			detail = d;
			error = '';
			if (d.run?.id) {
				run = await getRun(d.run.id).catch(() => ({ ...d.run! }));
				job = null;
				if (run) watchRuns([run]);
			} else {
				run = null;
				// documents processed before runs existed: show the last job's log
				let j: Job | null = d.job ?? null;
				if (!j) j = (await listJobs(v).catch(() => [] as Job[]))?.[0] ?? null;
				if (j && !j.log_tail) j = await getJob(j.id).catch(() => j);
				job = j;
			}
		} catch (e) {
			error = (e as Error).message;
		} finally {
			loading = false;
		}
		const st = run?.state ?? null;
		if (lastState && st !== lastState) {
			if (st === 'completed') toast.success('Processing finished');
			else if (st === 'failed') toast.error('Processing failed. See the log.');
			else if (st === 'paused') toast.info('Run paused');
			else if (st === 'killed') toast.info('Run killed');
		}
		lastState = st;
		if (destroyed) return;
		if (isLive(st) || job?.state === 'running') timer = setTimeout(() => load(v), 2000);
		else if (st === 'paused') timer = setTimeout(() => load(v), 6000);
	};

	$effect(() => {
		const v = vid;
		if (!v) return;
		untrack(() => {
			rememberVid(v);
			loading = true;
			detail = null;
			run = null;
			job = null;
			lastState = null;
			loadEidosConfig();
			load(v);
		});
	});

	onDestroy(() => {
		destroyed = true;
		if (timer) clearTimeout(timer);
	});

	const rerun = async (preset: ProcessPreset) => {
		if (await startRun(vid, preset, detail?.title || detail?.filename)) load(vid);
	};

	const active = $derived(isActiveRun(run?.state) || job?.state === 'running');
	const stageDefs = $derived($eidosConfig?.stages ?? []);
	const st = $derived(statusInfo(detail?.status, active && run?.state !== 'paused', stageDefs));
	const cov = $derived(detail?.coverage ?? null);
	const covPages = $derived(cov ? cov.complete + cov.partial + cov.failed : 0);
	const residualPct = $derived(
		cov && cov.words_total ? Math.round((cov.residual_words / cov.words_total) * 1000) / 10 : null
	);
	const frozen = $derived(detail?.frozen_at ?? run?.frozen_at ?? null);
	const duration = $derived.by(() => {
		if (!run?.started_at) return null;
		const end = run.finished_at ? new Date(run.finished_at) : new Date();
		return (end.getTime() - new Date(run.started_at).getTime()) / 1000;
	});
	const logLines = $derived(run?.log_tail ?? job?.log_tail ?? []);
	const events = $derived([...(run?.events ?? [])].reverse());

	const btn =
		'inline-flex items-center gap-1.5 rounded-full border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 disabled:opacity-40 dark:border-base-750 dark:hover:bg-base-800';
	const card = 'rounded-3xl border border-base-200 p-4 dark:border-base-800';
</script>

<svelte:head><title>{detail?.title || detail?.filename || 'Processing'} · Eidos</title></svelte:head>

<PageHeader>
	<nav class="flex min-w-0 items-center gap-1 text-[15px]">
		<a href="/library" class="rounded-lg px-2 py-1 text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850">Library</a>
		<Icon name="chevron-right" class="size-3.5 shrink-0 text-base-400" />
		<span class="truncate px-1 font-medium">{detail?.title || detail?.filename || ''}</span>
	</nav>
</PageHeader>

<div class="min-h-0 flex-1 overflow-y-auto">
	<div class="mx-auto flex w-full max-w-6xl flex-col gap-4 px-4 pt-2 pb-12 lg:px-8">
		{#if loading && !detail}
			<div class="py-16"><Spinner className="size-5" /></div>
		{:else if error && !detail}
			<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
		{:else if detail}
			<!-- title + actions -->
			<div class="flex flex-wrap items-start gap-3">
				<div class="min-w-0 flex-1">
					<div class="flex flex-wrap items-center gap-2">
						<h1 class="truncate text-2xl font-semibold tracking-tight">{detail.title || detail.filename}</h1>
						<StatusBadge label={st.label} tone={st.tone} pulse={isLive(run?.state)} />
					</div>
					<div class="mt-0.5 text-sm text-base-500">
						{detail.filename} · {detail.pages ?? '?'} pages · added {formatDate(detail.created_at)}
					</div>
				</div>
				<div class="flex flex-wrap items-center gap-1.5">
					{#if run}
						<RunControls {run} onChanged={() => load(vid)} />
					{/if}
					<ProcessMenu label={run ? 'Re-run' : 'Process'} disabled={active} onPick={rerun} />
					<span class="mx-1 h-5 w-px bg-base-200 dark:bg-base-750"></span>
					<a class={btn} href={graphHref(vid)}><Icon name="graph" class="size-4" />Graph</a>
					<a class={btn} href={pageViewerHref(vid, 1)}><Icon name="page" class="size-4" />Pages</a>
					<a class={btn} href={chatHref(vid)}><Icon name="chat" class="size-4" />Chat</a>
				</div>
			</div>

			{#if frozen}
				<div class="flex items-center gap-2 rounded-2xl bg-base-100 px-4 py-2.5 text-sm text-base-700 dark:bg-base-850 dark:text-base-200">
					<Icon name="lock" class="size-4 shrink-0" />
					<span class="flex-1">{FROZEN_TIP}</span>
					<span class="text-xs text-base-500">since {formatDate(frozen)}</span>
				</div>
			{/if}
			{#if error}
				<div class="rounded-2xl bg-amber-500/10 px-4 py-2 text-xs text-amber-700 dark:text-amber-300">Refresh failed: {error}</div>
			{/if}

			<!-- run summary -->
			{#if run}
				<div class={card}>
					<div class="flex flex-wrap items-center gap-x-4 gap-y-2">
						<RunStateChip {run} size="md" showStage />
						<span class="text-sm text-base-500">
							{run.preset ?? 'run'}{run.attempt && run.attempt > 1 ? ` · attempt ${run.attempt}` : ''}
							{#if run.started_at}· started {formatDate(run.started_at)}{/if}
							{#if duration !== null}· {formatSeconds(duration)}{/if}
						</span>
						{#if run.control_request}
							<span class="rounded-full bg-amber-500/15 px-2 py-0.5 text-xs text-amber-700 dark:text-amber-300">
								{run.control_request} requested
							</span>
						{/if}
						<span class="ml-auto text-xs text-base-500">{isLive(run.state) ? 'refreshing every 2 s' : RUN_STATE_LABEL[run.state]}</span>
					</div>
					<ProgressBar
						value={runPct(run) / 100}
						tone={run.state === 'failed' ? 'red' : run.state === 'paused' ? 'amber' : run.state === 'completed' ? 'teal' : 'blue'}
						className="mt-3 h-1.5"
					/>
					{#if run.error}
						<div class="mt-3 rounded-xl bg-red-500/10 px-3 py-2 text-sm whitespace-pre-wrap text-red-700 dark:text-red-300">{run.error}</div>
					{/if}
				</div>
			{/if}

			<!-- summary cards -->
			<div class="grid grid-cols-2 gap-3 md:grid-cols-3">
				<div class={card}>
					<div class="text-xs text-base-500">Coverage</div>
					{#if cov}
						<div class="text-xl font-semibold tabular-nums">{cov.complete}<span class="text-sm font-normal text-base-500">/{covPages}</span></div>
						<div class="text-xs text-base-500">
							complete · {cov.partial} partial ·
							<span class={cov.failed ? 'text-red-600 dark:text-red-300' : ''}>{cov.failed} failed</span>
						</div>
					{:else}
						<div class="text-sm text-base-500">Not measured yet</div>
					{/if}
				</div>
				<div class={card}>
					<div class="text-xs text-base-500">Words</div>
					{#if cov}
						<div class="text-xl font-semibold tabular-nums">{cov.words_total.toLocaleString()}</div>
						<div class="text-xs text-base-500">{cov.residual_words.toLocaleString()} residual{residualPct !== null ? ` (${residualPct}%)` : ''}</div>
					{:else}
						<div class="text-sm text-base-500">–</div>
					{/if}
				</div>
				<div class="{card} col-span-2 md:col-span-1">
					<div class="text-xs text-base-500">Review</div>
					<div class="text-xl font-semibold tabular-nums {detail.review_open ? 'text-amber-600 dark:text-amber-300' : ''}">{detail.review_open ?? 0}</div>
					<div class="text-xs text-base-500">
						open items{#if detail.graph}
							· {detail.graph.stored_edges.toLocaleString()} stored / {detail.graph.structural_edges.toLocaleString()} structural links{/if}
					</div>
				</div>
			</div>

			<!-- timeline + log / events -->
			<div class="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,24rem)_minmax(0,1fr)]">
				<div class={card}>
					<div class="mb-3 text-[15px] font-semibold">Processing steps</div>
					{#if detail.stages?.length || run?.progress?.stages}
						<RunTimeline stages={detail.stages ?? []} {run} />
					{:else}
						<div class="text-sm text-base-500">No processing steps reported.</div>
					{/if}
				</div>
				<div class="flex h-[calc(100dvh-22rem)] min-h-[22rem] flex-col">
					<div class="mb-2 flex gap-1">
						{#each [{ id: 'log', label: 'Log' }, { id: 'events', label: `Events${events.length ? ` · ${events.length}` : ''}` }] as t (t.id)}
							<button
								class="rounded-full px-3 py-1 text-sm transition {tab === t.id
									? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
									: 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'}"
								onclick={() => (tab = t.id as 'log' | 'events')}>{t.label}</button
							>
						{/each}
					</div>
					<div class="min-h-0 flex-1">
						{#if tab === 'log'}
							<JobLog job={job ?? (run ? { id: run.id, version_id: run.version_id, label: `run · ${run.preset ?? ''}`, state: (run.state === 'completed' ? 'done' : run.state === 'failed' ? 'failed' : run.state === 'killed' ? 'cancelled' : 'running'), started_at: run.started_at ?? null, finished_at: run.finished_at ?? null, exit_code: null, command: null } : null)} lines={logLines} />
						{:else}
							<div class="h-full overflow-y-auto rounded-2xl border border-base-200 dark:border-base-800">
								{#if !events.length}
									<div class="p-6 text-center text-sm text-base-500">No events yet.</div>
								{:else}
									<table class="w-full text-left text-xs">
										<tbody>
											{#each events as ev, i (ev.id ?? i)}
												<tr class="border-b border-base-100 align-top last:border-0 dark:border-base-850">
													<td class="py-1.5 pr-2 pl-3 whitespace-nowrap text-base-500 tabular-nums">{formatDate(ev.at)}</td>
													<td class="px-2 py-1.5 font-medium">{ev.event.replace(/_/g, ' ')}</td>
													<td class="px-2 py-1.5 text-base-500">{ev.stage ?? ''}</td>
													<td class="py-1.5 pr-3 pl-2 break-all text-base-600 dark:text-base-300">{formatValue(ev.detail)}</td>
												</tr>
											{/each}
										</tbody>
									</table>
								{/if}
							</div>
						{/if}
					</div>
				</div>
			</div>
		{/if}
	</div>
</div>
