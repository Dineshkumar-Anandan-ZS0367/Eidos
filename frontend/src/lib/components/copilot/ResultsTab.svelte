<script lang="ts">
	// HITL #2 (spec §12): answers grouped by status (supported, calculated, needs review, conflict, not found,
	// approved, rejected) in a paged grid; a row opens the evidence drawer; bulk-approve a whole group. Above the
	// groups: the cells per spec answer status (ANSWERED, NEEDS_MORE_EVIDENCE ...; viewer sheets by_spec_status).
	import { onMount } from 'svelte';
	import {
		answerCounts,
		approveAnswersBulk,
		copilotUnavailable,
		listAnswers,
		listViewerSheets,
		type CopilotAnswer,
		type ViewerSheet,
		type WorkbookDetail
	} from '$lib/api';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import EvidenceDrawer from './EvidenceDrawer.svelte';
	import Unavailable from './Unavailable.svelte';
	import { SPEC_STATUS_ORDER, specStatusLabel, specStatusStyles } from './answerTrace';
	import { configCss } from './viewerUtil';
	import {
		BASIS_LABEL,
		RESULT_GROUPS,
		ansCell,
		ansDescription,
		ansDimension,
		ansItemCode,
		ansParents,
		ansReqUnit,
		ansSheet,
		ansValue,
		answerStatus,
		btn,
		confidenceTone,
		fmtConfidence,
		fmtNum,
		input
	} from './util';

	let { workbook, onRefresh }: { workbook: WorkbookDetail; onRefresh: () => void | Promise<void> } = $props();

	const LIMIT = 100;
	let group = $state('');
	let sheet = $state('');
	let q = $state('');
	let offset = $state(0);
	let rows = $state<CopilotAnswer[]>([]);
	let total = $state<number | null>(null);
	let counts = $state<Record<string, number | null>>({});
	let loading = $state(false);
	let error = $state('');
	let unavailable = $state(false);
	let openIndex = $state<number | null>(null);
	let bulkBusy = $state(false);
	let seq = 0;

	// spec answer status per sheet (the viewer's sheet list); optional: hidden when the endpoint is missing
	let viewerSheets = $state<ViewerSheet[] | null>(null);
	const loadSpecCounts = () =>
		listViewerSheets(workbook.id)
			.then((x) => (viewerSheets = x))
			.catch(() => {});
	const answerStyles = specStatusStyles(null);
	const specCounts = $derived.by(() => {
		const out: Record<string, number> = {};
		for (const s of viewerSheets ?? []) {
			if (sheet && s.name !== sheet) continue;
			for (const [k, n] of Object.entries(s.by_spec_status ?? {})) out[k] = (out[k] ?? 0) + (Number(n) || 0);
		}
		return out;
	});
	const specTotal = $derived(Object.values(specCounts).reduce((a, b) => a + b, 0));
	const specKeys = $derived([...SPEC_STATUS_ORDER, ...Object.keys(specCounts).filter((k) => !SPEC_STATUS_ORDER.includes(k))]);

	const loadCounts = async () => {
		loadSpecCounts();
		const fromDetail = sheet ? null : (workbook.answers?.by_status ?? workbook.answer_counts ?? null);
		try {
			counts = fromDetail && Object.keys(fromDetail).length && !Object.keys(counts).length
				? { ...fromDetail }
				: await answerCounts(workbook.id, sheet || undefined);
			unavailable = false;
		} catch (e) {
			if (copilotUnavailable(e)) unavailable = true;
		}
	};

	const loadRows = async () => {
		if (!group) return;
		const mine = ++seq;
		loading = true;
		try {
			const r = await listAnswers(workbook.id, { status: group, sheet: sheet || undefined, offset, limit: LIMIT });
			if (mine !== seq) return;
			rows = r.items;
			total = r.total;
			error = '';
			unavailable = false;
		} catch (e) {
			if (mine !== seq) return;
			rows = [];
			if (copilotUnavailable(e)) unavailable = true;
			else error = (e as Error).message;
		} finally {
			if (mine === seq) loading = false;
		}
	};

	onMount(async () => {
		await loadCounts();
		if (!group) {
			const firstOpen = RESULT_GROUPS.slice(0, 5).find((g) => (counts[g.status] ?? 0) > 0);
			group = firstOpen?.status ?? 'supported';
		}
	});

	$effect(() => {
		void [group, sheet, offset];
		openIndex = null;
		loadRows();
	});

	const pick = (s: string) => {
		group = s;
		offset = 0;
	};

	const shown = $derived(
		!q.trim()
			? rows
			: rows.filter((a) =>
					`${ansCell(a)} ${ansItemCode(a)} ${ansDescription(a)} ${ansDimension(a)} ${ansParents(a).join(' ')}`
						.toLowerCase()
						.includes(q.trim().toLowerCase())
				)
	);

	const onChanged = (a: CopilotAnswer) => {
		rows = rows.map((r) => (r.id === a.id ? { ...r, ...a } : r));
		loadCounts();
	};

	const bulk = async () => {
		const label = RESULT_GROUPS.find((g) => g.status === group)?.label ?? group;
		const n = counts[group];
		const ok = await confirmAction({
			title: `Approve all “${label}” answers?`,
			message: `${n ?? 'All'} answer${n === 1 ? '' : 's'} in this group${sheet ? ` (all sheets, not only “${sheet}”)` : ''} will be approved and become eligible for the export. You can still reject or correct each one later.`,
			confirmLabel: 'Approve all',
			danger: false
		});
		if (!ok) return;
		bulkBusy = true;
		try {
			const r = await approveAnswersBulk(workbook.id, group);
			const done = r?.approved ?? r?.count;
			toast.success(`Approved ${done ?? ''} answer${done === 1 ? '' : 's'}`.replace('  ', ' '));
			await Promise.all([loadCounts(), loadRows()]);
			onRefresh();
		} catch (e) {
			if (copilotUnavailable(e)) toast.error('Bulk approval is not available on the server yet.');
			else toast.error(`Bulk approve: ${(e as Error).message}`);
		} finally {
			bulkBusy = false;
		}
	};

	const sheetNames = $derived((workbook.sheets ?? []).map((s) => s.name));
	const openRow = $derived(openIndex !== null ? (shown[openIndex] ?? null) : null);
	const canBulk = $derived(group !== 'approved' && group !== 'rejected' && group !== 'not_found' && (counts[group] ?? rows.length) > 0);
	// the list endpoint may not return a total: fall back to the group count
	const groupTotal = $derived(total ?? counts[group] ?? null);
	const pageText = $derived(
		rows.length ? `${offset + 1}–${offset + rows.length}${groupTotal !== null ? ` of ${groupTotal.toLocaleString()}` : ''}` : '0'
	);
