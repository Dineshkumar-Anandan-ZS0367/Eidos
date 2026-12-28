<script lang="ts">
	// /copilot/[id]?tab=understanding|applicability|run|results|workbook|spec|export — one workbook through the
	// copilot: HITL #1 (schema review + scope), the applicability matrix (what the run works on), the evidence run, HITL #2 (results + evidence), the workbook viewer with
	// the cell diagnosis (?tab=workbook&sheet=…&cell=…), the specification check (mapping approval + findings)
	// and the export.
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { copilotHref, copilotUnavailable, getWorkbook, qs, type WorkbookDetail } from '$lib/api';
	import { formatBytes, formatDate } from '$lib/components/eidos/util';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Unavailable from '$lib/components/copilot/Unavailable.svelte';
	import UnderstandingTab from '$lib/components/copilot/UnderstandingTab.svelte';
	import ApplicabilityTab from '$lib/components/copilot/ApplicabilityTab.svelte';
	import RunTab from '$lib/components/copilot/RunTab.svelte';
	import ResultsTab from '$lib/components/copilot/ResultsTab.svelte';
	import ExportTab from '$lib/components/copilot/ExportTab.svelte';
	import WorkbookTab from '$lib/components/copilot/WorkbookTab.svelte';
	import SpecCheckTab from '$lib/components/copilot/SpecCheckTab.svelte';
	import { statusAtLeast, workbookStatus } from '$lib/components/copilot/util';

	type TabId = 'understanding' | 'applicability' | 'run' | 'results' | 'workbook' | 'spec' | 'export';
	const TABS: { id: TabId; label: string; icon: IconName; hint: string }[] = [
		{ id: 'understanding', label: 'Understanding', icon: 'layers', hint: 'Review how the workbook is read (HITL #1)' },
		{ id: 'applicability', label: 'Applicability', icon: 'sliders', hint: 'Which cells the run works on (extract / calculate / validate existing) and why; override and the agent pass' },
		{ id: 'run', label: 'Run', icon: 'play', hint: 'Find answers in the evidence documents' },
		{ id: 'results', label: 'Results', icon: 'check-circle', hint: 'Review answers and evidence (HITL #2)' },
		{ id: 'workbook', label: 'Workbook', icon: 'grid', hint: 'The workbook with Copilot cells marked; select a cell for its diagnosis' },
		{ id: 'spec', label: 'Spec check', icon: 'shield', hint: 'Check every row against the specification table (mapping approval + findings)' },
		{ id: 'export', label: 'Export', icon: 'upload', hint: 'Download the filled workbook and the evidence report' }
	];

	const id = $derived(page.params.id ?? '');
	let wb = $state<WorkbookDetail | null>(null);
	let loading = $state(true);
	let error = $state('');
	let notFound = $state(false);

	const load = async (wid: string) => {
		try {
			const d = await getWorkbook(wid);
			if (wid !== id) return;
			wb = d;
			error = '';
			notFound = false;
		} catch (e) {
			if (wid !== id) return;
			if (copilotUnavailable(e)) notFound = true;
			else error = (e as Error).message;
		} finally {
			if (wid === id) loading = false;
		}
	};

	$effect(() => {
		const wid = id;
		wb = null;
		loading = true;
		notFound = false;
		load(wid);
	});

	const refresh = () => load(id);

	const defaultTab = (s: string | undefined): TabId =>
		s === 'running'
			? 'run'
			: s === 'answered' || s === 'reviewed'
				? 'results'
				: s === 'exported'
					? 'export'
					: s === 'normalized'
						? 'run'
						: 'understanding';

	const tabParam = $derived(page.url.searchParams.get('tab') as TabId | null);
	const tab = $derived<TabId>(
		tabParam && TABS.some((t) => t.id === tabParam) ? tabParam : defaultTab(wb?.status)
	);
	const setTab = (t: TabId) => goto(copilotHref(id, t), { replaceState: true, noScroll: true, keepFocus: true });
	/** Spec check -> workbook viewer at a row (deep link ?tab=workbook&sheet=…&cell=…; a history entry, so Back returns). */
	const openCell = (sheet: string, cell: string) =>
		goto(`${copilotHref(id)}${qs({ tab: 'workbook', sheet, cell })}`, { noScroll: true });

	const onTabKey = (e: KeyboardEvent, i: number) => {
		if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
		e.preventDefault();
		const n = (i + (e.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length;
		setTab(TABS[n].id);
		document.getElementById(`cop-tab-${TABS[n].id}`)?.focus();
	};

	const st = $derived(workbookStatus(wb?.status));
	const steps = $derived([
		{ label: 'Profiled', done: statusAtLeast(wb?.status, 'profiled') },
		{ label: 'Schema approved', done: statusAtLeast(wb?.status, 'approved') },
		{ label: 'Normalized', done: statusAtLeast(wb?.status, 'normalized') },
		{ label: 'Answered', done: statusAtLeast(wb?.status, 'answered') },
		{ label: 'Exported', done: statusAtLeast(wb?.status, 'exported') }
	]);
</script>

<svelte:head><title>{wb?.filename ?? 'Workbook'} · BOQ Copilot · Eidos</title></svelte:head>

<PageHeader>
	<a
		href="/copilot"
		class="inline-flex items-center gap-1 rounded-lg px-1.5 py-1 text-sm text-base-500 transition hover:bg-base-100 hover:text-base-900 dark:hover:bg-base-850 dark:hover:text-base-0"
		><Icon name="chevron-left" class="size-4" />BOQ Copilot</a
	>
	{#if wb}
		<span class="text-base-300 dark:text-base-700">/</span>
		<span class="truncate text-[15px] font-medium">{wb.filename}</span>
	{/if}
</PageHeader>

<div class="min-h-0 flex-1 overflow-y-auto">
	<div class="mx-auto flex w-full {tab === 'workbook' ? 'max-w-[120rem] pb-6' : 'max-w-7xl pb-16'} flex-col gap-4 px-4 pt-2 lg:px-8">
		{#if loading && !wb}
			<div class="py-16"><Spinner className="size-5" /></div>
		{:else if notFound}
			<Unavailable
				title="Workbook not found"
				message="This workbook does not exist, or the BOQ Copilot API is not enabled on this server yet."
				icon="grid"
			/>
		{:else if error && !wb}
			<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
		{:else if wb}
			<div class="flex flex-wrap items-start gap-3">
				<div class="min-w-0 flex-1">
					<div class="flex flex-wrap items-center gap-2">
						<h1 class="truncate text-2xl font-semibold tracking-tight">{wb.filename}</h1>
						<StatusBadge label={st.label} tone={st.tone} pulse={wb.status === 'running'} />
					</div>
					<div class="mt-0.5 text-sm text-base-500">
						{[
							wb.discipline,
							Array.isArray(wb.sheets) ? `${wb.sheets.length} sheet${wb.sheets.length === 1 ? '' : 's'}` : '',
							wb.size_bytes ? formatBytes(wb.size_bytes) : '',
							wb.created_at ? `added ${formatDate(wb.created_at)}` : ''
						]
							.filter(Boolean)
							.join(' · ')}
					</div>
				</div>
				<ol class="flex flex-wrap items-center gap-1 text-xs" aria-label="Progress">
					{#each steps as s, i (s.label)}
						{#if i}<span class="h-px w-3 bg-base-200 dark:bg-base-750"></span>{/if}
						<li
							class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 {s.done
								? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
								: 'bg-base-100 text-base-500 dark:bg-base-850'}"
						>
							{#if s.done}<Icon name="check" class="size-3" />{/if}{s.label}
						</li>
					{/each}
				</ol>
			</div>

			{#if wb.error}
				<div class="rounded-2xl bg-red-500/10 px-4 py-2.5 text-sm whitespace-pre-wrap text-red-700 dark:text-red-300">{wb.error}</div>
			{/if}

			<div
				class="flex items-center gap-1 overflow-x-auto border-b border-base-150 scrollbar-none dark:border-base-800"
				role="tablist"
				aria-label="Workbook steps"
			>
				{#each TABS as t, i (t.id)}
					<button
						id="cop-tab-{t.id}"
						role="tab"
						aria-selected={tab === t.id}
						aria-controls="cop-panel"
						tabindex={tab === t.id ? 0 : -1}
						title={t.hint}
						class="-mb-px inline-flex min-w-fit items-center gap-1.5 border-b-2 px-3 py-2 text-sm transition {tab === t.id
							? 'border-base-900 font-medium text-base-900 dark:border-base-0 dark:text-base-0'
							: 'border-transparent text-base-500 hover:text-base-800 dark:hover:text-base-200'}"
						onclick={() => setTab(t.id)}
						onkeydown={(e) => onTabKey(e, i)}
					>
						<Icon name={t.icon} class="size-4" />{t.label}
					</button>
				{/each}
			</div>

			<div id="cop-panel" role="tabpanel" aria-labelledby="cop-tab-{tab}">
				{#key id}
					{#if tab === 'understanding'}
						<UnderstandingTab workbook={wb} onRefresh={refresh} onGoto={setTab} />
					{:else if tab === 'applicability'}
						<ApplicabilityTab workbook={wb} onRefresh={refresh} onOpenCell={openCell} />
					{:else if tab === 'run'}
						<RunTab workbook={wb} onRefresh={refresh} onGoto={setTab} />
					{:else if tab === 'results'}
						<ResultsTab workbook={wb} onRefresh={refresh} />
					{:else if tab === 'workbook'}
						<WorkbookTab workbook={wb} onRefresh={refresh} onOpenSpecCheck={() => setTab('spec')} />
					{:else if tab === 'spec'}
						<SpecCheckTab workbook={wb} onOpenCell={openCell} />
					{:else}
						<ExportTab workbook={wb} onRefresh={refresh} />
					{/if}
				{/key}
			</div>
		{/if}
	</div>
</div>
