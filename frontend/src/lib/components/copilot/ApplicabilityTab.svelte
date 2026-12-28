<script lang="ts">
	// Applicability (docs/Accuracy-Enrich/copilot-evidence.md Part 4; eidos.copilot.applicability): what the run
	// does with every requirement (item row x target column) before any retrieval. A matrix per sheet with an action
	// badge per cell (legend = filter), filters by source and "waiting for the agent", the reason on hover; a cell
	// opens a side panel with the decision and an engineer override. The agent pass (location matrices: can the item
	// exist at that location?) runs with a small, explicit call budget. Rows are paged (Civil: 101 rows x 61 columns).
	import { onDestroy, tick, untrack } from 'svelte';
	import {
		APPLICABILITY_ACTIONS,
		APPLICABILITY_AMBIGUOUS_RULE,
		copilotUnavailable,
		getApplicability,
		overrideApplicability,
		runApplicability,
		type ApplicabilityAction,
		type ApplicabilityCell,
		type ApplicabilityRunResult,
		type ApplicabilitySheet,
		type WorkbookDetail
	} from '$lib/api';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import { Led, TactileButton } from '$lib/components/skeuo';
	import Unavailable from './Unavailable.svelte';
	import { ACTION_META, SOURCE_LABEL, actionMeta } from './answerTrace';
	import { btn, card, fmtConfidence, formatIntList, input, parseIntList } from './util';
	import { humanize } from './viewerUtil';

	let {
		workbook,
		onRefresh,
		onOpenCell = null
	}: {
		workbook: WorkbookDetail;
		onRefresh: () => void | Promise<void>;
		/** Open a cell in the Workbook tab (its diagnosis). */
		onOpenCell?: ((sheet: string, cell: string) => void) | null;
	} = $props();

	const PAGE = 50;
	/** ruleset copilot_applicability agent_columns_per_call (a wider row is split into several calls) */
	const COLUMNS_PER_CALL = 64;
	const LEGEND_ORDER = [...APPLICABILITY_ACTIONS, 'none'];

	// ----------------------------------------------------------------------------------- sheets + data
	const sheetNames = $derived.by(() => {
		const by = workbook.requirements?.by_sheet ?? {};
		const order = (workbook.sheets ?? []).map((s) => s.name);
		const names = Object.keys(by).filter((k) => (by[k] ?? 0) > 0);
		return names.sort((a, b) => {
			const ia = order.indexOf(a);
			const ib = order.indexOf(b);
			return (ia < 0 ? 1e9 : ia) - (ib < 0 ? 1e9 : ib) || a.localeCompare(b);
		});
	});

	let sheet = $state('');
	let data = $state<ApplicabilitySheet | null>(null);
	let loading = $state(false);
	let error = $state('');
	let unavailable = $state(false);
	let seq = 0;

	const load = async (name: string, quiet = false) => {
		const mine = ++seq;
		if (!quiet) loading = true;
		try {
			const m = await getApplicability(workbook.id, name || undefined);
			if (mine !== seq) return;
			data = m.sheets.find((s) => s.sheet === name) ?? m.sheets[0] ?? null;
			error = '';
			unavailable = false;
		} catch (e) {
			if (mine !== seq) return;
			if (copilotUnavailable(e)) unavailable = true;
			else error = (e as Error).message;
		} finally {
			if (mine === seq) loading = false;
		}
	};

	$effect(() => {
		if (!sheet && sheetNames.length) sheet = sheetNames[0];
	});
	$effect(() => {
		const s = sheet;
		if (!s) {
			loading = false;
			return;
		}
		data = null;
		selected = null;
		active = null;
		offset = 0;
		untrack(() => load(s)); // not on workbook refreshes: only a sheet change reloads
	});

	// ----------------------------------------------------------------------------------- filters
	let actions = $state<string[]>([]);
	let source = $state('');
	let pendingOnly = $state(false);
	let hideEmptyCols = $state(true);
	let q = $state('');
	let offset = $state(0);

	const isPending = (c: ApplicabilityCell) => c.rule === APPLICABILITY_AMBIGUOUS_RULE && c.source === 'rule';
	const filtering = $derived(actions.length > 0 || !!source || pendingOnly);
	const matches = (c: ApplicabilityCell | undefined) =>
		!!c &&
		(!actions.length || actions.includes(c.action ?? 'none')) &&
		(!source || c.source === source) &&
		(!pendingOnly || isPending(c));

	const toggleAction = (a: string) => {
		actions = actions.includes(a) ? actions.filter((x) => x !== a) : [...actions, a];
		offset = 0;
	};
	const clearFilters = () => {
		actions = [];
		source = '';
		pendingOnly = false;
		q = '';
		offset = 0;
	};

	const rowText = (r: ApplicabilitySheet['rows'][number]) =>
		`${r.row} ${r.item_code ?? ''} ${r.description ?? ''} ${(r.parent_context ?? []).join(' ')} ${r.remarks ?? ''}`.toLowerCase();
	const rows = $derived.by(() => {
		if (!data) return [];
		const t = q.trim().toLowerCase();
		return data.rows.filter((r) => (!t || rowText(r).includes(t)) && (!filtering || Object.values(r.cells).some(matches)));
	});
	const columns = $derived.by(() => {
		if (!data) return [];
		if (!filtering || !hideEmptyCols) return data.columns;
		return data.columns.filter((c) => rows.some((r) => matches(r.cells[c.column])));
	});
	const pageRows = $derived(rows.slice(offset, offset + PAGE));
	$effect(() => {
		if (offset && offset >= rows.length) offset = Math.max(0, Math.floor((rows.length - 1) / PAGE) * PAGE);
	});

	const counts = $derived(data?.counts ?? null);
	/** Rows with cells waiting for the agent, and the calls a pass over them takes (before cache hits). */
	const pending = $derived.by(() => {
		let rowsN = 0;
		let cells = 0;
		let calls = 0;
		for (const r of data?.rows ?? []) {
			const n = Object.values(r.cells).filter(isPending).length;
			if (!n) continue;
			rowsN++;
			cells += n;
			calls += Math.ceil(n / COLUMNS_PER_CALL);
		}
		return { rows: rowsN, cells, calls };
	});

	const colTitle = (c: { column: string; label?: string | null; header?: string | null; kind?: string | null }) =>
		[`Column ${c.column}`, c.label || c.header, c.kind ? humanize(c.kind) : ''].filter(Boolean).join(' · ');
	const cellTitle = (c: ApplicabilityCell, col: string) => {
		const m = actionMeta(c.action);
		const head = `${c.cell ?? col} · ${m.label}${c.source ? ` (${SOURCE_LABEL[c.source] ?? c.source})` : ''}${isPending(c) ? ' · waiting for the agent' : ''}`;
		return c.reason ? `${head}\n${c.reason}` : head;
	};

	// ----------------------------------------------------------------------------------- selection + keyboard
	let selected = $state<{ r: number; c: string } | null>(null);
	let active = $state<{ r: number; c: string } | null>(null);
	let panelHeading = $state<HTMLElement>();

	const selRow = $derived(selected && data ? (data.rows.find((r) => r.row === selected!.r) ?? null) : null);
	const selCell = $derived(selected && selRow ? (selRow.cells[selected.c] ?? null) : null);
	const selCol = $derived(selected && data ? (data.columns.find((c) => c.column === selected!.c) ?? null) : null);

	const open = (r: number, c: string, focus = false) => {
		const row = data?.rows.find((x) => x.row === r);
		if (!row?.cells[c]) return;
		active = { r, c };
		selected = { r, c };
		oAction = (row.cells[c].action as ApplicabilityAction) ?? 'extract';
		oReason = '';
		oError = '';
		if (focus) tick().then(() => panelHeading?.focus());
	};

	const onGridClick = (e: MouseEvent) => {
		const td = (e.target as HTMLElement).closest<HTMLElement>('[data-c]');
		if (!td?.dataset.c) return;
		open(Number(td.dataset.r), td.dataset.c);
	};

	const focusCell = (r: number, c: string) => tick().then(() => document.getElementById(`ap-${r}-${c}`)?.focus());

	const onGridKey = (e: KeyboardEvent) => {
		if (!pageRows.length || !columns.length) return;
		const td = (e.target as HTMLElement).closest<HTMLElement>('[data-k]');
		const cur = td?.dataset.k ? { r: Number(td.dataset.r), c: td.dataset.k } : (tabStop ?? { r: pageRows[0].row, c: columns[0].column });
		let ri = Math.max(0, pageRows.findIndex((x) => x.row === cur.r));
		let ci = Math.max(0, columns.findIndex((x) => x.column === cur.c));
		const k = e.key;
		if (k === 'Enter' || k === ' ') {
			e.preventDefault();
			open(cur.r, cur.c, true);
			return;
		}
		if (k === 'ArrowDown') ri = Math.min(pageRows.length - 1, ri + 1);
		else if (k === 'ArrowUp') ri = Math.max(0, ri - 1);
		else if (k === 'ArrowRight') ci = Math.min(columns.length - 1, ci + 1);
		else if (k === 'ArrowLeft') ci = Math.max(0, ci - 1);
		else if (k === 'Home') ci = 0;
		else if (k === 'End') ci = columns.length - 1;
		else if (k === 'Escape' && selected) {
			selected = null;
			return;
		} else return;
		e.preventDefault();
		active = { r: pageRows[ri].row, c: columns[ci].column };
		focusCell(active.r, active.c);
	};
	/** The one cell of the grid in the Tab order: the active cell when it is shown, else the first. */
	const tabStop = $derived.by(() => {
		const a = active;
		if (a && pageRows.some((x) => x.row === a.r) && columns.some((x) => x.column === a.c)) return a;
		return pageRows.length && columns.length ? { r: pageRows[0].row, c: columns[0].column } : null;
	});
	const isTabStop = (r: number, c: string) => tabStop?.r === r && tabStop?.c === c;

	const closePanel = () => {
		const a = selected;
		selected = null;
		if (a) focusCell(a.r, a.c);
	};

	// ----------------------------------------------------------------------------------- override
	let oAction = $state<ApplicabilityAction>('extract');
	let oReason = $state('');
	let oBusy = $state(false);
	let oError = $state('');

	const saveOverride = async () => {
		if (!selCell || !selected) return;
		const at = { ...selected };
		const sheetAt = sheet;
		oBusy = true;
		oError = '';
		try {
			const res = await overrideApplicability(workbook.id, {
				requirement_id: selCell.requirement_id,
				action: oAction,
				reason: oReason.trim() || null
			});
			// show the decision at once; the reload brings the counts
			if (data && sheetAt === sheet) {
				const row = data.rows.find((r) => r.row === at.r);
				const c = row?.cells[at.c];
				if (c) {
					c.action = res.action ?? oAction;
					c.reason = res.reason ?? oReason;
					c.source = res.source ?? 'engineer';
					c.rule = res.rule ?? c.rule;
					c.confidence = res.confidence ?? null;
				}
			}
			toast.success(`${sheetAt}!${res.cell ?? selCell.cell ?? at.c}: ${actionMeta(res.action ?? oAction).label}`);
			oReason = '';
			load(sheetAt, true);
		} catch (e) {
			oError = copilotUnavailable(e) ? 'Overrides are not available on this server yet.' : (e as Error).message;
		} finally {
			oBusy = false;
		}
	};

	// ----------------------------------------------------------------------------------- agent pass
	let runScope = $state<'sheet' | 'all'>('sheet');
	let runRows = $state('');
	let runMax = $state(20);
	let runBusy = $state<'' | 'agent' | 'rules'>('');
	let runStarted = $state(0);
	let now = $state(Date.now());
	let runResult = $state<ApplicabilityRunResult | null>(null);
	let runError = $state('');
	let timer: ReturnType<typeof setInterval> | null = null;
	onDestroy(() => {
		if (timer) clearInterval(timer);
	});

	const parsedRows = $derived(runScope === 'sheet' ? parseIntList(runRows) : []);
	const maxCalls = $derived(Math.max(0, Math.min(1000, Math.floor(Number(runMax) || 0))));
	const runningWorkbook = $derived(workbook.status === 'running');
	const elapsed = $derived.by(() => {
		const s = Math.max(0, Math.round((now - runStarted) / 1000));
		return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
	});

	const startRun = async (agent: boolean) => {
		if (agent) {
			const scope = runScope === 'sheet' ? `“${sheet}”${parsedRows.length ? ` rows ${formatIntList(parsedRows)}` : ''}` : 'every sheet';
			const ok = await confirmAction({
				title: 'Run the applicability agent?',
				message: `Re-applies the rules, then asks the reasoning model about the cells still waiting on ${scope}: one call per item row, at most ${maxCalls} call${maxCalls === 1 ? '' : 's'} (cached rows are free). On wide location sheets this can take several minutes; the page waits for the result.`,
				confirmLabel: 'Run agent pass',
				danger: false
			});
			if (!ok) return;
		}
		runBusy = agent ? 'agent' : 'rules';
		runError = '';
		runResult = null;
		runStarted = Date.now();
		now = runStarted;
		timer = setInterval(() => (now = Date.now()), 1000);
		const sheetAt = sheet;
		try {
			const r = await runApplicability(workbook.id, {
				agent,
				sheet: runScope === 'sheet' ? sheetAt : null,
				rows: parsedRows.length ? parsedRows : null,
				max_calls: agent ? maxCalls : null
			});
			runResult = r;
			const ag = r.agent;
			if (!agent) toast.success('Applicability rules re-applied');
			else if (ag?.error) toast.error(`Applicability agent: ${ag.error}`);
			else if (ag?.disabled) toast.info('The applicability agent is disabled in the ruleset');
			else toast.success(`Applicability agent: ${ag?.calls ?? 0} call${ag?.calls === 1 ? '' : 's'}, ${Object.values(ag?.decided ?? {}).reduce((a, b) => a + b, 0)} cells decided`);
			if (sheetAt === sheet) load(sheetAt, true);
			onRefresh();
		} catch (e) {
			runError = copilotUnavailable(e) ? 'The applicability pass is not available on this server yet.' : (e as Error).message;
			toast.error(`Applicability: ${runError}`);
		} finally {
			runBusy = '';
			if (timer) clearInterval(timer);
			timer = null;
		}
	};

	const thPage = $derived(
		rows.length ? `${offset + 1}–${Math.min(rows.length, offset + PAGE)} of ${rows.length.toLocaleString()} rows` : '0 rows'
	);
