<script lang="ts">
	// Spec check: every workbook row (e.g. a piping MTO) checked against the specification table of the evidence
	// pack. 1) the agent proposes the mapping (spec columns, class pattern, workbook item -> spec item types; about a
	// minute), 2) the engineer reviews and approves it (HITL), 3) the deterministic check runs (seconds), 4) the
	// findings, with "Show in workbook" (?tab=workbook&sheet=…&cell=…) and the spec page in the page viewer.
	// Status labels and colours come from the API's `display` config; nothing here encodes them.
	import { onMount } from 'svelte';
	import {
		EidosApiError,
		approveSpecMapping,
		copilotUnavailable,
		getSpecCheck,
		listSpecFindings,
		proposeSpecMapping,
		runSpecCheck,
		type SpecCheckState,
		type SpecFinding,
		type SpecMapping,
		type WorkbookDetail,
		type WorkbookSchemaProposal
	} from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Modal from '$lib/components/ui/Modal.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Unavailable from './Unavailable.svelte';
	import { dropWorkbookSheets } from './sheetStore';
	import { btn, btnPrimary, card, input, specPageHref } from './util';
	import { cssColor, fmtValue, fmtWhen, humanize } from './viewerUtil';

	let {
		workbook,
		onOpenCell
	}: {
		workbook: WorkbookDetail;
		/** Open the workbook tab at a sheet and cell. */
		onOpenCell: (sheet: string, cell: string) => void;
	} = $props();

	type Busy = 'propose' | 'approve' | 'run' | null;

	let st = $state<SpecCheckState | null>(null);
	let loading = $state(true);
	let unavailable = $state(false);
	let loadError = $state('');
	let busy = $state<Busy>(null);
	let actionError = $state('');

	// propose
	let provider = $state('');
	let proposeStart = $state(0);
	let now = $state(Date.now());

	// approve (HITL)
	let approveOpen = $state(false);
	let note = $state('');
	let runAfter = $state(true);

	// findings
	const ALL = '__all__';
	const NOT_OK = '__not_ok__';
	const LIMIT = 200;
	let findings = $state<SpecFinding[]>([]);
	let findingsLoading = $state(false);
	let findingsError = $state('');
	let statusFilter = $state(NOT_OK);
	let sheetFilter = $state('');
	let q = $state('');
	let offset = $state(0);

	const load = async () => {
		try {
			st = await getSpecCheck(workbook.id);
			loadError = '';
		} catch (e) {
			if (copilotUnavailable(e)) unavailable = true;
			else loadError = (e as Error).message;
		} finally {
			loading = false;
		}
	};

	const loadFindings = async () => {
		findingsLoading = true;
		try {
			findings = await listSpecFindings(workbook.id);
			findingsError = '';
		} catch (e) {
			findingsError = (e as Error).message;
		} finally {
			findingsLoading = false;
		}
	};

	onMount(async () => {
		await load();
		if (st?.result) loadFindings();
	});

	// elapsed time while the agent proposes (the call takes about a minute)
	$effect(() => {
		if (busy !== 'propose') return;
		const t = setInterval(() => (now = Date.now()), 1000);
		return () => clearInterval(t);
	});
	const elapsed = $derived.by(() => {
		const s = Math.max(0, Math.round((now - proposeStart) / 1000));
		return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
	});

	const errText = (e: unknown) => (e instanceof EidosApiError || e instanceof Error ? e.message : String(e));

	// ----------------------------------------------------------------------------------- actions
	const doPropose = async () => {
		busy = 'propose';
		actionError = '';
		proposeStart = Date.now();
		now = proposeStart;
		try {
			const p = await proposeSpecMapping(workbook.id, provider.trim() ? { reasoning_provider: provider.trim() } : {});
			await load();
			if (p.errors.length) toast.info(`Mapping proposed with ${p.errors.length} issue${p.errors.length === 1 ? '' : 's'} to review.`);
			else toast.success('Mapping proposed: review it, then approve.');
		} catch (e) {
			actionError = copilotUnavailable(e) ? 'The spec check is not available on this server yet.' : errText(e);
		} finally {
			busy = null;
		}
	};

	const doRun = async () => {
		busy = 'run';
		actionError = '';
		try {
			const s = await runSpecCheck(workbook.id);
			// cached sheets of the workbook viewer hold the previous markers: fetch them anew next time
			dropWorkbookSheets(workbook.id);
			await load();
			await loadFindings();
			offset = 0;
			const bad = Object.entries(s.status ?? {})
				.filter(([k]) => k !== 'ok')
				.reduce((a, [, n]) => a + (Number(n) || 0), 0);
			toast.success(`Checked ${s.rows.toLocaleString()} rows: ${bad.toLocaleString()} need attention.`);
		} catch (e) {
			actionError = errText(e);
		} finally {
			busy = null;
		}
	};

	const doApprove = async () => {
		approveOpen = false;
		busy = 'approve';
		actionError = '';
		try {
			// approve exactly what was reviewed: the API approves its latest proposal, so make sure it is this one
			const reviewed = m?.profile_id;
			const fresh = await getSpecCheck(workbook.id);
			if (fresh.mapping?.profile_id !== reviewed) {
				st = fresh;
				actionError = 'The mapping changed since you reviewed it (a newer proposal exists). Review it again, then approve.';
				busy = null;
				return;
			}
			await approveSpecMapping(workbook.id, { profile_id: reviewed, ...(note.trim() ? { note: note.trim() } : {}) });
			note = '';
			await load();
			toast.success('Spec mapping approved.');
		} catch (e) {
			actionError = errText(e);
			busy = null;
			return;
		}
		busy = null;
		if (runAfter) await doRun();
	};

	// ----------------------------------------------------------------------------------- state
	const m = $derived(st?.mapping ?? null);
	const mapping = $derived<SpecMapping | null>(m?.mapping ?? null);
	const isProposed = $derived(m?.status === 'proposed');
	const summary = $derived(st?.result?.summary ?? null);
	const display = $derived(st?.display ?? {});
	const canRun = $derived(!!st?.approved);
	/** The result was made with another mapping than the approved one shown. */
	const staleResult = $derived(
		!!summary && !!m && m.status === 'approved' && !!summary.mapping_profile && summary.mapping_profile !== m.profile_id
	);

	const dispLabel = (s: string) => display[s]?.label || humanize(s);
	const dispColor = (s: string) => cssColor(display[s]?.color ?? null);
	const statusOrder = $derived.by(() => {
		const keys = Object.keys(display);
		for (const k of Object.keys(summary?.status ?? {})) if (!keys.includes(k)) keys.push(k);
		return keys;
	});

	const norm = (x: string) => x.toUpperCase().split(/\s+/).filter(Boolean).join(' ');
	const noSize = $derived(new Set((mapping?.no_size_check ?? []).map(norm)));

	type ItemRow = { item: string; targets: string[]; reason: string; rows: number | null; classes: string[]; sizeOff: boolean; mapped: boolean };
	const itemRows = $derived.by((): ItemRow[] => {
		// the check matches items case- and space-insensitively: merge the mapping's and the workbook's spellings
		const map = mapping?.item_map ?? {};
		const reasons = mapping?.item_reasons ?? {};
		const wi = m?.workbook_items ?? {};
		const byKey = new Map<string, ItemRow>();
		const row = (name: string) => {
			const k = norm(name);
			let r = byKey.get(k);
			if (!r) {
				r = { item: name, targets: [], reason: '', rows: null, classes: [], sizeOff: noSize.has(k), mapped: false };
				byKey.set(k, r);
			}
			return r;
		};
		for (const [name, info] of Object.entries(wi)) {
			const r = row(name);
			r.rows = (r.rows ?? 0) + (Number(info?.rows) || 0);
			r.classes = [...new Set([...r.classes, ...(info?.classes ?? [])])];
		}
		for (const [name, targets] of Object.entries(map)) {
			const r = row(name);
			r.targets = [...new Set([...r.targets, ...targets])];
			r.mapped = r.targets.length > 0;
			if (reasons[name]) r.reason = reasons[name];
		}
		return [...byKey.values()]
			.sort((a, b) => Number(b.mapped) - Number(a.mapped) || (b.rows ?? 0) - (a.rows ?? 0) || a.item.localeCompare(b.item));
	});
	const unmapped = $derived(itemRows.filter((r) => !r.mapped));

	const specColumns = $derived.by(() => {
		const s = mapping?.spec;
		if (!s) return [];
		return [
			{ k: 'Item', v: s.item_field },
			{ k: 'Size', v: s.low_field || s.high_field ? `${s.low_field ?? '?'} – ${s.high_field ?? '?'}` : '' },
			{ k: 'Schedule', v: s.schedule_field },
			{ k: 'Material', v: s.material_field },
			{ k: 'Description', v: s.description_field },
			{ k: 'Standard', v: s.standard_field },
			{ k: 'Code', v: s.code_field }
		];
	});
	const attrRows = $derived(
		Object.entries(mapping?.attributes ?? {}).map(([k, v]) => ({ k: humanize(k), v: v ? String(v) : '' }))
	);

	const mismatchChecks = $derived(
		Object.entries(summary?.mismatch_checks ?? {})
			.map(([k, n]) => ({ k, n: Number(n) || 0 }))
			.sort((a, b) => b.n - a.n)
	);
	const mismatchMax = $derived(Math.max(1, ...mismatchChecks.map((x) => x.n)));

	// ----------------------------------------------------------------------------------- findings view
	const sheets = $derived([...new Set(findings.map((f) => f.sheet).filter(Boolean))]);
	const filtered = $derived.by(() => {
		const t = q.trim().toLowerCase();
		return findings.filter((f) => {
			if (statusFilter === NOT_OK ? f.status === 'ok' : statusFilter !== ALL && f.status !== statusFilter) return false;
			if (sheetFilter && f.sheet !== sheetFilter) return false;
			if (!t) return true;
			return [f.row, f.item, f.class, fmtValue(f.size), f.finding, f.reason, ...(f.notes ?? [])]
				.map((x) => String(x ?? '').toLowerCase())
				.some((x) => x.includes(t));
		});
	});
	const shown = $derived(filtered.slice(offset, offset + LIMIT));
	const countOf = (s: string) =>
		s === ALL ? findings.length : s === NOT_OK ? findings.filter((f) => f.status !== 'ok').length : findings.filter((f) => f.status === s).length;

	const setStatus = (s: string) => {
		statusFilter = s;
		offset = 0;
	};

	/** The row's description cell from the approved schema (column letter), else column A. */
	const approvedSchema = $derived.by((): WorkbookSchemaProposal | null => {
		const a = (workbook.approved ?? workbook.proposal) as WorkbookSchemaProposal | null | undefined;
		return a && Array.isArray(a.sheets) ? a : null;
	});
	const cellFor = (f: SpecFinding) => {
		const sh = approvedSchema?.sheets.find((s) => s.sheet_name === f.sheet);
		const col = sh?.columns.find((c) => c.role === 'description')?.column ?? '';
		return `${/^[A-Za-z]{1,3}$/.test(col) ? col.toUpperCase() : 'A'}${f.row}`;
	};

	const vids = $derived(m?.version_ids?.length ? m.version_ids : (workbook.evidence_version_ids ?? []));
	const multiVersion = $derived(vids.length > 1);

	const checkText = (v: unknown) => (Array.isArray(v) ? v.map((x) => fmtValue(x)).join(', ') : fmtValue(v));