</script>

<div class="space-y-3 pt-3">
	{#if unavailable}
		<Unavailable
			title="Results are not available yet"
			message="The answers endpoint of the BOQ Copilot is not enabled on this server yet. Once a run has finished, the answers appear here grouped by status."
			icon="check-circle"
		/>
	{:else}
		<!-- spec answer status -->
		{#if specTotal > 0}
			<section class="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-2xl bg-base-50 px-3 py-2 text-xs dark:bg-base-850" aria-label="Copilot cells by answer status">
				<span class="font-medium text-base-600 dark:text-base-300" title="The spec answer status of each Copilot cell{sheet ? ` on “${sheet}”` : ''}, computed live from its answer and requirement. Colour the Workbook tab by “Answer status” to see where they are.">Answer status</span>
				{#each specKeys as k (k)}
					{#if specCounts[k]}
						<span class="inline-flex items-center gap-1.5">
							<span class="rounded-full px-2 py-px font-medium" style={configCss(answerStyles[k], 'swatch')}>{specStatusLabel(answerStyles, k)}</span>
							<span class="text-base-600 tabular-nums dark:text-base-300">{specCounts[k].toLocaleString()}</span>
						</span>
					{/if}
				{/each}
				<span class="ml-auto text-base-400 tabular-nums">{specTotal.toLocaleString()} cells</span>
			</section>
		{/if}

		<!-- groups -->
		<div class="flex flex-wrap items-center gap-2">
			<div class="flex flex-wrap gap-1" role="tablist" aria-label="Answer groups">
				{#each RESULT_GROUPS as g (g.status)}
					{@const info = answerStatus(g.status)}
					<button
						role="tab"
						aria-selected={group === g.status}
						class="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-sm transition {group === g.status
							? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
							: 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'}"
						onclick={() => pick(g.status)}
					>
						<span class="size-2 rounded-full {info.dot}"></span>{g.label}
						{#if counts[g.status] !== null && counts[g.status] !== undefined}<span class="opacity-60 tabular-nums">{counts[g.status]}</span>{/if}
					</button>
				{/each}
			</div>
		</div>

		<!-- toolbar -->
		<div class="flex flex-wrap items-center gap-2">
			<select class="{input} text-sm" bind:value={sheet} aria-label="Sheet" onchange={() => { offset = 0; loadCounts(); }}>
				<option value="">All sheets</option>
				{#each sheetNames as s (s)}<option value={s}>{s}</option>{/each}
			</select>
			<div class="flex w-full items-center gap-2 rounded-full border border-base-200 px-3 py-1.5 sm:w-72 dark:border-base-750">
				<Icon name="search" class="size-4 text-base-400" />
				<input bind:value={q} class="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-base-400" placeholder="Filter this page (cell, item, text)" aria-label="Filter answers on this page" />
			</div>
			<div class="ml-auto flex items-center gap-2">
				{#if loading}<Spinner className="size-3.5" />{/if}
				<button class={btn} disabled={bulkBusy || !canBulk} onclick={bulk} title="Approve every answer with this status">
					{#if bulkBusy}<Spinner className="size-3.5" />{:else}<Icon name="check" class="size-4" />{/if}Approve all in group
				</button>
			</div>
		</div>

		{#if error}
			<div class="rounded-2xl bg-red-500/10 px-4 py-2.5 text-sm text-red-700 dark:text-red-300">{error}</div>
		{/if}

		<!-- grid -->
		<div class="overflow-x-auto rounded-2xl border border-base-200 dark:border-base-800">
			<table class="w-full min-w-[68rem] text-left text-sm">
				<thead class="sticky top-0 bg-base-50 text-xs text-base-500 dark:bg-base-850">
					<tr>
						<th class="px-3 py-2 font-normal">Sheet</th>
						<th class="px-2 py-2 font-normal">Cell</th>
						<th class="px-2 py-2 font-normal">Item</th>
						<th class="px-2 py-2 font-normal">Description</th>
						<th class="px-2 py-2 font-normal">Dimension</th>
						<th class="px-2 py-2 font-normal">Unit</th>
						<th class="px-2 py-2 text-right font-normal">Value</th>
						<th class="px-2 py-2 font-normal">Basis</th>
						<th class="px-2 py-2 text-right font-normal">Conf.</th>
						<th class="px-2 py-2 font-normal">Status</th>
					</tr>
				</thead>
				<tbody>
					{#each shown as a, i (a.id)}
						{@const v = ansValue(a)}
						{@const st = answerStatus(a.status)}
						{@const parents = ansParents(a)}
						<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
						<tr
							class="cursor-pointer border-t border-base-100 align-top transition hover:bg-base-50 dark:border-base-850 dark:hover:bg-base-850/60 {openIndex === i
								? 'bg-sky-500/[0.06]'
								: ''}"
							onclick={() => (openIndex = i)}
						>
							<td class="max-w-[9rem] truncate px-3 py-2 text-xs text-base-600 dark:text-base-300" title={ansSheet(a)}>{ansSheet(a)}</td>
							<td class="px-2 py-2 font-mono text-xs whitespace-nowrap">
								<button class="rounded hover:underline focus-visible:outline-2" aria-label="Open evidence for {ansSheet(a)}!{ansCell(a)}" onclick={(e) => { e.stopPropagation(); openIndex = i; }}>{ansCell(a) || '–'}</button>
							</td>
							<td class="px-2 py-2 text-xs whitespace-nowrap">{ansItemCode(a)}</td>
							<td class="max-w-[26rem] px-2 py-2">
								<div class="line-clamp-2" title={[...parents, ansDescription(a)].join(' › ')}>{ansDescription(a)}</div>
								{#if parents.length}<div class="truncate text-xs text-base-500" title={parents.join(' › ')}>{parents.join(' › ')}</div>{/if}
							</td>
							<td class="max-w-[10rem] truncate px-2 py-2 text-xs" title={ansDimension(a)}>{ansDimension(a)}</td>
							<td class="px-2 py-2 text-xs whitespace-nowrap">{v?.unit ?? ansReqUnit(a)}</td>
							<td class="px-2 py-2 text-right font-medium whitespace-nowrap tabular-nums">
								{#if v && v.value !== null && v.value !== undefined && v.value !== ''}
									{fmtNum(v.value)}{#if a.corrected_value}<span class="ml-0.5 text-[10px] text-sky-600" title="Corrected by the reviewer">✎</span>{/if}
								{:else}<span class="font-normal text-base-400">–</span>{/if}
							</td>
							<td class="px-2 py-2 text-xs whitespace-nowrap text-base-500">{a.basis ? (BASIS_LABEL[a.basis] ?? a.basis) : ''}</td>
							<td class="px-2 py-2 text-right text-xs tabular-nums {confidenceTone(a.confidence)}">{fmtConfidence(a.confidence)}</td>
							<td class="px-2 py-2"><StatusBadge label={st.label} tone={st.tone} /></td>
						</tr>
					{:else}
						<tr>
							<td colspan="10" class="px-3 py-10 text-center text-sm text-base-500">
								{#if loading}Loading…{:else if q.trim()}No answers on this page match.{:else}No answers in this group{sheet ? ` for “${sheet}”` : ''}.{/if}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
		<div class="flex items-center justify-end gap-2 text-xs text-base-500">
			<span class="tabular-nums">{pageText}</span>
			<button class="rounded-lg p-1 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850" aria-label="Previous page" disabled={offset === 0 || loading} onclick={() => (offset = Math.max(0, offset - LIMIT))}><Icon name="chevron-left" /></button>
			<button
				class="rounded-lg p-1 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850"
				aria-label="Next page"
				disabled={loading || rows.length < LIMIT || (groupTotal !== null && offset + LIMIT >= groupTotal)}
				onclick={() => (offset += LIMIT)}><Icon name="chevron-right" /></button
			>
		</div>
	{/if}
</div>

{#if openRow && openIndex !== null}
	{@const idx = openIndex}
	<EvidenceDrawer
		row={openRow}
		position="{idx + 1} of {shown.length} on this page"
		onClose={() => (openIndex = null)}
		onPrev={idx > 0 ? () => (openIndex = idx - 1) : null}
		onNext={idx < shown.length - 1 ? () => (openIndex = idx + 1) : null}
		{onChanged}
	/>
{/if}
