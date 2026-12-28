<script lang="ts">
	// Evidence drawer (spec §10 "Evidence UI", §12): the answer for one cell with its validation checks,
	// calculation (formula + inputs) and every evidence item (document, revision, page, region, source text,
	// retrieval method) with a crop and a link to the page viewer with the box highlighted.
	// Approve / Correct (value + unit + note) / Reject (note). Esc closes; ←/→ (or k/j) move between rows.
	import { tick } from 'svelte';
	import {
		approveAnswer,
		copilotUnavailable,
		correctAnswer,
		getAnswer,
		rejectAnswer,
		type CopilotAnswer,
		type EvidenceItem
	} from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import AnswerTrace, { type TraceEvidence } from './AnswerTrace.svelte';
	import { SPEC_STATUS_DEFAULTS, specStatusStyles } from './answerTrace';
	import {
		BASIS_LABEL,
		RETRIEVAL_LABEL,
		ansCell,
		ansDescription,
		ansDimension,
		ansDimensionKind,
		ansItemCode,
		ansParents,
		ansRemarks,
		ansReqUnit,
		ansSheet,
		ansValue,
		answerStatus,
		btn,
		btnPrimary,
		confidenceTone,
		evidenceHref,
		evidenceThumb,
		fmtConfidence,
		fmtNum,
		input,
		validationChecks
	} from './util';

	let {
		row,
		position = '',
		onClose,
		onPrev,
		onNext,
		onChanged
	}: {
		/** The grid row; the drawer loads the full answer + evidence for it. */
		row: CopilotAnswer;
		position?: string;
		onClose: () => void;
		onPrev?: (() => void) | null;
		onNext?: (() => void) | null;
		onChanged: (a: CopilotAnswer) => void;
	} = $props();

	let full = $state<CopilotAnswer | null>(null);
	let loading = $state(true);
	let error = $state('');
	let busy = $state<'approve' | 'correct' | 'reject' | null>(null);
	let mode = $state<'view' | 'correct' | 'reject'>('view');
	let cValue = $state('');
	let cUnit = $state('');
	let cNote = $state('');
	let rNote = $state('');
	let failedImg = $state<Record<number, boolean>>({});
	let panel = $state<HTMLElement>();
	let seq = 0;

	const load = async (id: string) => {
		const mine = ++seq;
		loading = true;
		error = '';
		try {
			const a = await getAnswer(id);
			if (mine !== seq) return;
			// keep the grid row's requirement fields when the detail does not repeat them
			full = { ...row, ...a, requirement: a.requirement ?? row.requirement ?? null };
		} catch (e) {
			if (mine !== seq) return;
			full = { ...row };
			error = copilotUnavailable(e) ? 'Evidence details are not available on the server yet.' : (e as Error).message;
		} finally {
			if (mine === seq) loading = false;
		}
	};

	// only a different answer reloads (an updated copy of the same row after approve/correct does not)
	const rowId = $derived(row.id);
	$effect(() => {
		const id = rowId;
		mode = 'view';
		failedImg = {};
		load(id);
		tick().then(() => panel?.focus());
	});

	const a = $derived(full ?? row);
	const val = $derived(ansValue(a));
	const st = $derived(answerStatus(a.status));
	const checks = $derived(validationChecks(a.validation));
	const evidence = $derived<EvidenceItem[]>(a.evidence ?? []);
	const calc = $derived(a.calculation ?? null);
	const parents = $derived(ansParents(a));
	// the answer's own trace (validation.spec_status is the status at validation time; the Workbook tab shows the
	// live one): factors, sufficiency, query plan; evidence i was found by validation.evidence_query_ids[i]
	const specStyles = specStatusStyles(null);
	const traceEvidence = $derived.by((): TraceEvidence[] => {
		const byIndex = Array.isArray(a.validation?.evidence_query_ids) ? (a.validation!.evidence_query_ids as unknown[]) : [];
		return evidence.map((ev, i) => {
			const own = ev.extracted?.query_ids;
			const ids = new Set<string>([...(Array.isArray(own) ? own.map(String) : []), ...(Array.isArray(byIndex[i]) ? (byIndex[i] as unknown[]).map(String) : [])]);
			return { doc: ev.doc_number ?? null, page: ev.page_number ?? null, href: evidenceHref(ev, `${ansSheet(a)}!${ansCell(a)}`), queryIds: [...ids] };
		});
	});
	const traceStatus = $derived.by(() => {
		const s = a.validation?.spec_status;
		return typeof s === 'string' && s in SPEC_STATUS_DEFAULTS ? s : null;
	});
	const docLabel = (ev: EvidenceItem) => ev.doc_number || ev.title || ev.filename || 'Document';

	const startCorrect = () => {
		const v = ansValue(a);
		cValue = v?.value === null || v?.value === undefined ? '' : String(v.value);
		cUnit = String(v?.unit ?? ansReqUnit(a) ?? '');
		cNote = '';
		mode = 'correct';
	};

	const parseValue = (s: string): unknown => {
		const t = s.trim();
		if (t === '') return null;
		const n = Number(t.replace(/,/g, ''));
		return Number.isFinite(n) ? n : t;
	};

	const apply = async (verb: 'approve' | 'correct' | 'reject') => {
		busy = verb;
		try {
			let r: CopilotAnswer;
			if (verb === 'approve') r = await approveAnswer(a.id);
			else if (verb === 'correct') {
				const v = parseValue(cValue);
				if (v === null) {
					toast.info('Enter the corrected value.');
					busy = null;
					return;
				}
				r = await correctAnswer(a.id, { value: v, unit: cUnit.trim() || null, note: cNote.trim() });
			} else r = await rejectAnswer(a.id, rNote.trim());
			const fallbackStatus = verb === 'reject' ? 'rejected' : 'approved';
			const merged: CopilotAnswer = {
				...a,
				...(r && typeof r === 'object' ? r : {}),
				status: (r as CopilotAnswer | undefined)?.status ?? fallbackStatus,
				evidence: a.evidence,
				requirement: a.requirement
			};
			if (verb === 'correct' && !(r as CopilotAnswer | undefined)?.corrected_value)
				merged.corrected_value = { value: parseValue(cValue), unit: cUnit.trim() || null };
			full = merged;
			onChanged(merged);
			mode = 'view';
			rNote = '';
			toast.success(verb === 'approve' ? 'Approved' : verb === 'correct' ? 'Correction saved' : 'Rejected');
		} catch (e) {
			if (copilotUnavailable(e)) toast.error('Review actions are not available on the server yet.');
			else toast.error(`${verb[0].toUpperCase()}${verb.slice(1)}: ${(e as Error).message}`);
		} finally {
			busy = null;
		}
	};

	const onKey = (e: KeyboardEvent) => {
		const t = e.target as HTMLElement | null;
		const typing = !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT');
		if (e.key === 'Escape') {
			e.stopPropagation();
			if (mode !== 'view') mode = 'view';
			else onClose();
			return;
		}
		if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
		if ((e.key === 'ArrowLeft' || e.key === 'k') && onPrev) {
			e.preventDefault();
			onPrev();
		} else if ((e.key === 'ArrowRight' || e.key === 'j') && onNext) {
			e.preventDefault();
			onNext();
		}
	};

	const scrollToEvidence = (i: number | null | undefined) => {
		if (i === null || i === undefined) return;
		document.getElementById(`cop-ev-${i}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
	};
	const evIndexOf = (inp: { evidence_index?: number | null; evidence_id?: string | null }) => {
		if (typeof inp.evidence_index === 'number') return inp.evidence_index;
		if (inp.evidence_id) {
			const i = evidence.findIndex((e) => e.id === inp.evidence_id || e.ref_id === inp.evidence_id);
			return i >= 0 ? i : null;
		}
		return null;
	};
</script>

<div class="fixed inset-0 z-[90] bg-black/20 dark:bg-black/40" role="presentation" onpointerdown={onClose}></div>
<div
	bind:this={panel}
	tabindex="-1"
	class="fixed top-0 right-0 z-[95] flex h-dvh w-full max-w-[36rem] flex-col bg-base-0 shadow-2xl outline-none dark:bg-base-850"
	role="dialog"
	aria-modal="true"
	aria-label="Answer evidence for {ansSheet(a)}!{ansCell(a)}"
	onkeydown={onKey}
>
	<!-- header -->
	<div class="flex items-center gap-2 border-b border-base-100 px-4 py-3 dark:border-base-750">
		<div class="min-w-0 flex-1">
			<div class="flex items-center gap-2">
				<span class="font-mono text-sm font-medium">{ansSheet(a)}!{ansCell(a)}</span>
				<StatusBadge label={st.label} tone={st.tone} />
			</div>
			{#if position}<div class="text-xs text-base-500">{position}</div>{/if}
		</div>
		<button class="rounded-lg p-1.5 text-base-500 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-750" aria-label="Previous answer (←)" title="Previous (←)" disabled={!onPrev} onclick={() => onPrev?.()}><Icon name="chevron-up" /></button>
		<button class="rounded-lg p-1.5 text-base-500 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-750" aria-label="Next answer (→)" title="Next (→)" disabled={!onNext} onclick={() => onNext?.()}><Icon name="chevron-down" /></button>
		<button class="rounded-lg p-1.5 text-base-500 hover:bg-base-100 dark:hover:bg-base-750" aria-label="Close" onclick={onClose}><Icon name="x" /></button>
	</div>

	<div class="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4">
		<!-- requirement -->
		<div>
			{#if parents.length}
				<div class="mb-0.5 text-xs text-base-500">{parents.join(' › ')}</div>
			{/if}
			<div class="text-[15px] leading-snug font-medium">
				{#if ansItemCode(a)}<span class="mr-1 text-base-500">{ansItemCode(a)}</span>{/if}{ansDescription(a) || 'Requirement'}
			</div>
			<div class="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-base-500">
				{#if ansDimension(a)}<span>{ansDimensionKind(a) || 'Dimension'}: <span class="text-base-800 dark:text-base-200">{ansDimension(a)}</span></span>{/if}
				{#if ansReqUnit(a)}<span>Unit: <span class="text-base-800 dark:text-base-200">{ansReqUnit(a)}</span></span>{/if}
			</div>
			{#if ansRemarks(a)}
				<div class="mt-2 rounded-xl bg-amber-500/10 px-3 py-1.5 text-xs text-amber-800 dark:text-amber-200">Remark: {ansRemarks(a)}</div>
			{/if}
		</div>

		<!-- value -->
		<div class="rounded-2xl bg-base-50 p-4 dark:bg-base-900/60">
			<div class="text-xs text-base-500">Engineering answer{a.basis ? ` · ${BASIS_LABEL[a.basis] ?? a.basis}` : ''}</div>
			<div class="mt-1 flex items-baseline gap-2">
				{#if val && val.value !== null && val.value !== undefined && val.value !== ''}
					<span class="text-3xl font-semibold tabular-nums">{fmtNum(val.value)}</span>
					{#if val.unit}<span class="text-lg text-base-600 dark:text-base-300">{val.unit}</span>{/if}
				{:else}
					<span class="text-xl font-medium text-base-500">No value</span>
					<span class="text-xs text-base-400">(not found is never zero)</span>
				{/if}
				{#if a.confidence !== null && a.confidence !== undefined}
					<span class="ml-auto text-sm {confidenceTone(a.confidence)}" title="Confidence">{fmtConfidence(a.confidence)}</span>
				{/if}
			</div>
			{#if a.corrected_value && a.value}
				<div class="mt-1 text-xs text-base-500">Corrected by the reviewer; computed value was {fmtNum(a.value.value)} {a.value.unit ?? ''}</div>
			{/if}
			{#if a.review_note}<div class="mt-1 text-xs text-base-500">Note: {a.review_note}</div>{/if}
			{#if a.reasoning}<p class="mt-2 text-sm text-base-700 dark:text-base-300">{a.reasoning}</p>{/if}
		</div>

		{#if loading}
			<div class="py-6"><Spinner className="size-5" /></div>
		{/if}
		{#if error}
			<div class="rounded-2xl bg-base-100 px-3 py-2 text-sm text-base-600 dark:bg-base-800 dark:text-base-300">{error}</div>
		{/if}

		<!-- validation -->
		{#if checks.length}
			<section aria-labelledby="cop-val">
				<h3 id="cop-val" class="mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase">Validation</h3>
				<ul class="divide-y divide-base-100 rounded-2xl border border-base-200 dark:divide-base-750 dark:border-base-750">
					{#each checks as c (c.key)}
						<li class="flex items-start gap-2 px-3 py-1.5 text-sm">
							<span class="mt-0.5 shrink-0">
								{#if c.ok === true}<Icon name="check-circle" class="size-4 text-emerald-500" />
								{:else if c.ok === false}<Icon name="x-circle" class="size-4 text-red-500" />
								{:else}<Icon name="info" class="size-4 text-base-400" />{/if}
							</span>
							<span class="flex-1">{c.label}</span>
							<span class="max-w-[60%] text-right text-xs text-base-500">{c.detail || (c.ok === true ? 'Passed' : c.ok === false ? 'Failed' : '')}</span>
						</li>
					{/each}
				</ul>
			</section>
		{/if}

		<AnswerTrace
			idPrefix="cop"
			specStatus={traceStatus}
			styles={specStyles}
			applicability={(a.requirement?.attributes?._applicability as { action?: string; reason?: string; source?: string } | undefined) ?? null}
			validation={full ? (a.validation ?? null) : null}
			evidence={traceEvidence}
			onEvidence={scrollToEvidence}
		/>

		<!-- calculation -->
		{#if calc && (calc.formula || calc.inputs?.length)}
			<section aria-labelledby="cop-calc">
				<h3 id="cop-calc" class="mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase">Calculation</h3>
				{#if calc.formula}
					<code class="block rounded-xl bg-base-50 px-3 py-2 font-mono text-sm break-words dark:bg-base-900/60">{calc.formula}</code>
				{/if}
				{#if calc.inputs?.length}
					<table class="mt-2 w-full text-left text-sm">
						<thead class="text-xs text-base-500">
							<tr><th class="py-1 font-normal">Input</th><th class="py-1 text-right font-normal">Value</th><th class="py-1 pl-2 font-normal">Unit</th><th class="py-1 text-right font-normal">Evidence</th></tr>
						</thead>
						<tbody>
							{#each calc.inputs as inp, i (i)}
								{@const ei = evIndexOf(inp)}
								<tr class="border-t border-base-100 dark:border-base-750">
									<td class="py-1 text-base-500">{inp.label ?? `#${i + 1}`}</td>
									<td class="py-1 text-right tabular-nums">{fmtNum(inp.value)}</td>
									<td class="py-1 pl-2">{inp.unit ?? ''}</td>
									<td class="py-1 text-right">
										{#if ei !== null}
											<button class="rounded-md bg-base-100 px-1.5 text-xs hover:bg-base-150 dark:bg-base-800 dark:hover:bg-base-750" onclick={() => scrollToEvidence(ei)}>E{ei + 1}</button>
										{/if}
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				{/if}
			</section>
		{/if}

		<!-- evidence -->
		<section aria-labelledby="cop-ev">
			<h3 id="cop-ev" class="mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase">Evidence ({evidence.length})</h3>
			{#if !evidence.length && !loading}
				<div class="rounded-2xl border border-dashed border-base-300 px-3 py-4 text-center text-sm text-base-500 dark:border-base-700">No evidence recorded for this answer.</div>
			{/if}
			<div class="space-y-2">
				{#each evidence as ev, i (ev.id ?? `${ev.ref_id}-${i}`)}
					{@const img = evidenceThumb(ev)}
					{@const href = evidenceHref(ev, `${ansSheet(a)}!${ansCell(a)}`)}
					<div id="cop-ev-{i}" class="flex gap-3 rounded-2xl border p-2.5 text-xs {ev.role === 'conflict' ? 'border-red-500/30' : 'border-base-200 dark:border-base-750'}">
						{#if img && !failedImg[i]}
							{#snippet thumb()}
								<img
									src={img}
									alt="Evidence crop from {docLabel(ev)} page {ev.page_number ?? ''}"
									loading="lazy"
									class="h-24 w-28 rounded-lg border border-base-100 bg-white object-contain dark:border-base-800"
									onerror={() => (failedImg = { ...failedImg, [i]: true })}
								/>
							{/snippet}
							{#if href}
								<a {href} target="_blank" rel="noopener" class="shrink-0" title="Open the page with this box highlighted">{@render thumb()}</a>
							{:else}
								<span class="shrink-0">{@render thumb()}</span>
							{/if}
						{/if}
						<div class="min-w-0 flex-1 space-y-1">
							<div class="flex items-start gap-1.5">
								<span class="mt-px shrink-0 rounded-md bg-base-100 px-1.5 text-[10px] font-medium dark:bg-base-800">E{i + 1}</span>
								<span class="min-w-0 font-medium leading-snug">
									{docLabel(ev)}{#if ev.revision}<span class="font-normal text-base-500"> · Rev {ev.revision}</span>{/if}
								</span>
								{#if ev.role && ev.role !== 'support'}
									<span class="ml-auto shrink-0 rounded-full px-1.5 text-[10px] font-medium {ev.role === 'conflict' ? 'bg-red-500/15 text-red-700 dark:text-red-300' : 'bg-base-100 text-base-600 dark:bg-base-800 dark:text-base-300'}">{ev.role.replace(/_/g, ' ')}</span>
								{/if}
							</div>
							<div class="text-base-500">
								{[
									ev.page_number ? `Page ${ev.page_number}` : '',
									ev.region_id ? `Region ${ev.region_id.slice(0, 8)}` : '',
									ev.source_type?.replace(/_/g, ' ')
								]
									.filter(Boolean)
									.join(' · ')}
							</div>
							<div class="flex flex-wrap gap-1">
								{#if ev.retrieval_method}
									<span class="rounded-full bg-sky-500/15 px-1.5 text-[10px] font-medium text-sky-700 dark:text-sky-300">{RETRIEVAL_LABEL[ev.retrieval_method] ?? ev.retrieval_method}</span>
								{/if}
								{#if ev.score !== null && ev.score !== undefined}
									<span class="rounded-full bg-base-100 px-1.5 text-[10px] text-base-600 tabular-nums dark:bg-base-800 dark:text-base-300">score {ev.score.toFixed(2)}</span>
								{/if}
								{#if ev.graph_node_ids?.length || ev.graph_edge_ids?.length}
									<span class="rounded-full bg-base-100 px-1.5 text-[10px] text-base-600 dark:bg-base-800 dark:text-base-300" title={[...(ev.graph_node_ids ?? []), ...(ev.graph_edge_ids ?? [])].join('\n')}>graph {ev.graph_node_ids?.length ?? 0}n/{ev.graph_edge_ids?.length ?? 0}e</span>
								{/if}
							</div>
							{#if ev.extracted && (ev.extracted.value !== undefined || ev.extracted.unit)}
								<div class="text-base-800 dark:text-base-200">
									Extracted: <span class="font-medium tabular-nums">{fmtNum(ev.extracted.value)} {ev.extracted.unit ?? ''}</span>
									{#if ev.extracted.location}<span class="text-base-500"> · {fmtNum(ev.extracted.location)}</span>{/if}
								</div>
							{/if}
							{#if ev.source_text}
								<details>
									<summary class="line-clamp-3 cursor-pointer text-base-700 marker:text-base-400 dark:text-base-300">{ev.source_text}</summary>
									<div class="mt-1 whitespace-pre-wrap text-base-700 dark:text-base-300">{ev.source_text}</div>
								</details>
							{/if}
							{#if href}
								<div class="pt-0.5">
									<a
										class="inline-flex items-center gap-1 rounded-lg border border-base-200 px-2 py-0.5 hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-800"
										{href}
										target="_blank"
										rel="noopener"><Icon name="external" class="size-3" />Open page</a
									>
								</div>
							{/if}
						</div>
					</div>
				{/each}
			</div>
		</section>
	</div>

	<!-- actions -->
	<div class="border-t border-base-100 px-4 py-3 dark:border-base-750">
		{#if mode === 'correct'}
			<form
				class="space-y-2"
				onsubmit={(e) => {
					e.preventDefault();
					apply('correct');
				}}
			>
				<div class="flex gap-2">
					<label class="min-w-0 flex-1 space-y-1 text-xs text-base-500">
						<span>Corrected value</span>
						<!-- svelte-ignore a11y_autofocus -->
						<input class="{input} w-full" bind:value={cValue} inputmode="decimal" autofocus />
					</label>
					<label class="w-28 space-y-1 text-xs text-base-500">
						<span>Unit</span>
						<input class="{input} w-full" bind:value={cUnit} />
					</label>
				</div>
				<label class="block space-y-1 text-xs text-base-500">
					<span>Note (why)</span>
					<input class="{input} w-full" bind:value={cNote} placeholder="e.g. Count from schedule on page 42, not plan" />
				</label>
				<div class="flex justify-end gap-2">
					<button type="button" class={btn} onclick={() => (mode = 'view')}>Cancel</button>
					<button type="submit" class={btnPrimary} disabled={!!busy}>{#if busy === 'correct'}<Spinner className="size-3.5" />{/if}Save correction</button>
				</div>
			</form>
		{:else if mode === 'reject'}
			<form
				class="space-y-2"
				onsubmit={(e) => {
					e.preventDefault();
					apply('reject');
				}}
			>
				<label class="block space-y-1 text-xs text-base-500">
					<span>Reason for rejecting</span>
					<!-- svelte-ignore a11y_autofocus -->
					<input class="{input} w-full" bind:value={rNote} autofocus placeholder="e.g. Wrong location: evidence is for the pump house" />
				</label>
				<div class="flex justify-end gap-2">
					<button type="button" class={btn} onclick={() => (mode = 'view')}>Cancel</button>
					<button type="submit" class="{btn} border-red-500/40 text-red-600 dark:text-red-400" disabled={!!busy}>{#if busy === 'reject'}<Spinner className="size-3.5" />{/if}Reject</button>
				</div>
			</form>
		{:else}
			<div class="flex flex-wrap items-center gap-2">
				<button class={btnPrimary} disabled={!!busy || a.status === 'approved' || !val} title={!val ? 'Nothing to approve: correct it or reject it' : ''} onclick={() => apply('approve')}>
					{#if busy === 'approve'}<Spinner className="size-3.5" />{:else}<Icon name="check" class="size-4" />{/if}Approve
				</button>
				<button class={btn} disabled={!!busy} onclick={startCorrect}><Icon name="edit" class="size-4" />Correct</button>
				<button class="{btn} hover:!bg-red-500/10 hover:text-red-600 dark:hover:text-red-400" disabled={!!busy || a.status === 'rejected'} onclick={() => (mode = 'reject')}>
					<Icon name="x-circle" class="size-4" />Reject
				</button>
				<span class="ml-auto hidden text-xs text-base-400 sm:inline">← → to move · Esc to close</span>
			</div>
		{/if}
	</div>
</div>
