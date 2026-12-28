<script lang="ts">
	// HITL #1 (spec §5): workbook summary, per-sheet schema editor, processing scope, then
	// Propose / Save changes / Approve (with a note) → Normalize, and the requirement counts per sheet.
	import { onMount } from 'svelte';
	import {
		approveSchema,
		copilotUnavailable,
		getProposal,
		listRequirements,
		normalizeWorkbook,
		profileWorkbook,
		proposeSchema,
		saveProposal,
		type SheetSchema,
		type WorkbookDetail,
		type WorkbookSchemaProposal
	} from '$lib/api';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Modal from '$lib/components/ui/Modal.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import SheetSchemaEditor from './SheetSchemaEditor.svelte';
	import RequirementsPreview from './RequirementsPreview.svelte';
	import Unavailable from './Unavailable.svelte';
	import { btn, btnPrimary, card, confidenceTone, fmtConfidence, statusAtLeast } from './util';

	let {
		workbook,
		onRefresh,
		onGoto
	}: {
		workbook: WorkbookDetail;
		onRefresh: () => void | Promise<void>;
		onGoto: (t: 'understanding' | 'run' | 'results' | 'export') => void;
	} = $props();

	type Busy = 'profile' | 'propose' | 'save' | 'approve' | 'normalize' | null;

	let proposal = $state<WorkbookSchemaProposal | null>(null);
	let saved = $state('');
	let loaded = $state(false);
	let loadError = $state('');
	let busy = $state<Busy>(null);
	let selected = $state('');
	let approveOpen = $state(false);
	let note = $state('');
	let normalizeAfter = $state(true);
	let reqCounts = $state<Record<string, number> | null>(null);
	let reqTotal = $state<number | null>(null);
	let reqVersion = $state(0);
	/** Targets switched off by the scope picker, to restore them when the sheet is switched back on. */
	let stash = $state<Record<string, string[]>>({});

	const snap = (p: WorkbookSchemaProposal | null) => (p ? JSON.stringify(p) : '');
	const dirty = $derived(!!proposal && snap(proposal) !== saved);
	const approved = $derived(statusAtLeast(workbook.status, 'approved'));
	const normalized = $derived(statusAtLeast(workbook.status, 'normalized'));

	const asProposal = (x: unknown): WorkbookSchemaProposal | null =>
		x && typeof x === 'object' && Array.isArray((x as WorkbookSchemaProposal).sheets)
			? (x as WorkbookSchemaProposal)
			: null;

	const setProposal = (p: WorkbookSchemaProposal | null) => {
		if (p) p = { ...p, sheets: (p.sheets ?? []).map((s) => ({ ...s, columns: s.columns ?? [] })) };
		proposal = p;
		saved = snap(proposal);
		if (p && !p.sheets.some((s) => s.sheet_name === selected)) selected = p.sheets[0]?.sheet_name ?? '';
	};

	const loadProposal = async () => {
		try {
			const p = (await getProposal(workbook.id)) ?? asProposal(workbook.approved) ?? asProposal(workbook.proposal);
			setProposal(p);
			loadError = '';
		} catch (e) {
			loadError = copilotUnavailable(e) ? '' : (e as Error).message;
			setProposal(asProposal(workbook.approved) ?? asProposal(workbook.proposal));
		} finally {
			loaded = true;
		}
	};

	const loadCounts = async () => {
		const fromDetail = workbook.requirements?.by_sheet ?? workbook.requirement_counts ?? null;
		if (fromDetail && Object.keys(fromDetail).length) {
			reqCounts = fromDetail;
			reqTotal = workbook.requirements?.total ?? Object.values(fromDetail).reduce((a, b) => a + (Number(b) || 0), 0);
			return;
		}
		if (!normalized) return;
		try {
			const all = await listRequirements(workbook.id, { limit: 1 });
			reqTotal = all.total;
			if (all.total === null) {
				// no totals from the API: count one full listing per sheet
				const every = await listRequirements(workbook.id, { limit: 50000 });
				const by: Record<string, number> = {};
				for (const r of every.items) by[r.sheet_name] = (by[r.sheet_name] ?? 0) + 1;
				reqCounts = by;
				reqTotal = every.items.length;
				return;
			}
			const names = (proposal?.sheets ?? []).map((s) => s.sheet_name);
			const out: Record<string, number> = {};
			await Promise.all(
				names.map(async (n) => {
					const r = await listRequirements(workbook.id, { sheet: n, limit: 1 });
					if (r.total !== null) out[n] = r.total;
				})
			);
			reqCounts = out;
		} catch {
			/* counts are optional */
		}
	};

	onMount(async () => {
		await loadProposal();
		loadCounts();
	});

	// --------------------------------------------------------------------------------------- actions
	const fail = (what: string, e: unknown) => {
		if (copilotUnavailable(e)) toast.error(`${what}: this step is not available on the server yet.`);
		else toast.error(`${what}: ${(e as Error).message}`);
	};

	const doProfile = async () => {
		busy = 'profile';
		try {
			await profileWorkbook(workbook.id);
			toast.success('Workbook profiled');
			await onRefresh();
		} catch (e) {
			fail('Profile', e);
		} finally {
			busy = null;
		}
	};

	const doPropose = async () => {
		if (proposal) {
			const ok = await confirmAction({
				title: approved ? 'Propose a new schema?' : 'Replace the current proposal?',
				message: `The schema agent reads the workbook profile again and replaces the proposal shown here${dirty ? ', including your unsaved changes' : ''}.${approved ? ' The approved schema stays until you approve again.' : ''}`,
				confirmLabel: 'Propose',
				danger: false
			});
			if (!ok) return;
		}
		busy = 'propose';
		try {
			const p = await proposeSchema(workbook.id);
			setProposal(p ?? (await getProposal(workbook.id)));
			toast.success('Schema proposed: review each sheet, then approve');
			await onRefresh();
		} catch (e) {
			fail('Propose', e);
		} finally {
			busy = null;
		}
	};

	const doSave = async () => {
		if (!proposal) return;
		busy = 'save';
		try {
			const p = await saveProposal(workbook.id, $state.snapshot(proposal) as WorkbookSchemaProposal);
			setProposal(p);
			toast.success('Changes saved');
		} catch (e) {
			fail('Save', e);
		} finally {
			busy = null;
		}
	};

	const doNormalize = async () => {
		busy = 'normalize';
		try {
			const r = await normalizeWorkbook(workbook.id);
			reqCounts = r.by_sheet;
			reqTotal = r.total;
			reqVersion += 1;
			toast.success(`Normalized: ${r.total ?? 0} requirement${r.total === 1 ? '' : 's'}`);
			await onRefresh();
		} catch (e) {
			fail('Normalize', e);
		} finally {
			busy = null;
		}
	};

	const doApprove = async () => {
		if (!proposal) return;
		approveOpen = false;
		busy = 'approve';
		try {
			const body = $state.snapshot(proposal) as WorkbookSchemaProposal;
			await approveSchema(workbook.id, body, note.trim());
			saved = snap(proposal);
			note = '';
			toast.success('Schema approved');
			await onRefresh();
		} catch (e) {
			fail('Approve', e);
			busy = null;
			return;
		}
		busy = null;
		if (normalizeAfter) await doNormalize();
	};

	// --------------------------------------------------------------------------------------- scope
	const isTargeted = (s: SheetSchema) => s.columns.some((c) => c.target);
	const toggleSheet = (s: SheetSchema, on: boolean) => {
		if (!on) {
			stash = { ...stash, [s.sheet_name]: s.columns.filter((c) => c.target).map((c) => c.column) };
			for (const c of s.columns) c.target = false;
		} else {
			const prev = stash[s.sheet_name];
			const pick = prev?.length
				? (c: SheetSchema['columns'][number]) => prev.includes(c.column)
				: (c: SheetSchema['columns'][number]) =>
						c.role === 'quantity' || c.role === 'dimension' || c.role === 'revision_quantity';
			let n = 0;
			for (const c of s.columns)
				if (pick(c)) {
					c.target = true;
					n++;
				}
			if (!n) {
				selected = s.sheet_name;
				toast.info(`Pick the target columns of “${s.sheet_name}” in the editor below.`);
			}
		}
	};

	const totalTargets = $derived(
		(proposal?.sheets ?? []).reduce((a, s) => a + s.columns.filter((c) => c.target).length, 0)
	);
	const ambiguityCount = $derived(
		(proposal?.sheets ?? []).reduce((a, s) => a + (s.ambiguities?.length ?? 0), 0)
	);
	const selIndex = $derived((proposal?.sheets ?? []).findIndex((s) => s.sheet_name === selected));

	// --------------------------------------------------------------------------------------- profile stats
	const profileSheets = $derived.by(() => {
		const p = workbook.profile as Record<string, unknown> | null | undefined;
		const list = (p?.sheets ?? (p?.body as Record<string, unknown> | undefined)?.sheets) as unknown;
		const out: Record<string, Record<string, unknown>> = {};
		if (Array.isArray(list))
			for (const s of list as Record<string, unknown>[]) {
				const n = String(s.sheet_name ?? s.name ?? '');
				if (n) out[n] = s;
			}
		else if (list && typeof list === 'object') Object.assign(out, list);
		return out;
	});
	const stat = (o: Record<string, unknown> | undefined, keys: string[]): number | null => {
		if (!o) return null;
		for (const k of keys) {
			const v = o[k];
			if (typeof v === 'number') return v;
			if (Array.isArray(v)) return v.length;
			if (v && typeof v === 'object' && typeof (v as { count?: unknown }).count === 'number')
				return (v as { count: number }).count;
		}
		const c = o.counts as Record<string, unknown> | undefined;
		return c && c !== o ? stat(c, keys) : null;
	};

	const sheetRows = $derived.by(() => {
		const names = new Set<string>();
		for (const s of workbook.sheets ?? []) names.add(s.name);
		for (const s of proposal?.sheets ?? []) names.add(s.sheet_name);
		return [...names].map((name) => {
			const raw = (workbook.sheets ?? []).find((s) => s.name === name);
			const sch = proposal?.sheets.find((s) => s.sheet_name === name);
			const pr = profileSheets[name];
			return {
				name,
				dims: raw?.dims ?? (pr?.dims as string | undefined) ?? '',
				type: sch?.table_type ?? (pr?.table_type as string | undefined) ?? (pr?.table_type_guess as string | undefined) ?? '',
				items: stat(pr, ['item_rows', 'items', 'item_count', 'n_items', 'unit_rows']),
				existing: stat(pr, ['existing_values', 'existing', 'existing_count', 'n_existing']),
				formulas: raw?.formulas ?? stat(pr, ['formulas', 'formula_count']),
				merged: raw?.merged ?? stat(pr, ['merged', 'merged_cells', 'merged_count']),
				targets: sch ? sch.columns.filter((c) => c.target).length : null,
				ambiguities: sch?.ambiguities?.length ?? 0,
				confidence: sch?.confidence ?? null,
				reqs: reqCounts?.[name] ?? null
			};
		});
	});
