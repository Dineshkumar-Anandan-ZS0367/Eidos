<script lang="ts">
	// Export: the approved workbook (a copy of the original; only approved values, only into empty non-formula
	// target cells, plus an Evidence sheet), a status-coloured draft, and the evidence report. Both workbooks can
	// carry the "Spec check" sheet (the latest specification check, one row per workbook row).
	import { onMount } from 'svelte';
	import {
		answerCounts,
		copilotUnavailable,
		downloadEvidenceReport,
		exportWorkbook,
		getSpecCheck,
		type SpecCheckState,
		type WorkbookDetail
	} from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import { ANSWER_STATUS, RESULT_GROUPS, btn, btnPrimary, card } from './util';

	let { workbook, onRefresh }: { workbook: WorkbookDetail; onRefresh: () => void | Promise<void> } = $props();

	let approved = $state<number | null>(null);
	let total = $state<number | null>(null);
	let busy = $state<'approved' | 'draft' | 'report' | null>(null);
	let last = $state<{ kind: string; name: string; at: Date; spec: string | null } | null>(null);

	// spec check sheet: on by default when a check result exists; off (and disabled) otherwise
	let spec = $state<SpecCheckState | null>(null);
	let specLoaded = $state(false);
	let includeSpec = $state(true);
	const hasSpec = $derived(!!spec?.result);

	onMount(() => {
		getSpecCheck(workbook.id)
			.then((x) => (spec = x))
			.catch(() => {})
			.finally(() => (specLoaded = true));
	});

	onMount(async () => {
		try {
			const c = await answerCounts(workbook.id);
			approved = c.approved ?? 0;
			total = Object.values(c).reduce((x, y) => x + (Number(y) || 0), 0);
		} catch {
			/* counts are optional */
		}
	});

	const base = $derived(workbook.filename.replace(/\.(xlsx|xlsm)$/i, ''));

	const run = async (kind: 'approved' | 'draft' | 'report') => {
		busy = kind;
		try {
			let name: string;
			let sheet: string | null = null;
			if (kind === 'report') name = await downloadEvidenceReport(workbook.id, `${base}_evidence_report.html`);
			else {
				const r = await exportWorkbook(workbook.id, kind === 'approved', `${base}_${kind === 'approved' ? 'filled' : 'draft'}.xlsx`, {
					specCheck: hasSpec ? includeSpec : undefined
				});
				name = r.name;
				sheet = r.specCheckSheet;
			}
			last = { kind, name, at: new Date(), spec: sheet };
			toast.success(`Downloaded ${name}${sheet ? ` (with the “${sheet}” sheet)` : ''}`);
			if (kind === 'approved') onRefresh();
		} catch (e) {
			if (copilotUnavailable(e)) toast.error('Export is not available on the server yet.');
			else toast.error(`${kind === 'report' ? 'Evidence report' : 'Export'}: ${(e as Error).message}`);
		} finally {
			busy = null;
		}
	};
</script>

<div class="grid gap-4 pt-3 lg:grid-cols-3">
	<div class="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-2xl bg-base-50 px-4 py-2.5 text-sm lg:col-span-3 dark:bg-base-850">
		<label class="inline-flex items-center gap-2 {hasSpec ? '' : 'opacity-60'}">
			<input
				type="checkbox"
				class="size-4 accent-base-900 dark:accent-base-0"
				checked={hasSpec && includeSpec}
				disabled={!hasSpec || !!busy}
				onchange={(e) => (includeSpec = e.currentTarget.checked)}
				aria-describedby="cop-exp-spec-hint"
			/>
			Include Spec check sheet
		</label>
		<span id="cop-exp-spec-hint" class="text-xs text-base-500">
			{#if !specLoaded}Checking for a spec check result…{:else if hasSpec}Added to the approved workbook and the draft: one row per workbook row with status, finding and spec page{spec?.result?.summary.checked_at ? ` (check of ${new Date(spec.result.summary.checked_at).toLocaleString()})` : ''}.{:else}No spec check result yet: run it in the Spec check tab to add the sheet.{/if}
		</span>
	</div>

	<section class="{card} flex flex-col" aria-labelledby="cop-exp-approved">
		<div class="mb-2 flex size-10 items-center justify-center rounded-xl bg-emerald-600 text-white"><Icon name="grid" class="size-5" /></div>
		<h2 id="cop-exp-approved" class="text-[15px] font-semibold">Approved workbook</h2>
		<p class="mt-1 flex-1 text-sm text-base-500">
			A copy of the original with only approved values written into empty, non-formula target cells. Formulas, styles,
			merges and existing values are kept; an Evidence sheet and cell comments carry the references. The Traceability
			sheet (added by default) lists every Copilot cell with its sources, Answer status and Confidence
			factors.
		</p>
		<div class="mt-3 text-xs text-base-500 tabular-nums">
			{#if approved !== null}{approved.toLocaleString()} approved{total !== null ? ` of ${total.toLocaleString()} answers` : ''}{/if}
		</div>
		{#if approved === 0}
			<div class="mt-2 rounded-xl bg-amber-500/10 px-3 py-1.5 text-xs text-amber-700 dark:text-amber-300">Nothing approved yet: the file would equal the original.</div>
		{/if}
		<button class="{btnPrimary} mt-3 justify-center" disabled={!!busy} onclick={() => run('approved')}>
			{#if busy === 'approved'}<Spinner className="size-3.5" />{:else}<Icon name="upload" class="size-4 rotate-180" />{/if}Download approved workbook
		</button>
	</section>

	<section class="{card} flex flex-col" aria-labelledby="cop-exp-draft">
		<div class="mb-2 flex size-10 items-center justify-center rounded-xl bg-amber-500 text-white"><Icon name="edit" class="size-5" /></div>
		<h2 id="cop-exp-draft" class="text-[15px] font-semibold">Draft for review</h2>
		<p class="mt-1 flex-1 text-sm text-base-500">Every answer, approved or not, with cells coloured by status. For review only; do not issue.</p>
		<ul class="mt-3 grid grid-cols-2 gap-1 text-xs text-base-600 dark:text-base-300">
			{#each RESULT_GROUPS as g (g.status)}
				<li class="flex items-center gap-1.5"><span class="size-2.5 rounded-sm {ANSWER_STATUS[g.status].dot}"></span>{g.label}</li>
			{/each}
		</ul>
		<button class="{btn} mt-3 justify-center" disabled={!!busy} onclick={() => run('draft')}>
			{#if busy === 'draft'}<Spinner className="size-3.5" />{:else}<Icon name="upload" class="size-4 rotate-180" />{/if}Download draft
		</button>
	</section>

	<section class="{card} flex flex-col" aria-labelledby="cop-exp-report">
		<div class="mb-2 flex size-10 items-center justify-center rounded-xl bg-sky-500 text-white"><Icon name="document" class="size-5" /></div>
		<h2 id="cop-exp-report" class="text-[15px] font-semibold">Evidence report</h2>
		<p class="mt-1 flex-1 text-sm text-base-500">
			Cell by cell: value, status, basis, validation, reviewer decision and every source (document, revision, page,
			region, source text, retrieval method).
		</p>
		<button class="{btn} mt-3 justify-center" disabled={!!busy} onclick={() => run('report')}>
			{#if busy === 'report'}<Spinner className="size-3.5" />{:else}<Icon name="external" class="size-4" />{/if}Open evidence report
		</button>
	</section>

	{#if last}
		<div class="text-xs text-base-500 lg:col-span-3">Last download: {last.name}{last.spec ? ` · with “${last.spec}” sheet` : ''} · {last.at.toLocaleTimeString()}</div>
	{/if}
</div>