</script>

{#snippet pill(status: string)}
	{@const c = dispColor(status)}
	<span
		class="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap {c ? '' : 'bg-base-100 dark:bg-base-800'}"
		style={c ? `background:color-mix(in srgb, ${c} 16%, transparent)` : undefined}
	>
		<span class="size-2 shrink-0 rounded-full {c ? '' : 'bg-base-400'}" style={c ? `background:${c}` : undefined} aria-hidden="true"></span>{dispLabel(status)}
	</span>
{/snippet}

<Modal bind:show={approveOpen} title="Approve the spec mapping" size="max-w-lg">
	<div class="space-y-3 text-sm">
		<div class="flex items-start gap-2 rounded-2xl bg-sky-500/10 px-3 py-2 text-sky-800 dark:text-sky-200">
			<Icon name="shield" class="mt-0.5 size-4 shrink-0" />
			<span>
				This is your engineering approval. The check will compare every workbook row with the specification using
				exactly this mapping: the spec columns, the class pattern and which spec item types each workbook item is
				checked against.
			</span>
		</div>
		<ul class="space-y-0.5 text-base-600 dark:text-base-300">
			<li>{itemRows.filter((r) => r.mapped).length} workbook item{itemRows.filter((r) => r.mapped).length === 1 ? '' : 's'} mapped to spec item types</li>
			{#if unmapped.length}
				<li class="text-amber-700 dark:text-amber-300">
					{unmapped.length} item{unmapped.length === 1 ? ' is' : 's are'} not mapped: {unmapped.length === 1 ? 'its rows' : 'their rows'} will be reported as not checkable
				</li>
			{/if}
			{#if noSize.size}<li>{noSize.size} item{noSize.size === 1 ? '' : 's'} without the size-range check</li>{/if}
		</ul>
		{#if m?.errors.length}
			<div class="flex items-start gap-2 rounded-2xl bg-amber-500/10 px-3 py-2 text-amber-800 dark:text-amber-200">
				<Icon name="alert" class="mt-0.5 size-4 shrink-0" />
				<span>The proposal has {m.errors.length} validation issue{m.errors.length === 1 ? '' : 's'}. Approve only if you have checked {m.errors.length === 1 ? 'it' : 'them'}.</span>
			</div>
		{/if}
		<label class="block space-y-1">
			<span class="text-xs text-base-500">Approval note (recorded with the approval)</span>
			<textarea
				bind:value={note}
				rows="3"
				class="w-full rounded-2xl border border-base-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-base-400 dark:border-base-750"
				placeholder="e.g. Bolts checked without size range; gaskets follow the flange class"
			></textarea>
		</label>
		<label class="flex items-center gap-2 text-sm">
			<input type="checkbox" bind:checked={runAfter} class="size-4 accent-base-900 dark:accent-base-0" />
			Run the check right after approval
		</label>
	</div>
	{#snippet footer()}
		<button class={btn} onclick={() => (approveOpen = false)}>Cancel</button>
		<button class={btnPrimary} onclick={doApprove}><Icon name="shield" class="size-4" />Approve as engineer</button>
	{/snippet}
</Modal>

<div class="space-y-4 pt-3">
	{#if loading}
		<div class="py-16"><Spinner className="size-5" /></div>
	{:else if unavailable}
		<Unavailable
			title="The spec check is not available yet"
			message="The specification check endpoints of the BOQ Copilot are not enabled on this server yet."
			icon="shield"
		/>
	{:else}
		{#if loadError}
			<div class="rounded-2xl bg-red-500/10 px-4 py-2.5 text-sm text-red-700 dark:text-red-300">{loadError}</div>
		{/if}

		<!-- state + actions -->
		<section class={card} aria-labelledby="spec-state">
			<div class="flex flex-wrap items-start gap-3">
				<div class="min-w-0 flex-1">
					<div class="flex flex-wrap items-center gap-2">
						<h2 id="spec-state" class="text-[15px] font-semibold">Specification check</h2>
						{#if !m}
							<span class="rounded-full bg-base-100 px-2 py-0.5 text-xs text-base-600 dark:bg-base-800 dark:text-base-300">No mapping yet</span>
						{:else if isProposed}
							<span class="rounded-full bg-amber-500/15 px-2 py-0.5 text-xs font-medium text-amber-800 dark:text-amber-200">Proposed · waiting for your approval</span>
						{:else}
							<span class="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-xs font-medium text-emerald-700 dark:text-emerald-300"><Icon name="shield" class="size-3.5" />Approved by engineer</span>
						{/if}
						{#if isProposed && st?.approved}
							<span class="rounded-full bg-base-100 px-2 py-0.5 text-xs text-base-600 dark:bg-base-800 dark:text-base-300" title="Run uses the previously approved mapping until you approve this proposal">an earlier mapping is approved</span>
						{/if}
					</div>
					<p class="mt-1 text-sm text-base-500">
						Each workbook row is compared with the specification table in the evidence: class, size range, material,
						rating/schedule, end/face and standard.
					</p>
					<div class="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-base-500">
						{#if m}
							<span>Mapping v{m.version}</span>
							{#if m.model}<span>model {m.model}</span>{/if}
							{#if m.repaired}<span title="The agent's first answer was invalid and was repaired">repaired</span>{/if}
							{#if mapping?.spec?.document}<span>spec: {mapping.spec.document}</span>{/if}
						{/if}
						<span>
							{#if summary?.checked_at}Last check {fmtWhen(summary.checked_at)}{:else}Not checked yet{/if}
						</span>
					</div>
				</div>
				<div class="flex flex-wrap items-center gap-2">
					<button class={btn} disabled={!!busy} onclick={doPropose} title="Ask the agent to map the specification table (about a minute)">
						{#if busy === 'propose'}<Spinner className="size-3.5" />{:else}<Icon name="sparkle" class="size-4" />{/if}{m ? 'Re-propose mapping' : 'Propose mapping'}
					</button>
					<button
						class={btnPrimary}
						disabled={!!busy || !isProposed || !mapping}
						title={!m ? 'Propose a mapping first' : !isProposed ? 'This mapping is already approved' : 'Review the mapping below, then approve it'}
						onclick={() => (approveOpen = true)}
					>
						{#if busy === 'approve'}<Spinner className="size-3.5" />{:else}<Icon name="shield" class="size-4" />{/if}Approve mapping…
					</button>
					<button class={canRun ? btnPrimary : btn} disabled={!!busy || !canRun} title={canRun ? 'Check every row against the approved mapping (seconds)' : 'Approve a mapping first'} onclick={() => doRun()}>
						{#if busy === 'run'}<Spinner className="size-3.5" />{:else}<Icon name="play" class="size-4" />{/if}{summary ? 'Run check again' : 'Run check'}
					</button>
				</div>
			</div>

			<details class="mt-3 text-sm">
				<summary class="cursor-pointer text-xs text-base-500 select-none hover:text-base-800 dark:hover:text-base-200">Advanced</summary>
				<label class="mt-2 flex flex-wrap items-center gap-2">
					<span class="text-xs text-base-500">Reasoning provider key</span>
					<input class="{input} w-56 font-mono text-xs" bind:value={provider} placeholder="server default" spellcheck="false" aria-label="Reasoning provider key (optional)" disabled={!!busy} />
					<span class="text-xs text-base-400">Optional; used by “Propose mapping”.</span>
				</label>
			</details>

			{#if busy === 'propose'}
				<div class="mt-3 space-y-1.5" role="status" aria-live="polite">
					<div class="flex items-center gap-2 text-sm text-base-600 dark:text-base-300">
						<Spinner className="size-3.5" />The agent is reading the specification tables and the workbook items…
						<span class="ml-auto text-xs text-base-500 tabular-nums">{elapsed} · usually about a minute</span>
					</div>
					<div class="h-1 overflow-hidden rounded-full bg-base-100 dark:bg-base-800">
						<div class="spec-indeterminate h-full w-1/3 rounded-full bg-base-900 dark:bg-base-0"></div>
					</div>
				</div>
			{:else if busy === 'run'}
				<div class="mt-3 flex items-center gap-2 text-sm text-base-600 dark:text-base-300" role="status"><Spinner className="size-3.5" />Checking every row…</div>
			{/if}

			{#if actionError}
				<div class="mt-3 flex items-start gap-2 rounded-2xl bg-red-500/10 px-3 py-2 text-sm text-red-700 dark:text-red-300" role="alert">
					<Icon name="alert" class="mt-0.5 size-4 shrink-0" /><span class="min-w-0 flex-1 break-words whitespace-pre-wrap">{actionError}</span>
					<button class="shrink-0 rounded-lg p-0.5 hover:bg-red-500/10" aria-label="Dismiss" onclick={() => (actionError = '')}><Icon name="x" class="size-3.5" /></button>
				</div>
			{/if}

			{#if m?.errors.length}
				<div class="mt-3 rounded-2xl bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-200">
					<div class="flex items-center gap-1.5 font-medium"><Icon name="alert" class="size-4" />Mapping issues ({m.errors.length})</div>
					<ul class="mt-1 list-disc space-y-0.5 pl-6 text-xs">
						{#each m.errors as e, i (i)}<li class="break-words">{e}</li>{/each}
					</ul>
				</div>
			{/if}
			{#if staleResult}
				<div class="mt-3 rounded-2xl bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">The last check used an earlier mapping. Run the check again to apply the approved one.</div>
			{/if}
		</section>

		<!-- mapping review -->
		{#if mapping}
			<section class={card} aria-labelledby="spec-mapping">
				<div class="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
					<h2 id="spec-mapping" class="text-[15px] font-semibold">Mapping {isProposed ? 'to review' : ''}</h2>
					<span class="text-sm text-base-500">{isProposed ? 'Proposed by the agent: check it before you approve.' : 'Approved: the check uses this mapping.'}</span>
				</div>

				<div class="grid gap-4 lg:grid-cols-2">
					<div>
						<h3 class="mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase">Specification columns</h3>
						<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
							{#each specColumns as c (c.k)}
								<dt class="text-base-500">{c.k}</dt>
								<dd class="break-words">{#if c.v}<span class="font-mono text-xs">{c.v}</span>{:else}<span class="text-base-400">—</span>{/if}</dd>
							{/each}
							<dt class="text-base-500">Class pattern</dt>
							<dd class="break-all"><code class="rounded bg-base-100 px-1 font-mono text-xs dark:bg-base-800">{mapping.spec.class_pattern || '—'}</code></dd>
							<dt class="text-base-500">Pipe items</dt>
							<dd class="flex flex-wrap gap-1">
								{#each mapping.spec.pipe_items ?? [] as p (p)}<span class="rounded-full bg-base-100 px-1.5 text-xs dark:bg-base-800">{p}</span>{:else}<span class="text-base-400">—</span>{/each}
							</dd>
						</dl>
						{#if mapping.spec.headers?.length}
							<details class="mt-2 text-xs">
								<summary class="cursor-pointer text-base-500 select-none">Table headers ({mapping.spec.headers.length})</summary>
								<div class="mt-1 flex flex-wrap gap-1">
									{#each mapping.spec.headers as h, i (i)}<span class="rounded bg-base-100 px-1.5 py-px font-mono dark:bg-base-800">{h}</span>{/each}
								</div>
							</details>
						{/if}
					</div>
					<div>
						<h3 class="mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase">Workbook attributes</h3>
						<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
							{#each attrRows as a (a.k)}
								<dt class="text-base-500">{a.k}</dt>
								<dd class="break-words">{#if a.v}<span class="font-mono text-xs">{a.v}</span>{:else}<span class="text-base-400">not checked</span>{/if}</dd>
							{/each}
						</dl>
						{#if mapping.notes.length}
							<h3 class="mt-3 mb-1 text-xs font-medium tracking-wide text-base-500 uppercase">Agent notes</h3>
							<ul class="list-disc space-y-0.5 pl-5 text-xs text-base-600 dark:text-base-300">
								{#each mapping.notes as n, i (i)}<li>{n}</li>{/each}
							</ul>
						{/if}
					</div>
				</div>

				<h3 class="mt-4 mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase">Workbook items → spec item types</h3>
				<div class="overflow-x-auto rounded-2xl border border-base-200 dark:border-base-800">
					<table class="w-full min-w-[48rem] text-left text-sm">
						<thead class="bg-base-50 text-xs text-base-500 dark:bg-base-850">
							<tr>
								<th class="px-3 py-2 font-normal">Workbook item</th>
								<th class="px-2 py-2 font-normal">Spec item types</th>
								<th class="px-2 py-2 font-normal">Size check</th>
								<th class="px-2 py-2 text-right font-normal">Rows</th>
								<th class="px-2 py-2 font-normal">Classes</th>
								<th class="px-2 py-2 font-normal">Reason</th>
							</tr>
						</thead>
						<tbody>
							{#each itemRows as r (r.item)}
								<tr class="border-t border-base-100 align-top dark:border-base-850 {r.mapped ? '' : 'bg-amber-500/[0.05]'}">
									<td class="px-3 py-2 font-medium">{r.item}</td>
									<td class="px-2 py-2">
										{#if r.mapped}
											<div class="flex flex-wrap gap-1">{#each r.targets as t (t)}<span class="rounded-full bg-sky-500/10 px-1.5 text-xs text-sky-800 dark:text-sky-200">{t}</span>{/each}</div>
										{:else}
											<span class="text-xs text-amber-700 dark:text-amber-300">not mapped (not checkable)</span>
										{/if}
									</td>
									<td class="px-2 py-2 text-xs whitespace-nowrap">
										{#if r.sizeOff}
											<span class="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-1.5 py-px text-amber-800 dark:text-amber-200" title="The row's size is not the spec size (e.g. bolt diameter): the size range is not checked">
												<Icon name="alert" class="size-3" />off
											</span>
										{:else if r.mapped}<span class="text-base-500">on</span>{/if}
									</td>
									<td class="px-2 py-2 text-right text-xs tabular-nums">{r.rows ?? ''}</td>
									<td class="max-w-[14rem] px-2 py-2 text-xs text-base-600 dark:text-base-300" title={r.classes.join(', ')}><div class="line-clamp-2">{r.classes.join(', ')}</div></td>
									<td class="max-w-[24rem] px-2 py-2 text-xs text-base-600 dark:text-base-300">{r.reason}</td>
								</tr>
							{:else}
								<tr><td colspan="6" class="px-3 py-6 text-center text-sm text-base-500">No items in the mapping.</td></tr>
							{/each}
						</tbody>
					</table>
				</div>
			</section>
		{:else if !busy && !m}
			<Unavailable
				title="No spec mapping yet"
				message="Propose a mapping: the agent finds the specification table in the evidence and maps the workbook items to its item types. You review and approve it before any check runs."
				icon="sparkle"
			/>
		{/if}

		<!-- summary -->
		{#if summary}
			<section class={card} aria-labelledby="spec-summary">
				<div class="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
					<h2 id="spec-summary" class="text-[15px] font-semibold">Result</h2>
					<span class="text-sm text-base-500">
						{summary.rows.toLocaleString()} rows checked against {Number(summary.spec_rows ?? 0).toLocaleString()} spec rows{summary.spec_classes.length ? ` in ${summary.spec_classes.length} class${summary.spec_classes.length === 1 ? '' : 'es'}` : ''}
					</span>
				</div>
				<div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
					{#each statusOrder as s (s)}
						{@const c = dispColor(s)}
						<button
							class="flex flex-col items-start gap-0.5 rounded-2xl border px-3 py-2 text-left transition hover:bg-base-50 dark:hover:bg-base-850 {statusFilter === s ? 'border-base-900 dark:border-base-0' : 'border-base-200 dark:border-base-750'}"
							aria-pressed={statusFilter === s}
							title="Show {dispLabel(s)} rows"
							onclick={() => setStatus(statusFilter === s ? NOT_OK : s)}
						>
							<span class="inline-flex items-center gap-1.5 text-xs text-base-500"><span class="size-2 rounded-full {c ? '' : 'bg-base-400'}" style={c ? `background:${c}` : undefined} aria-hidden="true"></span>{dispLabel(s)}</span>
							<span class="text-2xl font-semibold tabular-nums">{(summary.status[s] ?? 0).toLocaleString()}</span>
						</button>
					{/each}
				</div>
				{#if mismatchChecks.length}
					<h3 class="mt-4 mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase">Mismatches by attribute</h3>
					<ul class="space-y-1 text-sm" aria-label="Mismatches by attribute">
						{#each mismatchChecks as x (x.k)}
							<li class="grid grid-cols-[8rem_1fr_3rem] items-center gap-2">
								<span class="truncate text-base-600 dark:text-base-300">{humanize(x.k)}</span>
								<span class="h-2 overflow-hidden rounded-full bg-base-100 dark:bg-base-800">
									<span class="block h-full rounded-full {dispColor('mismatch') ? '' : 'bg-red-500'}" style="width:{(x.n / mismatchMax) * 100}%;{dispColor('mismatch') ? `background:${dispColor('mismatch')}` : ''}"></span>
								</span>
								<span class="text-right text-xs tabular-nums">{x.n.toLocaleString()}</span>
							</li>
						{/each}
					</ul>
				{/if}
				{#if summary.spec_classes.length}
					<details class="mt-3 text-xs">
						<summary class="cursor-pointer text-base-500 select-none">Spec classes found ({summary.spec_classes.length})</summary>
						<div class="mt-1 flex flex-wrap gap-1">{#each summary.spec_classes as c (c)}<span class="rounded bg-base-100 px-1.5 py-px font-mono dark:bg-base-800">{c}</span>{/each}</div>
					</details>
				{/if}
			</section>

			<!-- findings -->
			<section class="space-y-2" aria-labelledby="spec-findings">
				<div class="flex flex-wrap items-center gap-2">
					<h2 id="spec-findings" class="mr-1 text-[15px] font-semibold">Findings</h2>
					<div class="flex flex-wrap gap-1" role="radiogroup" aria-label="Status filter">
						{#each [NOT_OK, ...statusOrder, ALL] as s (s)}
							<button
								role="radio"
								aria-checked={statusFilter === s}
								class="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-sm transition {statusFilter === s
									? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
									: 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'}"
								onclick={() => setStatus(s)}
							>
								{#if s !== NOT_OK && s !== ALL}
									{@const c = dispColor(s)}
									<span class="size-2 rounded-full {c ? '' : 'bg-base-400'}" style={c ? `background:${c}` : undefined} aria-hidden="true"></span>
								{/if}
								{s === NOT_OK ? 'Needs attention' : s === ALL ? 'All' : dispLabel(s)}
								<span class="opacity-60 tabular-nums">{countOf(s)}</span>
							</button>
						{/each}
					</div>
				</div>
				<div class="flex flex-wrap items-center gap-2">
					{#if sheets.length > 1}
						<select class="{input} text-sm" bind:value={sheetFilter} aria-label="Sheet" onchange={() => (offset = 0)}>
							<option value="">All sheets</option>
							{#each sheets as s (s)}<option value={s}>{s}</option>{/each}
						</select>
					{/if}
					<div class="flex w-full items-center gap-2 rounded-full border border-base-200 px-3 py-1.5 sm:w-80 dark:border-base-750">
						<Icon name="search" class="size-4 text-base-400" />
						<input bind:value={q} oninput={() => (offset = 0)} class="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-base-400" placeholder="Filter (row, item, class, finding)" aria-label="Filter findings" />
					</div>
					<div class="ml-auto flex items-center gap-2 text-xs text-base-500">
						{#if findingsLoading}<Spinner className="size-3.5" />{/if}
						{#if multiVersion}<span title="The findings carry a page number only; page links open the first evidence version of the mapping">Spec pages: first evidence version</span>{/if}
					</div>
				</div>

				{#if findingsError}
					<div class="rounded-2xl bg-red-500/10 px-4 py-2.5 text-sm text-red-700 dark:text-red-300">{findingsError} <button class="underline" onclick={loadFindings}>Try again</button></div>
				{/if}

				<div class="overflow-x-auto rounded-2xl border border-base-200 dark:border-base-800">
					<table class="w-full min-w-[64rem] text-left text-sm">
						<thead class="sticky top-0 bg-base-50 text-xs text-base-500 dark:bg-base-850">
							<tr>
								{#if sheets.length > 1}<th class="px-3 py-2 font-normal">Sheet</th>{/if}
								<th class="px-3 py-2 text-right font-normal">Row</th>
								<th class="px-2 py-2 font-normal">Item</th>
								<th class="px-2 py-2 font-normal">Class</th>
								<th class="px-2 py-2 font-normal">Size</th>
								<th class="px-2 py-2 font-normal">Status</th>
								<th class="px-2 py-2 font-normal">Finding</th>
								<th class="px-2 py-2 font-normal">Spec</th>
								<th class="px-2 py-2 font-normal">Notes</th>
								<th class="px-2 py-2 font-normal"><span class="sr-only">Actions</span></th>
							</tr>
						</thead>
						<tbody>
							{#each shown as f (`${f.sheet}|${f.row}`)}
								{@const href = specPageHref(vids, f.spec?.page, `Spec check · ${f.sheet} row ${f.row}`, f.spec?.document_version_id)}
								{@const failed = f.checks.filter((c) => !c.ok)}
								<tr class="border-t border-base-100 align-top dark:border-base-850">
									{#if sheets.length > 1}<td class="max-w-[9rem] truncate px-3 py-2 text-xs text-base-600 dark:text-base-300" title={f.sheet}>{f.sheet}</td>{/if}
									<td class="px-3 py-2 text-right font-mono text-xs tabular-nums">{f.row}</td>
									<td class="px-2 py-2 text-xs">{f.item ?? ''}</td>
									<td class="px-2 py-2 font-mono text-xs whitespace-nowrap">{f.class ?? ''}</td>
									<td class="px-2 py-2 text-xs whitespace-nowrap">{fmtValue(f.size)}</td>
									<td class="px-2 py-2">{@render pill(f.status)}</td>
									<td class="max-w-[28rem] px-2 py-2 text-xs">
										{#if failed.length}
											<ul class="space-y-0.5">
												{#each failed as c, i (i)}
													<li><span class="font-medium">{humanize(c.check)}</span>: workbook <span class="font-mono">{checkText(c.workbook)}</span> vs spec <span class="font-mono">{checkText(c.spec)}</span></li>
												{/each}
											</ul>
										{:else if f.finding}
											<span class="break-words">{f.finding}</span>
										{:else if f.status === 'ok'}
											<span class="text-base-500">{f.checks.length} check{f.checks.length === 1 ? '' : 's'} passed</span>
										{/if}
										{#if f.alternatives}<div class="mt-0.5 text-base-400">{f.alternatives} other candidate spec row{f.alternatives === 1 ? '' : 's'}</div>{/if}
									</td>
									<td class="px-2 py-2 text-xs whitespace-nowrap">
										{#if f.spec?.page && href}
											<a class="inline-flex items-center gap-1 underline-offset-2 hover:underline" {href} target="_blank" rel="noopener" title="Open spec page {f.spec.page}{f.spec.class ? ` (class ${f.spec.class})` : ''} in the page viewer">
												<Icon name="external" class="size-3" />p. {f.spec.page}
											</a>
										{:else if f.spec?.page}p. {f.spec.page}{/if}
									</td>
									<td class="max-w-[16rem] px-2 py-2 text-xs text-base-600 dark:text-base-300">{(f.notes ?? []).join('; ')}</td>
									<td class="px-2 py-2 text-right">
										<button
											class="inline-flex items-center gap-1 rounded-full border border-base-200 px-2 py-0.5 text-xs whitespace-nowrap transition hover:bg-base-50 dark:border-base-750 dark:hover:bg-base-800"
											aria-label="Show {f.sheet} row {f.row} in the workbook"
											onclick={() => onOpenCell(f.sheet, cellFor(f))}
										>
											<Icon name="grid" class="size-3.5" />Show in workbook
										</button>
									</td>
								</tr>
							{:else}
								<tr>
									<td colspan="10" class="px-3 py-10 text-center text-sm text-base-500">
										{#if findingsLoading}Loading…{:else if q.trim()}No findings match the filter.{:else if statusFilter === NOT_OK}Every checked row matches the specification.{:else}No findings with this status.{/if}
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
				{#if filtered.length > LIMIT}
					<div class="flex items-center justify-end gap-2 text-xs text-base-500">
						<span class="tabular-nums">{offset + 1}–{Math.min(offset + LIMIT, filtered.length)} of {filtered.length.toLocaleString()}</span>
						<button class="rounded-lg p-1 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850" aria-label="Previous page" disabled={offset === 0} onclick={() => (offset = Math.max(0, offset - LIMIT))}><Icon name="chevron-left" /></button>
						<button class="rounded-lg p-1 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850" aria-label="Next page" disabled={offset + LIMIT >= filtered.length} onclick={() => (offset += LIMIT)}><Icon name="chevron-right" /></button>
					</div>
				{/if}
			</section>
		{:else if st?.approved}
			<div class="rounded-2xl bg-base-50 px-4 py-3 text-sm text-base-600 dark:bg-base-850 dark:text-base-300">The mapping is approved. Run the check to see the result for every row.</div>
		{/if}
	{/if}
</div>

<style>
	.spec-indeterminate {
		animation: spec-slide 1.4s ease-in-out infinite;
	}
	@keyframes spec-slide {
		0% {
			transform: translateX(-100%);
		}
		100% {
			transform: translateX(300%);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.spec-indeterminate {
			animation: none;
			width: 100%;
			opacity: 0.4;
		}
	}
</style>
