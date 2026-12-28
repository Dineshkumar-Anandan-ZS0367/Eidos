<script lang="ts">
	// Cell diagnosis (docs/COPILOT_VIEWER_CONTRACTS.md): why a Copilot cell holds its value. Value, evidence
	// (crop + "Open page"), rejected evidence, calculation with inputs linked to their evidence, validation
	// checks, and the review: the decisions the ruleset allows for the status, edit (value + unit + comment),
	// flag / reject with a comment, the history and the dependents (click to jump). 404 = not filled by Copilot.
	// Patterns follow EvidenceDrawer.
	import { tick, type Snippet } from 'svelte';
	import {
		EidosApiError,
		copilotUnavailable,
		getAnswer,
		getCellDiagnosis,
		getCensusSpec,
		putCensusSpec,
		type CensusSpecState,
		reviewCell,
		type CellDiagnosis,
		type DiagCellInfo,
		type DiagEvidence,
		type EvidenceItem,
		type ViewerConfig
	} from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import AnswerTrace, { type TraceEvidence } from './AnswerTrace.svelte';
	import { specStatusStyles } from './answerTrace';
	import { RETRIEVAL_LABEL, btn, btnPrimary, confidenceTone, evidenceHref, evidenceThumb, fmtConfidence, input } from './util';
	import {
		configCss,
		decisionLabel,
		fillMethodLabel,
		fmtValue,
		fmtWhen,
		humanize,
		parseTypedValue,
		statusLabel,
		statusStyle
	} from './viewerUtil';

	let {
		workbookId,
		sheet,
		address,
		config,
		onClose,
		onJump,
		onDecided,
		extra
	}: {
		workbookId: string;
		sheet: string;
		address: string;
		config: ViewerConfig | null;
		onClose: () => void;
		/** Select another cell (a dependent), switching sheet when needed. */
		onJump: (sheet: string, cell: string) => void;
		/** After a review decision: the new diagnosis (the grid refreshes its overlay). */
		onDecided: (d: CellDiagnosis, decision: string) => void;
		/** Shown above the diagnosis (e.g. the spec check card of the selected row). */
		extra?: Snippet;
	} = $props();

	type State =
		| { kind: 'loading' }
		| { kind: 'filled'; d: CellDiagnosis }
		| { kind: 'not_filled'; cell: DiagCellInfo | null; original: unknown }
		| { kind: 'unavailable' }
		| { kind: 'error'; message: string };

	let st = $state<State>({ kind: 'loading' });
	let mode = $state<'view' | 'edit' | 'comment'>('view');
	let pending = $state(''); // decision being entered in 'comment' mode
	let busy = $state('');
	let eValue = $state('');
	let eUnit = $state('');
	let comment = $state('');
	let formError = $state('');
	let failedImg = $state<Record<string, boolean>>({});
	let flash = $state<number | null>(null);
	let heading = $state<HTMLElement>();
	let seq = 0;

	const load = async (sh: string, addr: string, quiet = false) => {
		const mine = ++seq;
		if (!quiet) st = { kind: 'loading' };
		const ctrl = new AbortController();
		aborter?.abort();
		aborter = ctrl;
		try {
			const r = await getCellDiagnosis(workbookId, sh, addr, ctrl.signal);
			if (mine !== seq) return;
			st = r.kind === 'filled' ? { kind: 'filled', d: r.diagnosis } : { kind: 'not_filled', cell: r.cell, original: r.original_cell_value };
		} catch (e) {
			if (mine !== seq || ctrl.signal.aborted) return;
			st = copilotUnavailable(e) ? { kind: 'unavailable' } : { kind: 'error', message: (e as Error).message };
		}
	};
	let aborter: AbortController | null = null;

	// a short debounce so arrowing through the grid does not fire a request per cell
	$effect(() => {
		const sh = sheet;
		const addr = address;
		mode = 'view';
		formError = '';
		failedImg = {};
		flash = null;
		st = { kind: 'loading' };
		const t = setTimeout(() => load(sh, addr), 120);
		return () => {
			clearTimeout(t);
			aborter?.abort();
		};
	});

	// ----------------------------------------------------------------------------------- count definition lock
	// A tag-count row's definition comes from the census model and can change with a new prompt version; the
	// engineer can lock the reviewed one (used as-is in every later run) or unlock it.
	let defState = $state<CensusSpecState | null>(null);
	let defText = $state('');
	let defNote = $state('');
	let defLoading = $state(false);
	let defBusy = $state(false);
	let defError = $state('');
	const defView = (s: Record<string, unknown> | null | undefined) => {
		if (!s) return {};
		const keep = ['countable', 'devices', 'variables', 'codes', 'differential', 'context_all', 'context_any', 'context_none', 'reason'];
		return Object.fromEntries(Object.entries(s).filter(([k]) => keep.includes(k)));
	};
	const loadDef = async (requirementId: string) => {
		if (defLoading || defState?.requirement_id === requirementId) return;
		defLoading = true;
		defError = '';
		try {
			defState = await getCensusSpec(requirementId);
			defText = JSON.stringify(defView((defState.lock?.spec ?? defState.current) as Record<string, unknown> | null), null, 2);
		} catch (e) {
			defError = copilotUnavailable(e) ? 'Count definitions are not available on this server.' : (e as Error).message;
		} finally {
			defLoading = false;
		}
	};
	const saveDef = async (requirementId: string, lock: boolean) => {
		defBusy = true;
		defError = '';
		try {
			const spec = lock ? JSON.parse(defText) : null;
			await putCensusSpec(requirementId, spec, defNote);
			defState = null;
			await loadDef(requirementId);
			toast.success(lock ? 'Definition locked: it applies when the row is answered again.' : 'Lock removed.');
		} catch (e) {
			defError = e instanceof SyntaxError ? 'The definition is not valid JSON.' : (e as Error).message;
		} finally {
			defBusy = false;
		}
	};

	// ----------------------------------------------------------------------------------- answer trace
	// The diagnosis carries the status view; the query plan (validation.orchestration), the full sufficiency
	// (follow-ups, round) and the evidence -> query ids live on the answer: one extra request per answer.
	let trace = $state<{ answerId: string; validation: Record<string, unknown> | null; qids: Record<string, string[]> } | null>(null);
	let traceLoading = $state(false);
	let traceError = $state('');
	let traceSeq = 0;
	const loadTrace = async (answerId: string) => {
		const mine = ++traceSeq;
		traceLoading = true;
		traceError = '';
		try {
			const a = await getAnswer(answerId);
			if (mine !== traceSeq) return;
			const v = (a.validation ?? null) as Record<string, unknown> | null;
			const byIndex = Array.isArray(v?.evidence_query_ids) ? (v!.evidence_query_ids as unknown[]) : [];
			const qids: Record<string, string[]> = {};
			(a.evidence ?? []).forEach((e, i) => {
				const ids = byIndex[i];
				if (e.id && Array.isArray(ids)) qids[String(e.id)] = ids.map(String);
			});
			trace = { answerId, validation: v, qids };
		} catch (e) {
			if (mine !== traceSeq) return;
			trace = { answerId, validation: null, qids: {} };
			traceError = copilotUnavailable(e) ? 'The query plan is not available on this server.' : `Query plan: ${(e as Error).message}`;
		} finally {
			if (mine === traceSeq) traceLoading = false;
		}
	};
	const answerId = $derived(st.kind === 'filled' ? (st.d.answer_id ?? null) : null);
	$effect(() => {
		const aid = answerId;
		if (!aid) {
			traceSeq++;
			trace = null;
			traceLoading = false;
			traceError = '';
			return;
		}
		if (trace?.answerId !== aid) loadTrace(aid);
	});
	const specStyles = $derived(specStatusStyles(config));

	export function focus() {
		tick().then(() => heading?.focus());
	}

	const d = $derived(st.kind === 'filled' ? st.d : null);
	const cellInfo = $derived(st.kind === 'filled' ? st.d.cell : st.kind === 'not_filled' ? st.cell : null);
	const parents = $derived.by(() => {
		const p = cellInfo?.parent_context;
		return Array.isArray(p) ? p.filter(Boolean).map(String) : p ? [String(p)] : [];
	});
	const dimension = $derived.by(() => {
		const x = cellInfo?.dimension;
		if (!x) return '';
		if (typeof x === 'object') {
			const o = x as Record<string, unknown>;
			return [o.kind, o.label].filter(Boolean).map(String).join(': ');
		}
		return String(x);
	});

	const hasValue = (v: CellDiagnosis['value']) => !!v && v.value !== null && v.value !== undefined && v.value !== '';

	// ----------------------------------------------------------------------------------- evidence
	const pageIdOf = (u: string | null | undefined) => (u ? (/\/api\/pages\/([^/?#]+)/.exec(u)?.[1] ?? null) : null);
	const toItem = (ev: DiagEvidence): EvidenceItem => ({
		id: ev.evidence_id ?? null,
		document_version_id: ev.document?.version_id ?? null,
		page_id: pageIdOf(ev.page_url) ?? pageIdOf(ev.crop_url),
		page_number: ev.page_number ?? ev.locator?.page_number ?? null,
		region_id: ev.region_id ?? null,
		bbox: ev.bbox ?? null,
		crop_url: ev.crop_url ?? null,
		image_url: ev.page_url ?? null,
		source_type: ev.source_type ?? null,
		source_text: ev.excerpt ?? null,
		doc_number: ev.document?.doc_number ?? null,
		filename: ev.document?.filename ?? null,
		title: ev.document?.title ?? null
	});
	const docName = (ev: DiagEvidence) => ev.document?.filename || ev.document?.title || ev.document?.doc_number || 'Document';
	const where = (ev: DiagEvidence) => {
		const sh = ev.locator?.sheet ?? ev.sheet;
		const row = ev.locator?.row ?? ev.row;
		if (sh || row) return [sh ? `Sheet ${sh}` : '', row ? `row ${row}` : ''].filter(Boolean).join(' · ');
		const pn = ev.page_number ?? ev.locator?.page_number;
		const pl = ev.printed_label ?? ev.locator?.printed_label;
		return [pn ? `Page ${pn}` : '', pl && String(pl) !== String(pn) ? `printed “${pl}”` : ''].filter(Boolean).join(' · ');
	};
	const reasons = (ev: DiagEvidence): string[] => {
		const r = ev.rejection_reasons;
		return Array.isArray(r) ? r.map(String) : r ? [String(r)] : [];
	};

	const traceEvidence = $derived.by((): TraceEvidence[] =>
		(d?.evidence ?? []).map((ev) => {
			const own = ev.extracted?.query_ids;
			const ids = new Set<string>([...(Array.isArray(own) ? own.map(String) : []), ...((ev.evidence_id && trace?.qids[ev.evidence_id]) || [])]);
			return {
				doc: ev.document?.doc_number ?? null,
				page: ev.page_number ?? ev.locator?.page_number ?? null,
				href: evidenceHref(toItem(ev), `${sheet}!${address}`),
				queryIds: [...ids]
			};
		})
	);

	const evIndex = (id: string | null | undefined) => (id && d ? d.evidence.findIndex((e) => e.evidence_id === id) : -1);
	const goEvidence = (i: number) => {
		const el = document.getElementById(`dx-ev-${i}`);
		if (!el) return;
		el.scrollIntoView({ behavior: 'smooth', block: 'center' });
		el.focus({ preventScroll: true });
		flash = i;
		setTimeout(() => {
			if (flash === i) flash = null;
		}, 1400);
	};

	// ----------------------------------------------------------------------------------- validation
	const checkLabel = (k: string) => {
		const labels = (config?.['check_labels'] ?? null) as Record<string, string> | null;
		return labels?.[k] || humanize(k.replace(/_check$/, ''));
	};
	const checks = $derived(Object.entries(d?.validation?.checks ?? {}).map(([k, v]) => ({ k, v: String(v ?? 'not_applicable') })));
	const issues = $derived(
		(d?.validation?.issues ?? []).map((x) =>
			typeof x === 'string' ? x : x && typeof x === 'object' ? String((x as Record<string, unknown>).message ?? (x as Record<string, unknown>).detail ?? JSON.stringify(x)) : String(x)
		)
	);

	// ----------------------------------------------------------------------------------- review
	const DECISION_ICON: Record<string, 'check' | 'edit' | 'alert' | 'x-circle'> = { approve: 'check', edit: 'edit', flag: 'alert', reject: 'x-circle' };

	const start = (decision: string) => {
		formError = '';
		comment = '';
		if (decision === 'edit' && d) {
			eValue = hasValue(d.value) ? String(d.value!.value) : '';
			eUnit = String(d.value?.unit ?? d.cell.unit_expected ?? '');
			mode = 'edit';
		} else if (decision === 'approve') {
			submit('approve');
		} else {
			pending = decision;
			mode = 'comment';
		}
	};

	const submit = async (decision: string) => {
		if (!d) return;
		formError = '';
		const body: { decision: string; value?: unknown; unit?: string | null; comment?: string | null } = { decision };
		if (decision === 'edit') {
			const v = parseTypedValue(eValue);
			if (v === null) {
				formError = 'Enter the corrected value (a blank is never saved as 0).';
				return;
			}
			body.value = v;
			body.unit = eUnit.trim() || null;
		}
		if (decision === 'flag' && !comment.trim()) {
			formError = 'Say what needs checking.';
			return;
		}
		if (comment.trim()) body.comment = comment.trim();
		busy = decision;
		try {
			const nd = await reviewCell(workbookId, sheet, address, body);
			st = { kind: 'filled', d: { ...nd, cell: { ...d.cell, ...nd.cell } } };
			mode = 'view';
			comment = '';
			onDecided(nd, decision);
			const flagged = nd.dependents.filter((x) => x.needs_recheck).length;
			toast.success(`${decisionLabel(config, decision)}: ${sheet}!${address}`);
			if (decision === 'edit' && flagged) toast.info(`${flagged} dependent cell${flagged === 1 ? '' : 's'} marked for recheck`);
		} catch (e) {
			if (e instanceof EidosApiError && e.status === 409) {
				toast.error(`Not allowed for the current status: ${e.message}`);
				load(sheet, address, true);
			} else if (copilotUnavailable(e)) toast.error('Review is not available on the server yet.');
			else toast.error(`${decisionLabel(config, decision)}: ${(e as Error).message}`);
		} finally {
			busy = '';
		}
	};

	const onKey = (e: KeyboardEvent) => {
		if (e.key !== 'Escape') return;
		e.stopPropagation();
		e.preventDefault();
		if (mode !== 'view') mode = 'view';
		else onClose();
	};

	const sStyle = $derived(d ? statusStyle(config, d.status) : null);
	const sectionTitle = 'mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase';
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<section class="flex h-full min-h-0 flex-col" aria-label="Cell diagnosis for {sheet}!{address}" onkeydown={onKey}>
	<!-- header -->
	<div class="flex items-center gap-2 border-b border-base-100 px-4 py-3 dark:border-base-750">
		<div class="min-w-0 flex-1">
			<h2 bind:this={heading} tabindex="-1" class="truncate font-mono text-sm font-medium outline-none">
				<span class="text-base-500">{sheet}!</span>{address}
			</h2>
			{#if cellInfo?.field_name || cellInfo?.header}
				<div class="truncate text-xs text-base-500">{cellInfo?.field_name || cellInfo?.header}</div>
			{/if}
		</div>
		{#if d}
			<span class="shrink-0 rounded-full px-2 py-0.5 text-xs font-medium" style={configCss(sStyle, 'swatch')}>{d.status_label || statusLabel(config, d.status)}</span>
		{/if}
		<button class="rounded-lg p-1.5 text-base-500 hover:bg-base-100 dark:hover:bg-base-750" aria-label="Close diagnosis (Esc)" title="Close (Esc)" onclick={onClose}><Icon name="x" /></button>
	</div>

	<div class="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain px-4 py-4">
		{@render extra?.()}
		{#if st.kind === 'loading'}
			<div class="py-10"><Spinner className="size-5" /></div>
		{:else if st.kind === 'unavailable'}
			<div class="rounded-2xl border border-dashed border-base-300 px-4 py-6 text-center text-sm text-base-500 dark:border-base-700">
				The cell diagnosis is not available on this server yet.
			</div>
		{:else if st.kind === 'error'}
			<div class="space-y-2 rounded-2xl bg-red-500/10 px-3 py-2.5 text-sm text-red-700 dark:text-red-300">
				<div>{st.message}</div>
				<button class="underline" onclick={() => load(sheet, address)}>Try again</button>
			</div>
		{:else}
			<!-- requirement context -->
			{#if cellInfo && (cellInfo.description || cellInfo.row_label || parents.length || cellInfo.item_code)}
				<div>
					{#if parents.length}<div class="mb-0.5 text-xs text-base-500">{parents.join(' › ')}</div>{/if}
					<div class="text-[15px] leading-snug font-medium">
						{#if cellInfo.item_code}<span class="mr-1 text-base-500">{cellInfo.item_code}</span>{/if}{cellInfo.description || cellInfo.row_label}
					</div>
					<div class="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-base-500">
						{#if cellInfo.header && cellInfo.header !== cellInfo.field_name}<span>Column: <span class="text-base-800 dark:text-base-200">{cellInfo.header}</span></span>{/if}
						{#if dimension}<span>{dimension}</span>{/if}
						{#if cellInfo.unit_expected}<span>Expected unit: <span class="text-base-800 dark:text-base-200">{cellInfo.unit_expected}</span></span>{/if}
					</div>
				</div>
			{/if}

			{#if st.kind === 'not_filled'}
				<div class="rounded-2xl border border-dashed border-base-300 px-4 py-5 dark:border-base-700">
					<div class="flex items-center gap-2 text-sm font-medium"><Icon name="info" class="size-4 text-base-400" />Not filled by Copilot</div>
					<p class="mt-1 text-xs text-base-500">This cell has no Copilot provenance: what you see is the workbook's own content.</p>
					<dl class="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
						<dt class="text-base-500">Original value</dt>
						<dd class="break-words">{fmtValue(st.original) || '—'}</dd>
						{#if st.cell?.original_formula}
							<dt class="text-base-500">Formula</dt>
							<dd class="font-mono text-xs break-words">={String(st.cell.original_formula).replace(/^=/, '')}</dd>
						{/if}
					</dl>
				</div>
			{:else if d}
				<!-- value -->
				<section class="rounded-2xl bg-base-50 p-4 dark:bg-base-900/60" aria-labelledby="dx-value">
					<h3 id="dx-value" class="sr-only">Value</h3>
					<div class="flex flex-wrap items-center gap-1.5 text-xs text-base-500">
						<span>{d.fill_method_label || fillMethodLabel(config, d.fill_method)}</span>
						<span aria-hidden="true">·</span>
						<span>{d.status_label || statusLabel(config, d.status)}</span>
						{#if d.version}<span class="ml-auto tabular-nums">v{d.version}</span>{/if}
					</div>
					<div class="mt-1 flex items-baseline gap-2">
						{#if hasValue(d.value)}
							<span class="text-3xl font-semibold break-all tabular-nums">{fmtValue(d.value?.value)}</span>
							{#if d.value?.unit}<span class="text-lg text-base-600 dark:text-base-300">{d.value.unit}</span>{/if}
						{:else}
							<span class="text-xl font-medium text-base-500">No value</span>
							<span class="text-xs text-base-400">(not found is never zero)</span>
						{/if}
						{#if d.confidence !== null && d.confidence !== undefined}
							<span class="ml-auto text-sm {confidenceTone(d.confidence)}" title="Confidence">{fmtConfidence(d.confidence)}</span>
						{/if}
					</div>
					{#if d.edited}
						<div class="mt-2 flex flex-wrap items-center gap-1.5 text-xs">
							<span class="rounded-full bg-base-200 px-2 py-0.5 font-medium text-base-800 dark:bg-base-750 dark:text-base-100">Edited</span>
							<span class="text-base-500">Copilot's original value: <span class="font-medium text-base-700 tabular-nums dark:text-base-200">{fmtValue(d.original_ai_value) || 'none'}</span></span>
						</div>
					{/if}
					{#if d.reasoning}<p class="mt-2 text-sm text-base-700 dark:text-base-300">{d.reasoning}</p>{/if}
					{#if d.model && (d.model.model_name || d.model.provider)}
						<div class="mt-2 text-[11px] text-base-400">{[d.model.provider, d.model.model_name].filter(Boolean).join(' / ')}{d.model.run_id ? ` · run ${String(d.model.run_id).slice(0, 8)}` : ''}</div>
					{/if}
				</section>

				{#if d.precedents_changed}
					<div class="flex items-start gap-2 rounded-2xl bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-200" role="status">
						<Icon name="refresh" class="mt-0.5 size-4 shrink-0" />An input this cell depends on was edited: recheck this value.
					</div>
				{/if}

				<AnswerTrace
					idPrefix="dx"
					specStatus={d.spec_status ?? null}
					specStatusLabel={d.spec_status_label ?? null}
					styles={specStyles}
					factors={d.confidence_factors ?? null}
					acceptance={d.acceptance ?? null}
					calculationErrors={d.calculation_errors ?? null}
					sufficiency={d.sufficiency ?? null}
					applicability={d.applicability ?? null}
					validation={trace && trace.answerId === d.answer_id ? trace.validation : null}
					{traceLoading}
					{traceError}
					evidence={traceEvidence}
					onEvidence={goEvidence}
				/>

				<!-- evidence -->
				<section aria-labelledby="dx-ev">
					<h3 id="dx-ev" class={sectionTitle}>Evidence ({d.evidence.length})</h3>
					{#if d.no_usable_evidence || !d.evidence.length}
						<div class="flex items-start gap-2.5 rounded-2xl border border-amber-500/40 bg-amber-500/10 px-3 py-3 text-amber-900 dark:text-amber-100" role="note">
							<Icon name="alert" class="mt-0.5 size-5 shrink-0" />
							<div>
								<div class="text-sm font-semibold">No usable source evidence</div>
								<div class="text-xs opacity-80">
									Nothing in the evidence documents supports this value{d.rejected_evidence.length ? ': the candidates found were rejected (below)' : ''}. Treat it as unverified.
								</div>
							</div>
						</div>
					{/if}
					<div class="mt-2 space-y-2">
						{#each d.evidence as ev, i (ev.evidence_id ?? i)}
							{@const item = toItem(ev)}
							{@const img = evidenceThumb(item)}
							{@const href = evidenceHref(item, `${sheet}!${address}`)}
							<div
								id="dx-ev-{i}"
								tabindex="-1"
								class="flex gap-3 rounded-2xl border p-2.5 text-xs transition outline-none {flash === i ? 'ring-2 ring-sky-500' : ''} {ev.role === 'conflict' ? 'border-red-500/30' : 'border-base-200 dark:border-base-750'}"
							>
								{#if img && !failedImg[`e${i}`]}
									{#snippet thumb()}
										<img
											src={img}
											alt="Evidence crop from {docName(ev)} {where(ev)}"
											loading="lazy"
											decoding="async"
											class="h-24 w-28 rounded-lg border border-base-100 bg-white object-contain dark:border-base-800"
											onerror={() => (failedImg = { ...failedImg, [`e${i}`]: true })}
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
										<span class="min-w-0 leading-snug font-medium break-words">
											{docName(ev)}{#if ev.revision}<span class="font-normal text-base-500"> · Rev {ev.revision}</span>{/if}
										</span>
										{#if ev.role && ev.role !== 'support'}
											<span class="ml-auto shrink-0 rounded-full px-1.5 text-[10px] font-medium {ev.role === 'conflict' ? 'bg-red-500/15 text-red-700 dark:text-red-300' : 'bg-base-100 text-base-600 dark:bg-base-800 dark:text-base-300'}">{humanize(ev.role)}</span>
										{/if}
									</div>
									{#if ev.document?.title && ev.document.title !== docName(ev)}<div class="text-base-500">{ev.document.title}</div>{/if}
									<div class="text-base-500">
										{[where(ev), ev.region_id ? `Region ${ev.region_id.slice(0, 8)}` : '', ev.source_type ? humanize(ev.source_type) : ''].filter(Boolean).join(' · ')}
									</div>
									<div class="flex flex-wrap gap-1">
										{#if ev.retrieval_method}
											<span class="rounded-full bg-sky-500/15 px-1.5 text-[10px] font-medium text-sky-700 dark:text-sky-300">{RETRIEVAL_LABEL[ev.retrieval_method] ?? humanize(ev.retrieval_method)}</span>
										{/if}
										{#if typeof ev.score === 'number'}
											<span class="rounded-full bg-base-100 px-1.5 text-[10px] text-base-600 tabular-nums dark:bg-base-800 dark:text-base-300">score {ev.score.toFixed(2)}</span>
										{/if}
									</div>
									{#if ev.extracted && (ev.extracted.value !== undefined || ev.extracted.unit)}
										<div class="text-base-800 dark:text-base-200">
											Extracted: <span class="font-medium tabular-nums">{fmtValue(ev.extracted.value)} {ev.extracted.unit ?? ''}</span>
										</div>
									{/if}
									{#if ev.excerpt}
										<details>
											<summary class="line-clamp-3 cursor-pointer text-base-700 marker:text-base-400 dark:text-base-300">{ev.excerpt}</summary>
											<div class="mt-1 whitespace-pre-wrap text-base-700 dark:text-base-300">{ev.excerpt}</div>
										</details>
									{/if}
									{#if href}
										<div class="pt-0.5">
											<a class="inline-flex items-center gap-1 rounded-lg border border-base-200 px-2 py-0.5 hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-800" {href} target="_blank" rel="noopener"
												><Icon name="external" class="size-3" />Open page</a
											>
										</div>
									{/if}
								</div>
							</div>
						{/each}
					</div>

					{#if d.rejected_evidence.length}
						<details class="mt-2 rounded-2xl border border-base-200 dark:border-base-750">
							<summary class="cursor-pointer px-3 py-2 text-xs text-base-600 select-none dark:text-base-300">
								Rejected evidence ({d.rejected_evidence.length})
							</summary>
							<ul class="space-y-2 px-3 pb-3">
								{#each d.rejected_evidence as ev, i (ev.evidence_id ?? `r${i}`)}
									{@const item = toItem(ev)}
									{@const img = evidenceThumb(item)}
									{@const href = evidenceHref(item, `${sheet}!${address}`)}
									<li class="flex gap-3 rounded-xl bg-base-50 p-2 text-xs dark:bg-base-900/60">
										{#if img && !failedImg[`r${i}`]}
											<img src={img} alt="Rejected evidence crop from {docName(ev)}" loading="lazy" decoding="async" class="h-16 w-20 shrink-0 rounded-md border border-base-100 bg-white object-contain opacity-80 dark:border-base-800" onerror={() => (failedImg = { ...failedImg, [`r${i}`]: true })} />
										{/if}
										<div class="min-w-0 flex-1 space-y-0.5">
											<div class="font-medium break-words">{docName(ev)}</div>
											<div class="text-base-500">{where(ev)}</div>
											{#if reasons(ev).length}
												<ul class="list-inside list-disc text-red-700 dark:text-red-300">
													{#each reasons(ev) as r, j (j)}<li>{r}</li>{/each}
												</ul>
											{/if}
											{#if ev.excerpt}<div class="line-clamp-2 text-base-600 dark:text-base-400">{ev.excerpt}</div>{/if}
											{#if href}<a class="inline-flex items-center gap-1 underline-offset-2 hover:underline" {href} target="_blank" rel="noopener"><Icon name="external" class="size-3" />Open page</a>{/if}
										</div>
									</li>
								{/each}
							</ul>
						</details>
					{/if}
				</section>

				<!-- calculation -->
				{#if d.calculation && (d.calculation.expression || d.calculation.inputs?.length)}
					{@const calc = d.calculation}
					<section aria-labelledby="dx-calc">
						<h3 id="dx-calc" class={sectionTitle}>Calculation{calc.operation ? ` · ${humanize(calc.operation)}` : ''}</h3>
						{#if calc.expression}
							<code class="block rounded-xl bg-base-50 px-3 py-2 font-mono text-sm break-words dark:bg-base-900/60">{calc.expression}</code>
						{/if}
						{#if calc.inputs?.length}
							<table class="mt-2 w-full text-left text-sm">
								<thead class="text-xs text-base-500">
									<tr>
										<th class="py-1 font-normal">Input</th>
										<th class="py-1 text-right font-normal">Value</th>
										<th class="py-1 pl-2 font-normal">Converted</th>
										<th class="py-1 text-right font-normal"><span class="sr-only">Evidence</span></th>
									</tr>
								</thead>
								<tbody>
									{#each calc.inputs as inp, i (i)}
										{@const ei = evIndex(inp.evidence_id)}
										<tr class="border-t border-base-100 align-top dark:border-base-750">
											<td class="py-1 pr-2 break-words text-base-600 dark:text-base-300">{inp.name || `#${i + 1}`}</td>
											<td class="py-1 text-right whitespace-nowrap tabular-nums">{fmtValue(inp.value)}{inp.unit ? ` ${inp.unit}` : ''}</td>
											<td class="py-1 pl-2 text-xs whitespace-nowrap text-base-500 tabular-nums">
												{#if inp.converted_value !== null && inp.converted_value !== undefined && fmtValue(inp.converted_value) !== fmtValue(inp.value)}→ {fmtValue(inp.converted_value)}{/if}
											</td>
											<td class="py-1 text-right">
												{#if ei >= 0}
													<button class="rounded-md bg-base-100 px-1.5 text-xs hover:bg-base-150 dark:bg-base-800 dark:hover:bg-base-750" aria-label="Show evidence E{ei + 1} for {inp.name || `input ${i + 1}`}" onclick={() => goEvidence(ei)}>E{ei + 1}</button>
												{:else if inp.evidence_id}
													<span class="text-xs text-base-400" title="Evidence {inp.evidence_id} is not among the usable evidence">—</span>
												{/if}
											</td>
										</tr>
									{/each}
								</tbody>
							</table>
						{/if}
						{#if calc.result !== null && calc.result !== undefined}
							<div class="mt-1.5 flex justify-between border-t border-base-200 pt-1.5 text-sm font-medium dark:border-base-750">
								<span>Result</span><span class="tabular-nums">{fmtValue(calc.result)}</span>
							</div>
						{/if}
					</section>
				{/if}

				<!-- validation -->
				{#if checks.length || issues.length}
					<section aria-labelledby="dx-val">
						<h3 id="dx-val" class={sectionTitle}>Validation</h3>
						{#if checks.length}
							<ul class="divide-y divide-base-100 rounded-2xl border border-base-200 dark:divide-base-750 dark:border-base-750">
								{#each checks as c (c.k)}
									<li class="flex items-center gap-2 px-3 py-1.5 text-sm">
										{#if c.v === 'passed'}<Icon name="check-circle" class="size-4 shrink-0 text-emerald-500" />
										{:else if c.v === 'failed'}<Icon name="x-circle" class="size-4 shrink-0 text-red-500" />
										{:else}<Icon name="info" class="size-4 shrink-0 text-base-400" />{/if}
										<span class="flex-1">{checkLabel(c.k)}</span>
										<span class="text-xs {c.v === 'failed' ? 'text-red-600 dark:text-red-400' : 'text-base-500'}">{c.v === 'passed' ? 'Passed' : c.v === 'failed' ? 'Failed' : c.v === 'not_applicable' ? 'Not applicable' : humanize(c.v)}</span>
									</li>
								{/each}
							</ul>
						{/if}
						{#if issues.length}
							<ul class="mt-2 space-y-1 text-xs text-amber-800 dark:text-amber-200">
								{#each issues as is, i (i)}<li class="flex gap-1.5"><Icon name="alert" class="mt-px size-3.5 shrink-0" />{is}</li>{/each}
							</ul>
						{/if}
					</section>
				{/if}

				<!-- count definition (tag census rows) -->
				{#if d.requirement_id && trace && trace.answerId === d.answer_id && (trace.validation as Record<string, unknown> | null)?.census}
					{@const rid = d.requirement_id}
					<section aria-labelledby="dx-def">
						<h3 id="dx-def" class={sectionTitle}>Count definition</h3>
						<details class="rounded-2xl border border-base-200 px-3 py-2 dark:border-base-750" ontoggle={(e) => (e.currentTarget as HTMLDetailsElement).open && loadDef(rid)}>
							<summary class="cursor-pointer text-sm">What this row counts{defState?.requirement_id === rid && defState.lock ? ' (locked)' : ''}</summary>
							{#if defLoading}
								<div class="py-2"><Spinner /></div>
							{:else if defState && defState.requirement_id === rid}
								<p class="mt-2 text-xs text-base-500">
									{#if defState.lock}Locked {fmtWhen(defState.lock.at ?? '')}{defState.lock.note ? `: ${defState.lock.note}` : ''}. Used as-is in every run.
									{:else}Not locked: decided by the census model, so a new prompt version can change it. Lock it once it is right.{/if}
								</p>
								<label class="mt-2 block text-xs text-base-500" for="dx-def-json">Definition (device classes, variable letters, codes, words printed on the data sheets)</label>
								<textarea id="dx-def-json" class="{input} mt-1 w-full font-mono text-xs" rows="9" bind:value={defText}></textarea>
								<input class="{input} mt-2 w-full text-xs" placeholder="Note (optional)" bind:value={defNote} maxlength="300" />
								<div class="mt-2 flex flex-wrap gap-2">
									<button type="button" class={btnPrimary} disabled={defBusy} onclick={() => saveDef(rid, true)}>Lock definition</button>
									{#if defState.lock}<button type="button" class={btn} disabled={defBusy} onclick={() => saveDef(rid, false)}>Unlock</button>{/if}
								</div>
								<p class="mt-1 text-xs text-base-500">Takes effect when the row is answered again.</p>
							{/if}
							{#if defError}<p class="mt-2 text-xs text-red-600 dark:text-red-400">{defError}</p>{/if}
						</details>
					</section>
				{/if}

				<!-- review record -->
				<section aria-labelledby="dx-rev" class="space-y-3">
					<h3 id="dx-rev" class={sectionTitle}>Review</h3>
					{#if d.review?.decision}
						<div class="rounded-2xl border border-base-200 px-3 py-2 text-sm dark:border-base-750">
							<span class="font-medium">{decisionLabel(config, d.review.decision)}</span>
							<span class="text-base-500">{d.review.reviewer ? ` by ${d.review.reviewer}` : ''}{d.review.at ? ` · ${fmtWhen(d.review.at)}` : ''}</span>
							{#if d.review.comment}<div class="mt-0.5 text-xs text-base-600 dark:text-base-300">“{d.review.comment}”</div>{/if}
						</div>
					{:else}
						<div class="text-xs text-base-500">Not reviewed yet.</div>
					{/if}

					{#if d.dependents.length}
						<div>
							<div class="mb-1 text-xs text-base-500">Dependent cells ({d.dependents.length})</div>
							<ul class="divide-y divide-base-100 rounded-2xl border border-base-200 text-sm dark:divide-base-750 dark:border-base-750">
								{#each d.dependents as dep, i (`${dep.sheet}!${dep.cell}#${i}`)}
									<li>
										<button class="flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-base-50 dark:hover:bg-base-800" onclick={() => onJump(dep.sheet, dep.cell)} title="Go to {dep.sheet}!{dep.cell}">
											<span class="font-mono text-xs">{dep.sheet === sheet ? '' : `${dep.sheet}!`}{dep.cell}</span>
											{#if dep.formula}<span class="min-w-0 flex-1 truncate font-mono text-[11px] text-base-500">={String(dep.formula).replace(/^=/, '')}</span>{:else}<span class="flex-1"></span>{/if}
											{#if dep.needs_recheck}<span class="shrink-0 rounded-full bg-amber-500/15 px-1.5 text-[10px] font-medium text-amber-800 dark:text-amber-200">needs recheck</span>{/if}
											<Icon name="arrow-right" class="size-3.5 shrink-0 text-base-400" />
										</button>
									</li>
								{/each}
							</ul>
						</div>
					{/if}

					{#if d.history.length}
						<div>
							<div class="mb-1 text-xs text-base-500">History</div>
							<ol class="relative ml-1.5 space-y-2 border-l border-base-200 pl-4 dark:border-base-750">
								{#each [...d.history].reverse() as h, i (i)}
									<li class="relative text-xs">
										<span class="absolute top-1 -left-[21px] size-2 rounded-full border-2 border-base-0 bg-base-400 dark:border-base-850"></span>
										<div>
											<span class="font-medium">{humanize(h.action)}</span>
											{#if h.version}<span class="text-base-400"> · v{h.version}</span>{/if}
											<span class="text-base-500">{h.actor ? ` · ${h.actor}` : ''}{h.at ? ` · ${fmtWhen(h.at)}` : ''}</span>
										</div>
										{#if (h.value !== null && h.value !== undefined) || h.status}
											<div class="text-base-600 dark:text-base-300">
												{fmtValue(h.value)}{h.status ? `${h.value !== null && h.value !== undefined ? ' · ' : ''}${statusLabel(config, h.status)}` : ''}
											</div>
										{/if}
										{#if h.comment}<div class="text-base-500">“{h.comment}”</div>{/if}
									</li>
								{/each}
							</ol>
						</div>
					{/if}
				</section>
			{/if}
		{/if}
	</div>

	<!-- decisions -->
	{#if d && d.allowed_decisions.length}
		<div class="border-t border-base-100 px-4 py-3 dark:border-base-750">
			{#if mode === 'edit'}
				<form
					class="space-y-2"
					onsubmit={(e) => {
						e.preventDefault();
						submit('edit');
					}}
				>
					<div class="flex gap-2">
						<label class="min-w-0 flex-1 space-y-1 text-xs text-base-500">
							<span>Corrected value</span>
							<!-- svelte-ignore a11y_autofocus -->
							<input class="{input} w-full" bind:value={eValue} inputmode="decimal" autofocus required aria-invalid={!!formError} />
						</label>
						<label class="w-28 space-y-1 text-xs text-base-500">
							<span>Unit</span>
							<input class="{input} w-full" bind:value={eUnit} />
						</label>
					</div>
					<label class="block space-y-1 text-xs text-base-500">
						<span>Comment (why)</span>
						<input class="{input} w-full" bind:value={comment} placeholder="e.g. Count from the schedule on page 42" />
					</label>
					{#if formError}<div class="text-xs text-red-600 dark:text-red-400" role="alert">{formError}</div>{/if}
					<div class="flex justify-end gap-2">
						<button type="button" class={btn} onclick={() => (mode = 'view')}>Cancel</button>
						<button type="submit" class={btnPrimary} disabled={!!busy}>{#if busy === 'edit'}<Spinner className="size-3.5" />{/if}Save edit</button>
					</div>
				</form>
			{:else if mode === 'comment'}
				<form
					class="space-y-2"
					onsubmit={(e) => {
						e.preventDefault();
						submit(pending);
					}}
				>
					<label class="block space-y-1 text-xs text-base-500">
						<span>{pending === 'flag' ? 'What needs checking' : 'Comment'}{pending === 'flag' ? '' : ' (optional)'}</span>
						<!-- svelte-ignore a11y_autofocus -->
						<input class="{input} w-full" bind:value={comment} autofocus aria-invalid={!!formError} placeholder={pending === 'reject' ? 'e.g. Wrong location: the evidence is for the pump house' : ''} />
					</label>
					{#if formError}<div class="text-xs text-red-600 dark:text-red-400" role="alert">{formError}</div>{/if}
					<div class="flex justify-end gap-2">
						<button type="button" class={btn} onclick={() => (mode = 'view')}>Cancel</button>
						<button type="submit" class="{btn} {pending === 'reject' ? 'border-red-500/40 text-red-600 dark:text-red-400' : ''}" disabled={!!busy}>
							{#if busy === pending}<Spinner className="size-3.5" />{/if}{decisionLabel(config, pending)}
						</button>
					</div>
				</form>
			{:else}
				<div class="flex flex-wrap items-center gap-2" role="group" aria-label="Review decisions">
					{#each d.allowed_decisions as dec (dec)}
						<button
							class="{dec === 'approve' ? btnPrimary : btn} {dec === 'reject' ? 'hover:!bg-red-500/10 hover:text-red-600 dark:hover:text-red-400' : ''}"
							disabled={!!busy || (dec === 'approve' && !hasValue(d.value))}
							title={dec === 'approve' && !hasValue(d.value) ? 'Nothing to approve: edit or reject it' : ''}
							onclick={() => start(dec)}
						>
							{#if busy === dec}<Spinner className="size-3.5" />{:else if DECISION_ICON[dec]}<Icon name={DECISION_ICON[dec]} class="size-4" />{/if}{decisionLabel(config, dec)}
						</button>
					{/each}
					<span class="ml-auto hidden text-xs text-base-400 xl:inline">Esc to close</span>
				</div>
			{/if}
		</div>
	{/if}
</section>
