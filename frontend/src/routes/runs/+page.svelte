<script lang="ts">
	// /runs — Activity: every pipeline run, active ones first, with live progress (polled every 2 s),
	// Pause / Resume / Kill (kill asks first), and a state filter plus a name filter.
	import { onDestroy, onMount } from 'svelte';
	import {
		isActiveRun,
		isLive,
		libraryHref,
		listRuns,
		runPct,
		type Run,
		type RunState
	} from '$lib/api';
	import { formatDate, formatSeconds } from '$lib/components/eidos/util';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import RunRing from '$lib/components/ui/RunRing.svelte';
	import ProgressBar from '$lib/components/eidos/ProgressBar.svelte';
	import RunControls from '$lib/components/runs/RunControls.svelte';
	import RunStateChip from '$lib/components/runs/RunStateChip.svelte';

	type Filter = 'all' | 'active' | RunState;
	let filter = $state<Filter>('all');
	let q = $state('');
	let runs = $state<Run[]>([]);
	let loaded = $state(false);
	let error = $state('');
	let timer: ReturnType<typeof setTimeout> | null = null;
	let destroyed = false;
	let seq = 0;

	const load = async () => {
		if (timer) clearTimeout(timer);
		timer = null;
		const mine = ++seq;
		const f = filter;
		try {
			const rows = await listRuns(
				f === 'all' ? {} : f === 'active' ? { active: true } : { state: f }
			);
			if (mine !== seq) return;
			runs = rows ?? [];
			error = '';
		} catch (e) {
			if (mine === seq) error = (e as Error).message;
		} finally {
			if (mine === seq) loaded = true;
		}
		if (!destroyed && mine === seq) timer = setTimeout(load, 2000);
	};

	onMount(load);
	onDestroy(() => {
		destroyed = true;
		if (timer) clearTimeout(timer);
	});

	const setFilter = (f: Filter) => {
		filter = f;
		loaded = false;
		load();
	};

	const rank = (r: Run) => (isLive(r.state) ? 0 : r.state === 'paused' ? 1 : 2);
	const shown = $derived(
		[...runs]
			.filter((r) => !q.trim() || (r.filename ?? '').toLowerCase().includes(q.trim().toLowerCase()))
			.sort(
				(a, b) =>
					rank(a) - rank(b) ||
					+new Date(b.created_at ?? b.started_at ?? 0) - +new Date(a.created_at ?? a.started_at ?? 0)
			)
	);
	const liveCount = $derived(runs.filter((r) => isLive(r.state)).length);

	const duration = (r: Run) => {
		if (!r.started_at) return '';
		const end = r.finished_at ? new Date(r.finished_at) : r.paused_at && r.state === 'paused' ? new Date(r.paused_at) : new Date();
		return formatSeconds((end.getTime() - new Date(r.started_at).getTime()) / 1000);
	};
	const stageLabel = (r: Run) =>
		r.current_stage ? (r.progress?.stages?.[r.current_stage]?.label ?? r.current_stage.replace(/_/g, ' ')) : '';

	const filters: { id: Filter; label: string }[] = [
		{ id: 'all', label: 'All' },
		{ id: 'active', label: 'Active' },
		{ id: 'paused', label: 'Paused' },
		{ id: 'completed', label: 'Done' },
		{ id: 'failed', label: 'Failed' },
		{ id: 'killed', label: 'Killed' }
	];
</script>

<svelte:head><title>Activity · Eidos</title></svelte:head>

<PageHeader title="Activity" />

<div class="min-h-0 flex-1 overflow-y-auto">
	<div class="mx-auto w-full max-w-5xl px-4 pt-2 pb-12 lg:px-8">
		<div class="mb-1 text-sm text-base-500">
			Background processing runs. {liveCount
				? `${liveCount} in progress · refreshing every 2 s.`
				: 'Nothing is running right now.'}
		</div>
		<div class="mt-3 mb-4 flex flex-wrap items-center gap-2">
			<div class="flex flex-wrap gap-1">
				{#each filters as f (f.id)}
					<button
						class="rounded-full px-3 py-1 text-sm transition {filter === f.id
							? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
							: 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'}"
						onclick={() => setFilter(f.id)}>{f.label}</button
					>
				{/each}
			</div>
			<div class="ml-auto flex w-full items-center gap-2 rounded-full border border-base-200 px-3 py-1.5 sm:w-64 dark:border-base-750">
				<Icon name="filter" class="size-4 text-base-400" />
				<input
					bind:value={q}
					class="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-base-400"
					placeholder="Filter by file name"
				/>
			</div>
		</div>

		{#if !loaded}
			<div class="py-16"><Spinner className="size-5" /></div>
		{:else if error && !runs.length}
			<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
		{:else if !shown.length}
			<div class="flex flex-col items-center gap-2 py-20 text-center">
				<Icon name="activity" class="size-7 text-base-300 dark:text-base-600" />
				<div class="text-sm text-base-500">
					{runs.length ? 'No runs match.' : 'No runs yet. Upload a file in a chat, a project or the Library.'}
				</div>
			</div>
		{:else}
			<ul class="space-y-2">
				{#each shown as r (r.id)}
					{@const pct = runPct(r)}
					<li
						class="fade-in rounded-3xl border p-4 transition {isLive(r.state)
							? 'border-sky-500/30 bg-sky-500/[0.03]'
							: 'border-base-200 dark:border-base-800'}"
					>
						<div class="flex flex-wrap items-center gap-3">
							<span class="flex size-10 shrink-0 items-center justify-center rounded-xl bg-base-100 dark:bg-base-800">
								<RunRing state={r.state} {pct} size={22} />
							</span>
							<div class="min-w-0 flex-1">
								<a href={libraryHref(r.version_id)} class="block truncate font-medium hover:underline">
									{r.filename || r.version_id.slice(0, 8)}
								</a>
								<div class="truncate text-xs text-base-500">
									{r.preset ?? 'run'}{r.attempt && r.attempt > 1 ? ` · attempt ${r.attempt}` : ''}
									· {r.started_at ? `started ${formatDate(r.started_at)}` : `queued ${formatDate(r.created_at)}`}
									{#if duration(r)}· {duration(r)}{/if}
								</div>
							</div>
							<RunStateChip run={r} />
							{#if isActiveRun(r.state) || r.state === 'failed' || r.state === 'killed'}
								<RunControls run={r} onChanged={load} />
							{/if}
						</div>
						{#if isLive(r.state) || r.state === 'paused'}
							<div class="mt-3 flex items-center gap-3">
								<ProgressBar
									value={pct / 100}
									tone={r.state === 'paused' ? 'amber' : 'blue'}
									className="h-1.5"
								/>
								<span class="w-44 shrink-0 truncate text-right text-xs text-base-500 tabular-nums">
									{Math.round(pct)}%{stageLabel(r) ? ` · ${stageLabel(r)}` : ''}
								</span>
							</div>
						{/if}
						{#if r.error}
							<div class="mt-2 line-clamp-3 rounded-xl bg-red-500/10 px-3 py-1.5 text-xs whitespace-pre-wrap text-red-700 dark:text-red-300">
								{r.error}
							</div>
						{/if}
					</li>
				{/each}
			</ul>
		{/if}
	</div>
</div>