</script>

<div class="space-y-3 pt-3">
	{#if unavailable}
		<Unavailable
			title="Applicability is not available yet"
			message="The applicability endpoints of the BOQ Copilot are not enabled on this server yet."
			icon="sliders"
		/>
	{:else if !sheetNames.length}
		<Unavailable
			title="No requirements yet"
			message="Approve the schema and normalize the workbook (Understanding tab): every item row x target column then gets an applicability decision here."
			icon="sliders"
		/>
	{:else}
		<!-- what this is -->
		<div class="flex items-start gap-2.5 rounded-2xl bg-base-50 px-4 py-3 text-sm text-base-700 dark:bg-base-850 dark:text-base-300">
			<Icon name="info" class="mt-0.5 size-4 shrink-0 text-base-400" />
			<div>
				Every requirement (item row × target column) gets an action before any retrieval. <strong class="font-medium text-base-900 dark:text-base-0">Only Extract, Calculate and Validate existing become run work</strong>;
				Keep, Not applicable and Review are skipped by the run (Review waits for your decision). A blank cell is not automatically a request, and an existing value is not automatically right or wrong.
			</div>
		</div>

		<!-- toolbar: sheet, counts, filters -->
		<div class="flex flex-wrap items-center gap-2">
			<select class="{input} text-sm" bind:value={sheet} aria-label="Sheet">
				{#each sheetNames as s (s)}<option value={s}>{s} ({(workbook.requirements?.by_sheet?.[s] ?? 0).toLocaleString()})</option>{/each}
			</select>
			<select class="{input} text-sm" bind:value={source} aria-label="Decided by" onchange={() => (offset = 0)}>
				<option value="">Any source</option>
				<option value="rule">Rule</option>
				<option value="agent">Agent</option>
				<option value="engineer">Engineer</option>
			</select>
			<label class="inline-flex items-center gap-1.5 text-sm text-base-600 dark:text-base-300" title="Cells of location matrices the rules cannot decide: they keep their work action until the agent pass">
				<input type="checkbox" class="size-4 accent-base-900 dark:accent-base-0" bind:checked={pendingOnly} onchange={() => (offset = 0)} />Waiting for the agent
			</label>
			{#if filtering}
				<label class="inline-flex items-center gap-1.5 text-sm text-base-600 dark:text-base-300">
					<input type="checkbox" class="size-4 accent-base-900 dark:accent-base-0" bind:checked={hideEmptyCols} />Hide columns without matches
				</label>
			{/if}
			<div class="flex w-full items-center gap-2 rounded-full border border-base-200 px-3 py-1.5 sm:w-64 dark:border-base-750">
				<Icon name="search" class="size-4 text-base-400" />
				<input bind:value={q} oninput={() => (offset = 0)} class="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-base-400" placeholder="Row, item, description, remark" aria-label="Filter rows" />
			</div>
			{#if filtering || q}
				<button class="text-xs text-base-500 underline-offset-2 hover:underline" onclick={clearFilters}>Clear filters</button>
			{/if}
			<div class="ml-auto flex items-center gap-2">
				{#if loading}<Spinner className="size-3.5" />{/if}
				<button class={btn} disabled={loading} onclick={() => load(sheet)} title="Reload the matrix"><Icon name="refresh" class="size-4" />Reload</button>
			</div>
		</div>

		<!-- legend = action filter, with counts -->
		<div class="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter by action">
			{#each LEGEND_ORDER as a (a)}
				{@const m = ACTION_META[a]}
				{@const n = counts?.by_action[a] ?? 0}
				{#if n || a !== 'none'}
					<button
						class="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition {actions.includes(a)
							? 'border-base-900 bg-base-900 text-white dark:border-base-0 dark:bg-base-0 dark:text-base-900'
							: 'border-base-200 text-base-700 hover:bg-base-50 dark:border-base-750 dark:text-base-200 dark:hover:bg-base-850'}"
						aria-pressed={actions.includes(a)}
						title="{m.hint}. Click to filter."
						onclick={() => toggleAction(a)}
					>
						<span class="inline-flex h-4 min-w-4 items-center justify-center rounded px-0.5 text-[10px] font-semibold ring-1 ring-inset {m.cls}" aria-hidden="true">{m.code}</span>
						{m.label}
						<span class="tabular-nums opacity-70">{n.toLocaleString()}</span>
						{#if m.work}<span class="sr-only">(run work)</span>{/if}
					</button>
				{/if}
			{/each}
			{#if counts}
				<span class="ml-auto text-xs text-base-500 tabular-nums">
					<span class="font-medium text-base-800 dark:text-base-100">{counts.work.toLocaleString()}</span> of {counts.total.toLocaleString()} cells are run work{counts.pending_agent ? ` · ${counts.pending_agent.toLocaleString()} wait for the agent` : ''}
				</span>
			{/if}
		</div>

		{#if error}
			<div class="rounded-2xl bg-red-500/10 px-4 py-2.5 text-sm text-red-700 dark:text-red-300">{error}</div>
		{/if}

		<div class="flex min-h-0 gap-3">
			<!-- matrix -->
			<div class="min-w-0 flex-1 space-y-2">
				{#if loading && !data}
					<div class="py-16"><Spinner className="size-5" /></div>
				{:else if data && !data.rows.length}
					<div class="rounded-2xl border border-dashed border-base-300 px-4 py-8 text-center text-sm text-base-500 dark:border-base-700">No requirements on this sheet.</div>
				{:else if data}
					<div class="max-h-[calc(100dvh-22rem)] min-h-[320px] overflow-auto rounded-2xl border border-base-200 dark:border-base-800">
						<table class="border-separate border-spacing-0 text-xs" role="grid" aria-label="Applicability of {sheet}: rows by target columns" aria-rowcount={rows.length + 1}>
							<thead class="sticky top-0 z-[2] bg-base-50 dark:bg-base-850">
								<tr>
									<th scope="col" class="sticky left-0 z-[3] w-12 min-w-12 border-b border-base-200 bg-base-50 px-2 py-1.5 text-left align-bottom font-normal text-base-500 dark:border-base-750 dark:bg-base-850">Row</th>
									<th scope="col" class="sticky left-12 z-[3] w-64 min-w-64 border-r border-b border-base-200 bg-base-50 px-2 py-1.5 text-left align-bottom font-normal text-base-500 dark:border-base-750 dark:bg-base-850">Item</th>
									{#each columns as c (c.column)}
										<th scope="col" class="w-8 min-w-8 border-b border-base-200 px-0.5 pt-1 pb-1.5 align-bottom font-normal text-base-600 dark:border-base-750 dark:text-base-300" title={colTitle(c)}>
											<div class="mx-auto max-h-28 overflow-hidden text-[11px] leading-tight whitespace-nowrap [writing-mode:vertical-rl] rotate-180">{c.label || c.header || c.column}</div>
											<div class="mt-1 text-center font-mono text-[10px] text-base-400">{c.column}</div>
										</th>
									{:else}
										<th class="border-b border-base-200 px-3 py-1.5 text-left font-normal text-base-500 dark:border-base-750">No column has a matching cell</th>
									{/each}
								</tr>
							</thead>
							<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
							<tbody onclick={onGridClick} onkeydown={onGridKey}>
								{#each pageRows as r (r.row)}
									{@const parents = (r.parent_context ?? []).join(' › ')}
									<tr class="group">
										<th scope="row" class="sticky left-0 z-[1] border-b border-base-100 bg-base-0 px-2 py-1 text-left font-mono font-normal text-base-500 group-hover:bg-base-50 dark:border-base-850 dark:bg-base-900 dark:group-hover:bg-base-850">{r.row}</th>
										<td class="sticky left-12 z-[1] max-w-64 border-r border-b border-base-200 border-b-base-100 bg-base-0 px-2 py-1 group-hover:bg-base-50 dark:border-base-750 dark:border-b-base-850 dark:bg-base-900 dark:group-hover:bg-base-850" title={[parents, `${r.item_code ? `${r.item_code} ` : ''}${r.description ?? ''}`, r.unit ? `Unit: ${r.unit}` : '', r.remarks ? `Remark: ${r.remarks}` : ''].filter(Boolean).join('\n')}>
											<div class="truncate">
												{#if r.item_code}<span class="mr-1 text-base-500">{r.item_code}</span>{/if}{r.description ?? ''}
											</div>
											{#if r.unit || r.remarks}
												<div class="truncate text-[10px] text-base-400">{[r.unit, r.remarks].filter(Boolean).join(' · ')}</div>
											{/if}
										</td>
										{#each columns as c (c.column)}
											{@const cell = r.cells[c.column]}
											{@const isSel = selected?.r === r.row && selected?.c === c.column}
											{#if cell}
												{@const m = actionMeta(cell.action)}
												{@const dim = filtering && !matches(cell)}
												<td
													id="ap-{r.row}-{c.column}"
													data-r={r.row}
													data-c={c.column}
													data-k={c.column}
													role="gridcell"
													tabindex={isTabStop(r.row, c.column) ? 0 : -1}
													aria-selected={isSel}
													aria-label="Row {r.row}, {c.label || c.column}: {m.label}{cell.source ? `, by ${SOURCE_LABEL[cell.source] ?? cell.source}` : ''}"
													title={cellTitle(cell, c.column)}
													class="cursor-pointer border-b border-base-100 p-0.5 text-center outline-none focus-visible:ring-2 focus-visible:ring-sky-500 focus-visible:ring-inset dark:border-base-850 {isSel ? 'bg-sky-500/15' : 'hover:bg-base-50 dark:hover:bg-base-850'}"
												>
													<span class="relative inline-flex h-5 w-6 items-center justify-center rounded text-[10px] font-semibold ring-1 ring-inset {m.cls} {dim ? 'opacity-25' : ''}">
														{m.code}
														{#if cell.source === 'engineer'}<span class="absolute -top-0.5 -right-0.5 size-1.5 rounded-full bg-base-900 dark:bg-base-0" aria-hidden="true"></span>
														{:else if cell.source === 'agent'}<span class="absolute -top-0.5 -right-0.5 size-1.5 rounded-full bg-fuchsia-500" aria-hidden="true"></span>
														{:else if isPending(cell)}<span class="absolute -top-0.5 -right-0.5 size-1.5 rounded-full border border-amber-500 bg-base-0 dark:bg-base-900" aria-hidden="true"></span>{/if}
													</span>
												</td>
											{:else}
												<td id="ap-{r.row}-{c.column}" data-r={r.row} data-k={c.column} role="gridcell" tabindex={isTabStop(r.row, c.column) ? 0 : -1} aria-label="Row {r.row}, {c.label || c.column}: no requirement" class="border-b border-base-100 dark:border-base-850"></td>
											{/if}
										{/each}
									</tr>
								{:else}
									<tr><td colspan={columns.length + 2} class="px-3 py-8 text-center text-sm text-base-500">No row matches the filters.</td></tr>
								{/each}
							</tbody>
						</table>
					</div>
					<div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-base-500">
						<span class="inline-flex items-center gap-1"><span class="size-1.5 rounded-full bg-base-900 dark:bg-base-0"></span>Engineer decision</span>
						<span class="inline-flex items-center gap-1"><span class="size-1.5 rounded-full bg-fuchsia-500"></span>Agent decision</span>
						<span class="inline-flex items-center gap-1"><span class="size-1.5 rounded-full border border-amber-500"></span>Waiting for the agent</span>
						<span class="hidden lg:inline">Hover a cell for the reason · click (or Enter) for details and override · arrows move</span>
						<span class="ml-auto tabular-nums">{thPage}</span>
						<button class="rounded-lg p-1 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850" aria-label="Previous rows" disabled={offset === 0} onclick={() => (offset = Math.max(0, offset - PAGE))}><Icon name="chevron-left" /></button>
						<button class="rounded-lg p-1 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850" aria-label="Next rows" disabled={offset + PAGE >= rows.length} onclick={() => (offset += PAGE)}><Icon name="chevron-right" /></button>
					</div>
				{/if}
			</div>

			<!-- cell panel -->
			{#if selected && selCell && selRow}
				{@const m = actionMeta(selCell.action)}
				<aside
					class="fixed inset-y-0 right-0 z-[95] flex w-full max-w-sm flex-col overflow-y-auto bg-base-0 p-4 shadow-2xl lg:static lg:z-auto lg:max-h-[calc(100dvh-18rem)] lg:w-80 lg:shrink-0 lg:rounded-2xl lg:border lg:border-base-200 lg:shadow-none dark:bg-base-850 lg:dark:border-base-800"
					aria-label="Applicability of {sheet}!{selCell.cell ?? selected.c}"
				>
					<div class="flex items-start gap-2">
						<div class="min-w-0 flex-1">
							<h2 bind:this={panelHeading} tabindex="-1" class="truncate font-mono text-sm font-medium outline-none"><span class="text-base-500">{sheet}!</span>{selCell.cell ?? `${selected.c}${selRow.row}`}</h2>
							<div class="truncate text-xs text-base-500" title={selCol ? colTitle(selCol) : ''}>{selCol?.label || selCol?.header || `Column ${selected.c}`}{selCol?.kind ? ` · ${humanize(selCol.kind)}` : ''}</div>
						</div>
						<button class="rounded-lg p-1.5 text-base-500 hover:bg-base-100 dark:hover:bg-base-750" aria-label="Close" onclick={closePanel}><Icon name="x" /></button>
					</div>

					<div class="mt-3 text-sm">
						{#if selRow.parent_context?.length}<div class="text-xs text-base-500">{selRow.parent_context.join(' › ')}</div>{/if}
						<div class="leading-snug font-medium">{#if selRow.item_code}<span class="mr-1 text-base-500">{selRow.item_code}</span>{/if}{selRow.description ?? ''}</div>
						<div class="mt-1 flex flex-wrap gap-x-3 text-xs text-base-500">
							<span>Row {selRow.row}</span>
							{#if selRow.unit}<span>Unit: <span class="text-base-800 dark:text-base-200">{selRow.unit}</span></span>{/if}
						</div>
						{#if selRow.remarks}<div class="mt-1.5 rounded-xl bg-amber-500/10 px-2.5 py-1 text-xs text-amber-800 dark:text-amber-200">Remark: {selRow.remarks}</div>{/if}
					</div>

					<section class="mt-4 space-y-1.5 rounded-2xl bg-base-50 p-3 dark:bg-base-900/60" aria-label="Decision">
						<div class="flex items-center gap-2">
							<span class="inline-flex h-5 min-w-6 items-center justify-center rounded px-1 text-[11px] font-semibold ring-1 ring-inset {m.cls}" aria-hidden="true">{m.code}</span>
							<span class="font-medium">{m.label}</span>
							<span class="ml-auto rounded-full px-2 py-0.5 text-[11px] {m.work ? 'bg-sky-500/15 text-sky-800 dark:text-sky-200' : 'bg-base-200 text-base-600 dark:bg-base-750 dark:text-base-300'}">{m.work ? 'Run work' : 'Not run'}</span>
						</div>
						{#if selCell.reason}<p class="text-sm text-base-700 dark:text-base-300">{selCell.reason}</p>{/if}
						<dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
							<dt class="text-base-500">Decided by</dt>
							<dd>{selCell.source ? (SOURCE_LABEL[selCell.source] ?? selCell.source) : '—'}{isPending(selCell) ? ' (waiting for the agent)' : ''}</dd>
							{#if selCell.rule}<dt class="text-base-500">Rule</dt><dd class="font-mono break-all">{selCell.rule}</dd>{/if}
							{#if selCell.confidence !== null && selCell.confidence !== undefined}<dt class="text-base-500">Confidence</dt><dd class="tabular-nums">{fmtConfidence(selCell.confidence)}</dd>{/if}
							{#if selCell.status}<dt class="text-base-500">Requirement</dt><dd>{humanize(selCell.status)}</dd>{/if}
						</dl>
						{#if onOpenCell && selCell.cell}
							<button class="mt-1 inline-flex items-center gap-1 text-xs text-sky-700 underline-offset-2 hover:underline dark:text-sky-300" onclick={() => onOpenCell?.(sheet, selCell.cell!)}>
								<Icon name="grid" class="size-3.5" />Open in the workbook
							</button>
						{/if}
					</section>

					<form
						class="mt-4 space-y-2"
						onsubmit={(e) => {
							e.preventDefault();
							saveOverride();
						}}
					>
						<h3 class="text-xs font-medium tracking-wide text-base-500 uppercase">Engineer override</h3>
						<label class="block space-y-1 text-xs text-base-500">
							<span>Action</span>
							<select class="{input} w-full" bind:value={oAction}>
								{#each APPLICABILITY_ACTIONS as a (a)}<option value={a}>{ACTION_META[a].label}{ACTION_META[a].work ? ' (run work)' : ''}</option>{/each}
							</select>
						</label>
						<div class="text-[11px] text-base-500">{ACTION_META[oAction]?.hint}</div>
						<label class="block space-y-1 text-xs text-base-500">
							<span>Reason</span>
							<input class="{input} w-full" bind:value={oReason} placeholder="e.g. No doors at the pump foundation (drawing A-102)" />
						</label>
						{#if oError}<div class="text-xs text-red-600 dark:text-red-400" role="alert">{oError}</div>{/if}
						<div class="flex items-center justify-between gap-2">
							<span class="text-[11px] text-base-400">Kept when the workbook is normalized again.</span>
							<TactileButton type="submit" variant="primary" size="sm" disabled={oBusy || (oAction === selCell.action && !oReason.trim())}>
								{#if oBusy}<Spinner className="size-3.5" />{/if}Save decision
							</TactileButton>
						</div>
					</form>
				</aside>
			{/if}
		</div>

		<!-- agent pass -->
		<section class="{card} space-y-3" aria-labelledby="ap-run">
			<div class="flex flex-wrap items-center gap-2">
				<h2 id="ap-run" class="text-[15px] font-semibold">Agent pass</h2>
				{#if runBusy}
					<Led status="info" pulse label={runBusy === 'agent' ? `Asking the model… ${elapsed}` : `Re-applying the rules… ${elapsed}`} class="text-xs text-base-600 dark:text-base-300" />
				{/if}
			</div>
			<p class="text-sm text-base-600 dark:text-base-300">
				For location matrices the sheet cannot say whether an item can exist at a location; those cells keep their work action until the agent decides:
				<span class="text-base-800 dark:text-base-100">yes</span> keeps the work, <span class="text-base-800 dark:text-base-100">no</span> → Not applicable (only at sufficient confidence),
				<span class="text-base-800 dark:text-base-100">unsure</span> → Review. Engineer decisions are never changed.
			</p>
			<div class="rounded-xl bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-100">
				<strong class="font-medium">Cost:</strong> one reasoning-model call per item row with waiting cells ({COLUMNS_PER_CALL}+ columns: several calls); rows answered before are cached and free.
				{#if pending.rows}
					This sheet: {pending.cells.toLocaleString()} cells in {pending.rows.toLocaleString()} rows wait (≈ {pending.calls.toLocaleString()} calls before cache hits).
				{:else if data}
					Nothing on this sheet waits for the agent.
				{/if}
				At most <strong class="font-medium">{maxCalls}</strong> call{maxCalls === 1 ? '' : 's'} are made; rows beyond the budget stay as they are and can be decided by a later pass. The request blocks until the pass ends (minutes on wide sheets); it keeps running on the server if you leave the page.
			</div>
			<div class="flex flex-wrap items-end gap-3">
				<label class="space-y-1 text-xs text-base-500">
					<span class="block">Scope</span>
					<select class="{input} text-sm" bind:value={runScope} disabled={!!runBusy}>
						<option value="sheet">This sheet ({sheet})</option>
						<option value="all">All sheets</option>
					</select>
				</label>
				<label class="space-y-1 text-xs text-base-500">
					<span class="block">Rows (optional)</span>
					<input class="{input} w-40 text-sm" bind:value={runRows} placeholder="e.g. 12-40, 55" disabled={!!runBusy || runScope !== 'sheet'} aria-describedby="ap-rows-hint" />
				</label>
				<label class="space-y-1 text-xs text-base-500">
					<span class="block">Max model calls</span>
					<input class="{input} w-24 text-sm tabular-nums" type="number" min="0" max="1000" step="1" bind:value={runMax} disabled={!!runBusy} />
				</label>
				<div class="flex flex-wrap items-center gap-2">
					<TactileButton variant="primary" icon="sparkle" disabled={!!runBusy || runningWorkbook || maxCalls === 0} onclick={() => startRun(true)}>
						{#if runBusy === 'agent'}<Spinner className="size-3.5" />{/if}Run agent pass
					</TactileButton>
					<TactileButton icon="refresh" disabled={!!runBusy || runningWorkbook} onclick={() => startRun(false)}>
						{#if runBusy === 'rules'}<Spinner className="size-3.5" />{/if}Re-apply rules only
					</TactileButton>
				</div>
			</div>
			<div id="ap-rows-hint" class="text-[11px] text-base-400">
				{#if runScope === 'sheet' && parsedRows.length}Rows {formatIntList(parsedRows)} ({parsedRows.length}).{:else if runScope === 'sheet'}Empty = every row of the sheet.{:else}Rows apply to one sheet only.{/if}
				“Re-apply rules only” re-normalizes the workbook with the deterministic rules (no model call); agent and engineer decisions are kept.
			</div>
			{#if runningWorkbook}
				<div class="text-xs text-amber-700 dark:text-amber-300">A Copilot run is in progress: wait for it to finish before changing applicability.</div>
			{/if}
			{#if runError}
				<div class="rounded-xl bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300">{runError}</div>
			{/if}
			{#if runResult}
				{@const ag = runResult.agent}
				<div class="rounded-xl border border-base-200 px-3 py-2 text-xs text-base-600 dark:border-base-750 dark:text-base-300" role="status">
					{#if ag}
						{#if ag.error}<div class="text-red-700 dark:text-red-300">Agent unavailable: {ag.error}</div>{/if}
						{#if ag.disabled}<div>The agent is disabled in the ruleset (copilot_applicability.agent_enabled).</div>{/if}
						<div class="tabular-nums">
							{ag.rows ?? 0} row{ag.rows === 1 ? '' : 's'} waiting · {ag.calls ?? 0} call{ag.calls === 1 ? '' : 's'} · {ag.cache_hits ?? 0} from cache{ag.skipped_budget ? ` · ${ag.skipped_budget} skipped by the budget` : ''}{ag.failed ? ` · ${ag.failed} failed` : ''}
						</div>
						{#if ag.decided && Object.keys(ag.decided).length}
							<div class="mt-1 flex flex-wrap gap-2">
								Decided:
								{#each Object.entries(ag.decided) as [a, n] (a)}<span>{actionMeta(a).label} <span class="tabular-nums">{n}</span></span>{/each}
							</div>
						{/if}
					{:else}
						<div>Rules re-applied to {runResult.requirements?.toLocaleString() ?? 'all'} requirements.</div>
					{/if}
				</div>
			{/if}
		</section>
	{/if}
</div>