</script>

<Modal bind:show={approveOpen} title="Approve workbook schema" size="max-w-lg">
	<div class="space-y-3 text-sm">
		<p class="text-base-600 dark:text-base-300">
			The approved schema decides which cells become requirements. {totalTargets} target column{totalTargets === 1 ? '' : 's'}
			across {(proposal?.sheets ?? []).filter(isTargeted).length} sheet{(proposal?.sheets ?? []).filter(isTargeted).length === 1 ? '' : 's'}
			will be processed. Existing values and formulas are always kept.
		</p>
		{#if ambiguityCount}
			<div class="flex items-start gap-2 rounded-2xl bg-amber-500/10 px-3 py-2 text-amber-800 dark:text-amber-200">
				<Icon name="alert" class="mt-0.5 size-4 shrink-0" />
				<span>{ambiguityCount} ambiguit{ambiguityCount === 1 ? 'y is' : 'ies are'} still listed. Make sure each one is resolved by your mapping.</span>
			</div>
		{/if}
		<label class="block space-y-1">
			<span class="text-xs text-base-500">Approval note (recorded with the approval)</span>
			<textarea
				bind:value={note}
				rows="3"
				class="w-full rounded-2xl border border-base-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-base-400 dark:border-base-750"
				placeholder="e.g. Unit in column C; GI totals stay formulas; only location columns in scope"
			></textarea>
		</label>
		<label class="flex items-center gap-2 text-sm">
			<input type="checkbox" bind:checked={normalizeAfter} class="size-4 accent-base-900 dark:accent-base-0" />
			Normalize into requirements right after approval
		</label>
	</div>
	{#snippet footer()}
		<button class={btn} onclick={() => (approveOpen = false)}>Cancel</button>
		<button class={btnPrimary} onclick={doApprove}><Icon name="check" class="size-4" />Approve</button>
	{/snippet}
</Modal>

<div class="space-y-4 pt-2">
	{#if !loaded}
		<div class="py-16"><Spinner className="size-5" /></div>
	{:else}
		<!-- action bar -->
		<div class="sticky top-0 z-10 -mx-1 flex flex-wrap items-center gap-2 bg-base-0/90 px-1 py-2 backdrop-blur dark:bg-base-900/90">
			<div class="min-w-0 flex-1 text-sm">
				{#if busy === 'propose'}
					<span class="inline-flex items-center gap-2 text-base-600 dark:text-base-300"><Spinner className="size-3.5" />The schema agent is reading the workbook profile…</span>
				{:else if busy === 'normalize'}
					<span class="inline-flex items-center gap-2 text-base-600 dark:text-base-300"><Spinner className="size-3.5" />Normalizing into requirements…</span>
				{:else if !proposal}
					<span class="text-base-500">No schema proposal yet.</span>
				{:else if dirty && approved}
					<span class="text-amber-700 dark:text-amber-300">You changed the approved schema. Approve again, then normalize.</span>
				{:else if dirty}
					<span class="text-amber-700 dark:text-amber-300">Unsaved changes.</span>
				{:else if normalized}
					<span class="text-emerald-700 dark:text-emerald-300">Approved and normalized{reqTotal !== null ? `: ${reqTotal.toLocaleString()} requirements` : ''}.</span>
				{:else if approved}
					<span class="text-emerald-700 dark:text-emerald-300">Schema approved. Normalize to create the requirements.</span>
				{:else}
					<span class="text-base-600 dark:text-base-300">Review each sheet, set the scope, then approve.</span>
				{/if}
			</div>
			{#if workbook.status === 'uploaded'}
				<button class={btn} disabled={!!busy} onclick={doProfile} title="Read the structure deterministically (no model call)">
					{#if busy === 'profile'}<Spinner className="size-3.5" />{:else}<Icon name="search" class="size-4" />{/if}Profile
				</button>
			{/if}
			<button class={btn} disabled={!!busy} onclick={doPropose} title="Ask the schema agent for a proposal">
				<Icon name="sparkle" class="size-4" />{proposal ? 'Re-propose' : 'Propose schema'}
			</button>
			<button class={btn} disabled={!!busy || !dirty} onclick={doSave}>
				{#if busy === 'save'}<Spinner className="size-3.5" />{:else}<Icon name="check" class="size-4" />{/if}Save changes
			</button>
			<button
				class={btnPrimary}
				disabled={!!busy || !proposal || !totalTargets || (approved && !dirty)}
				title={!totalTargets ? 'Select at least one target column' : approved && !dirty ? 'Already approved' : ''}
				onclick={() => (approveOpen = true)}
			>
				{#if busy === 'approve'}<Spinner className="size-3.5" />{:else}<Icon name="shield" class="size-4" />{/if}Approve…
			</button>
			<button class={btn} disabled={!!busy || !approved || dirty} onclick={doNormalize} title={dirty ? 'Approve your changes first' : 'Create one requirement per row × target column'}>
				<Icon name="list" class="size-4" />{normalized ? 'Re-normalize' : 'Normalize'}
			</button>
			{#if normalized}
				<button class={btn} onclick={() => onGoto('run')}>Run<Icon name="arrow-right" class="size-4" /></button>
			{/if}
		</div>

		{#if loadError}
			<div class="rounded-2xl bg-red-500/10 px-4 py-2.5 text-sm text-red-700 dark:text-red-300">{loadError}</div>
		{/if}

		<!-- workbook summary -->
		<section class={card} aria-labelledby="cop-summary">
			<div class="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
				<h2 id="cop-summary" class="text-[15px] font-semibold">Workbook understanding</h2>
				{#if proposal}
					<span class="text-sm text-base-500">
						{[proposal.workbook_type?.replace(/_/g, ' '), proposal.discipline, proposal.model ? `model ${proposal.model}` : '', proposal.prompt_version ? `prompt v${proposal.prompt_version}` : '']
							.filter(Boolean)
							.join(' · ')}
					</span>
				{/if}
			</div>
			{#if proposal?.summary}
				<p class="mb-3 text-sm text-base-700 dark:text-base-300">{proposal.summary}</p>
			{/if}
			<div class="overflow-x-auto">
				<table class="w-full min-w-[52rem] text-left text-sm">
					<thead class="text-xs text-base-500">
						<tr class="border-b border-base-150 dark:border-base-800">
							<th class="py-2 pr-3 font-normal">Sheet</th>
							<th class="px-2 py-2 font-normal">Table type</th>
							<th class="px-2 py-2 font-normal">Range</th>
							<th class="px-2 py-2 text-right font-normal">Items</th>
							<th class="px-2 py-2 text-right font-normal">Existing values</th>
							<th class="px-2 py-2 text-right font-normal">Formulas</th>
							<th class="px-2 py-2 text-right font-normal">Merged</th>
							<th class="px-2 py-2 text-right font-normal">Targets</th>
							<th class="px-2 py-2 text-right font-normal">Confidence</th>
							<th class="px-2 py-2 text-right font-normal">Requirements</th>
						</tr>
					</thead>
					<tbody>
						{#each sheetRows as r (r.name)}
							<tr class="border-b border-base-100 last:border-0 dark:border-base-850">
								<td class="py-2 pr-3">
									{#if proposal?.sheets.some((s) => s.sheet_name === r.name)}
										<button class="font-medium hover:underline" onclick={() => (selected = r.name)}>{r.name}</button>
									{:else}
										<span class="font-medium">{r.name}</span>
									{/if}
									{#if r.ambiguities}
										<span class="ml-1 rounded-full bg-amber-500/15 px-1.5 text-[11px] text-amber-700 dark:text-amber-300" title="Ambiguities to review">{r.ambiguities}</span>
									{/if}
								</td>
								<td class="px-2 py-2 text-base-600 dark:text-base-300">{r.type.replace(/_/g, ' ') || '–'}</td>
								<td class="px-2 py-2 font-mono text-xs text-base-500">{r.dims || '–'}</td>
								<td class="px-2 py-2 text-right tabular-nums">{r.items ?? '–'}</td>
								<td class="px-2 py-2 text-right tabular-nums">{r.existing ?? '–'}</td>
								<td class="px-2 py-2 text-right tabular-nums">{r.formulas ?? '–'}</td>
								<td class="px-2 py-2 text-right tabular-nums">{r.merged ?? '–'}</td>
								<td class="px-2 py-2 text-right tabular-nums">{r.targets ?? '–'}</td>
								<td class="px-2 py-2 text-right tabular-nums {confidenceTone(r.confidence)}">{fmtConfidence(r.confidence) || '–'}</td>
								<td class="px-2 py-2 text-right font-medium tabular-nums">{r.reqs ?? '–'}</td>
							</tr>
						{:else}
							<tr><td colspan="10" class="py-6 text-center text-xs text-base-500">No sheet information yet. Profile the workbook or propose a schema.</td></tr>
						{/each}
					</tbody>
				</table>
			</div>
			<ul class="mt-3 grid gap-1 text-xs text-base-500 sm:grid-cols-2">
				<li class="flex items-center gap-1.5"><Icon name="check" class="size-3.5 text-emerald-500" />Existing quantities and formulas are preserved</li>
				<li class="flex items-center gap-1.5"><Icon name="check" class="size-3.5 text-emerald-500" />Queries are generated only for approved target cells</li>
			</ul>
		</section>

		{#if !proposal}
			<Unavailable
				title="No schema proposal yet"
				message="Propose a schema: the agent reads the deterministic profile and suggests table types, column roles, targets and hierarchy rules for each sheet. You review and approve it here."
				icon="sparkle"
			/>
		{:else}
			<!-- scope -->
			<section class={card} aria-labelledby="cop-scope">
				<h2 id="cop-scope" class="text-[15px] font-semibold">Processing scope</h2>
				<p class="mb-3 text-sm text-base-500">Choose the sheets and the blank target columns to fill. Nothing outside this scope gets a query.</p>
				<div class="space-y-2">
					{#each proposal.sheets as s (s.sheet_name)}
						{@const on = isTargeted(s)}
						{@const targetable = s.columns.filter((c) => c.role !== 'ignore' && (c.target || ['quantity', 'dimension', 'revision_quantity', 'amount', 'total', 'contingency'].includes(c.role)))}
						<div class="rounded-2xl border border-base-100 px-3 py-2 dark:border-base-850 {on ? '' : 'opacity-70'}">
							<div class="flex flex-wrap items-center gap-2">
								<label class="flex items-center gap-2 text-sm font-medium">
									<input
										type="checkbox"
										class="size-4 accent-sky-600"
										checked={on}
										disabled={!!busy}
										onchange={(e) => toggleSheet(s, e.currentTarget.checked)}
									/>
									{s.sheet_name}
								</label>
								<span class="text-xs text-base-500">{s.table_type.replace(/_/g, ' ')} · {s.columns.filter((c) => c.target).length} target{s.columns.filter((c) => c.target).length === 1 ? '' : 's'}</span>
								<button class="ml-auto text-xs text-base-500 hover:text-base-900 hover:underline dark:hover:text-base-0" onclick={() => (selected = s.sheet_name)}>Edit mapping</button>
							</div>
							{#if targetable.length}
								<div class="mt-2 flex flex-wrap gap-1" role="group" aria-label="Target columns of {s.sheet_name}">
									{#each targetable as c (c.column)}
										<button
											class="rounded-full border px-2 py-0.5 text-xs transition {c.target
												? 'border-sky-500/40 bg-sky-500/10 text-sky-800 dark:text-sky-200'
												: 'border-base-200 text-base-500 hover:bg-base-50 dark:border-base-750 dark:hover:bg-base-850'}"
											aria-pressed={c.target}
											disabled={!!busy}
											title={c.header ?? ''}
											onclick={() => (c.target = !c.target)}
										>
											<span class="font-mono">{c.column}</span>
											{c.dimension_label || c.header || c.role.replace(/_/g, ' ')}
										</button>
									{/each}
								</div>
							{/if}
						</div>
					{/each}
				</div>
			</section>

			<!-- per-sheet editor -->
			<section class={card} aria-labelledby="cop-editor">
				<div class="mb-3 flex flex-wrap items-center gap-2">
					<h2 id="cop-editor" class="text-[15px] font-semibold">Sheet schema</h2>
					<div class="flex flex-wrap gap-1" role="tablist" aria-label="Sheets">
						{#each proposal.sheets as s (s.sheet_name)}
							<button
								role="tab"
								aria-selected={selected === s.sheet_name}
								class="inline-flex items-center gap-1 rounded-full px-3 py-1 text-sm transition {selected === s.sheet_name
									? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
									: 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'}"
								onclick={() => (selected = s.sheet_name)}
							>
								{s.sheet_name}
								{#if s.ambiguities?.length}<span class="size-1.5 rounded-full bg-amber-500" title="Has ambiguities"></span>{/if}
							</button>
						{/each}
					</div>
				</div>
				{#if selIndex >= 0}
					{#key selected}
						<SheetSchemaEditor bind:sheet={proposal.sheets[selIndex]} disabled={!!busy} />
					{/key}
				{/if}
			</section>
		{/if}

		{#if normalized || reqTotal !== null}
			<section class={card} aria-label="Requirements">
				<RequirementsPreview
					workbookId={workbook.id}
					sheets={(proposal?.sheets ?? []).map((s) => s.sheet_name)}
					version={reqVersion}
				/>
			</section>
		{/if}
	{/if}
</div>
