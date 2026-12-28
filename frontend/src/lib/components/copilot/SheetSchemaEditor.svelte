<script lang="ts">
	// HITL #1 editor for one SheetSchema: table type, header/data rows, repeated headers, unit column, hierarchy,
	// and the column-role table (role, attribute / dimension label, target flag, column semantics, the agent's
	// reason). Column semantics (meaning, attribute role, derived-from, evidence / calculation needs) are computed
	// from the sheet's own rows; the engineer can change an attribute column's role (semantics.source = engineer).
	import {
		COLUMN_ROLES,
		TABLE_TYPES,
		type AttributeRoleName,
		type ColumnRole,
		type ColumnSemantics,
		type SheetSchema
	} from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';
	import { fmtConfidence, confidenceTone, formatIntList, input, parseIntList } from './util';

	let { sheet = $bindable(), disabled = false }: { sheet: SheetSchema; disabled?: boolean } = $props();

	const uid = $props.id();

	const colIndex = (c: string) =>
		c
			.toUpperCase()
			.split('')
			.reduce((n, ch) => n * 26 + (ch.charCodeAt(0) - 64), 0);

	let showIgnored = $state(true);
	let q = $state('');
	let newCol = $state('');

	const cols = $derived(
		[...(sheet.columns ?? [])]
			.map((c, i) => ({ c, i }))
			.sort((a, b) => colIndex(a.c.column) - colIndex(b.c.column))
			.filter(({ c }) => showIgnored || c.role !== 'ignore')
			.filter(
				({ c }) =>
					!q.trim() ||
					`${c.column} ${c.header ?? ''} ${c.role} ${c.dimension_label ?? ''} ${c.attribute ?? ''}`
						.toLowerCase()
						.includes(q.trim().toLowerCase())
			)
	);
	const targetCount = $derived((sheet.columns ?? []).filter((c) => c.target).length);
	const letters = $derived(
		[...(sheet.columns ?? [])].map((c) => c.column).sort((a, b) => colIndex(a) - colIndex(b))
	);

	const isDim = (r: string) => r === 'dimension' || r === 'revision_quantity';
	const TARGETABLE = ['quantity', 'dimension', 'revision_quantity', 'amount', 'total', 'contingency', 'attribute'];

	const hierarchyMode = $derived(String(sheet.hierarchy?.mode ?? ''));
	const headingRule = $derived(sheet.hierarchy?.heading_rule);
	const otherHierarchy = $derived(
		Object.fromEntries(Object.entries(sheet.hierarchy ?? {}).filter(([k]) => k !== 'mode' && k !== 'heading_rule'))
	);
	const setHierarchy = (k: string, v: unknown) => {
		const h = { ...(sheet.hierarchy ?? {}) };
		if (v === '' || v === null || v === undefined) delete h[k];
		else h[k] = v;
		sheet.hierarchy = h;
	};

	const setRole = (c: ColumnRole, role: string) => {
		c.role = role as ColumnRole['role'];
		if (role === 'ignore') c.target = false;
		if (!isDim(role)) c.dimension_kind = null;
		if (role !== 'attribute') c.attribute = null;
	};

	const addColumn = () => {
		const L = newCol.trim().toUpperCase();
		if (!/^[A-Z]{1,3}$/.test(L)) return;
		if ((sheet.columns ?? []).some((c) => c.column === L)) {
			q = L;
			newCol = '';
			return;
		}
		sheet.columns = [
			...(sheet.columns ?? []),
			{ column: L, role: 'ignore', header: null, header_cells: [], target: false, reason: 'Added by reviewer' }
		];
		newCol = '';
	};
	const removeColumn = (i: number) => {
		sheet.columns = sheet.columns.filter((_, j) => j !== i);
	};
	const targetAllDimensions = (on: boolean) => {
		for (const c of sheet.columns ?? []) if (isDim(c.role)) c.target = on;
	};

	// attribute columns: identity (must match evidence) / specification (checked, never filters) / consistency
	// (agrees with another column) / context (same everywhere) / scope (narrows what is counted)
	const EDITABLE_ROLES: AttributeRoleName[] = ['identity', 'specification', 'consistency', 'context', 'scope'];
	const ROLE_HELP: Record<string, string> = {
		identity: 'Identifies the item: evidence must match it',
		specification: 'Describes the item: checked against the specification, never filters evidence',
		consistency: 'Determined by another column: disagreements are flagged, never filtered on',
		context: 'Same value on every row',
		scope: 'Remarks that narrow what is counted (HOLD, transferred …)',
		target: 'Cell to be answered',
		derived: 'Computed from other cells'
	};
	const ROLE_TONE: Record<string, string> = {
		identity: 'bg-sky-500/10 text-sky-800 dark:text-sky-200',
		specification: 'bg-violet-500/10 text-violet-800 dark:text-violet-200',
		consistency: 'bg-amber-500/10 text-amber-800 dark:text-amber-200',
		scope: 'bg-rose-500/10 text-rose-800 dark:text-rose-200',
		target: 'bg-emerald-500/10 text-emerald-800 dark:text-emerald-200'
	};
	const roleTone = (r?: string | null) => ROLE_TONE[r ?? ''] ?? 'bg-base-100 text-base-600 dark:bg-base-850 dark:text-base-300';
	const semCount = $derived((sheet.columns ?? []).filter((c) => c.semantics).length);

	const setAttributeRole = (c: ColumnRole, role: string) => {
		const prev: ColumnSemantics = c.semantics ?? {};
		c.semantics = { ...prev, attribute_role: role as AttributeRoleName, source: 'engineer' };
	};
	// back to the computed semantics: recomputed from the rows when the schema is saved / approved
	const resetSemantics = (c: ColumnRole) => {
		if (c.semantics) c.semantics = { ...c.semantics, source: 'computed' };
	};

	const sel = `${input} w-full`;
</script>

<div class="space-y-4">
	{#if sheet.ambiguities?.length}
		<div class="space-y-1.5" role="list" aria-label="Ambiguities">
			{#each sheet.ambiguities as a, i (i)}
				<div role="listitem" class="flex items-start gap-2 rounded-2xl bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-200">
					<Icon name="alert" class="mt-0.5 size-4 shrink-0" />
					<span>{a}</span>
				</div>
			{/each}
		</div>
	{/if}

	<!-- structure -->
	<div class="grid grid-cols-2 gap-3 md:grid-cols-4">
		<label class="space-y-1 text-xs text-base-500">
			<span>Table type</span>
			<select class={sel} bind:value={sheet.table_type} {disabled}>
				{#each TABLE_TYPES as t (t)}<option value={t}>{t.replace(/_/g, ' ')}</option>{/each}
			</select>
		</label>
		<label class="space-y-1 text-xs text-base-500">
			<span>Discipline</span>
			<input
				class={sel}
				value={sheet.discipline ?? ''}
				{disabled}
				placeholder="e.g. civil"
				onchange={(e) => (sheet.discipline = e.currentTarget.value.trim() || null)}
			/>
		</label>
		<label class="space-y-1 text-xs text-base-500">
			<span>Header rows</span>
			<input
				class={sel}
				value={formatIntList(sheet.header_rows)}
				{disabled}
				placeholder="4, 6"
				onchange={(e) => (sheet.header_rows = parseIntList(e.currentTarget.value))}
			/>
		</label>
		<label class="space-y-1 text-xs text-base-500">
			<span>Unit column</span>
			<select
				class={sel}
				value={sheet.unit_source ?? ''}
				{disabled}
				onchange={(e) => (sheet.unit_source = e.currentTarget.value || null)}
			>
				<option value="">none</option>
				{#each letters as l (l)}<option value={l}>{l}</option>{/each}
			</select>
		</label>
		<label class="space-y-1 text-xs text-base-500">
			<span>Data starts at row</span>
			<input
				type="number"
				min="1"
				class={sel}
				value={sheet.data_start_row}
				{disabled}
				onchange={(e) => (sheet.data_start_row = Math.max(1, parseInt(e.currentTarget.value) || 1))}
			/>
		</label>
		<label class="space-y-1 text-xs text-base-500">
			<span>Data ends at row</span>
			<input
				type="number"
				min="1"
				class={sel}
				value={sheet.data_end_row ?? ''}
				placeholder="end of sheet"
				{disabled}
				onchange={(e) => {
					const n = parseInt(e.currentTarget.value);
					sheet.data_end_row = Number.isFinite(n) && n > 0 ? n : null;
				}}
			/>
		</label>
		<label class="col-span-2 space-y-1 text-xs text-base-500">
			<span>Repeated header rows (skipped){#if sheet.repeated_header_rows?.length}<span class="ml-1 text-base-400">· {sheet.repeated_header_rows.length}</span>{/if}</span>
			<input
				class={sel}
				value={formatIntList(sheet.repeated_header_rows)}
				{disabled}
				placeholder="e.g. 40-42, 80-82"
				onchange={(e) => (sheet.repeated_header_rows = parseIntList(e.currentTarget.value))}
			/>
		</label>
		<label class="space-y-1 text-xs text-base-500">
			<span>Hierarchy</span>
			<select
				class={sel}
				value={hierarchyMode}
				{disabled}
				onchange={(e) => setHierarchy('mode', e.currentTarget.value)}
			>
				<option value="">none / flat</option>
				<option value="numbering">numbering (1, 1.1, a…)</option>
				<option value="heading_rows">heading rows</option>
				<option value="both">numbering + headings</option>
			</select>
		</label>
		<label class="col-span-2 space-y-1 text-xs text-base-500 md:col-span-3">
			<span>Heading rule</span>
			{#if headingRule === undefined || headingRule === null || typeof headingRule === 'string'}
				<input
					class={sel}
					value={(headingRule as string | undefined) ?? ''}
					{disabled}
					placeholder="e.g. description only, no unit"
					onchange={(e) => setHierarchy('heading_rule', e.currentTarget.value.trim())}
				/>
			{:else}
				<code class="block truncate rounded-lg bg-base-50 px-2 py-1 dark:bg-base-850" title={JSON.stringify(headingRule)}>{JSON.stringify(headingRule)}</code>
			{/if}
		</label>
		{#if Object.keys(otherHierarchy).length}
			<div class="col-span-2 space-y-1 text-xs text-base-500 md:col-span-4">
				<span>Other hierarchy rules</span>
				<code class="block truncate rounded-lg bg-base-50 px-2 py-1 dark:bg-base-850" title={JSON.stringify(otherHierarchy)}>{JSON.stringify(otherHierarchy)}</code>
			</div>
		{/if}
	</div>

	<!-- columns -->
	<div>
		<div class="mb-2 flex flex-wrap items-center gap-2">
			<div class="text-sm font-medium">Columns</div>
			<span class="text-xs text-base-500">{sheet.columns?.length ?? 0} mapped · {targetCount} target{targetCount === 1 ? '' : 's'}{#if semCount}<span title="Column semantics computed from the sheet's rows"> · semantics on {semCount}</span>{/if}</span>
			{#if sheet.confidence !== null && sheet.confidence !== undefined}
				<span class="text-xs {confidenceTone(sheet.confidence)}">· sheet confidence {fmtConfidence(sheet.confidence)}</span>
			{/if}
			<div class="ml-auto flex flex-wrap items-center gap-2 text-xs">
				<button class="rounded-full px-2 py-0.5 text-base-600 hover:bg-base-100 disabled:opacity-40 dark:text-base-300 dark:hover:bg-base-850" {disabled} onclick={() => targetAllDimensions(true)}>Target all dimension columns</button>
				<button class="rounded-full px-2 py-0.5 text-base-600 hover:bg-base-100 disabled:opacity-40 dark:text-base-300 dark:hover:bg-base-850" {disabled} onclick={() => targetAllDimensions(false)}>Clear dimension targets</button>
				<label class="inline-flex items-center gap-1.5 text-base-600 dark:text-base-300">
					<input type="checkbox" bind:checked={showIgnored} class="accent-base-900 dark:accent-base-0" />Show ignored
				</label>
				<input class="{input} w-36 text-xs" placeholder="Find column" aria-label="Find column" bind:value={q} />
			</div>
		</div>
		<div class="overflow-x-auto rounded-2xl border border-base-200 dark:border-base-800">
			<table class="w-full min-w-[72rem] text-left text-sm">
				<thead class="bg-base-50 text-xs text-base-500 dark:bg-base-850/60">
					<tr>
						<th class="w-14 px-3 py-2 font-normal">Column</th>
						<th class="px-2 py-2 font-normal">Header</th>
						<th class="w-40 px-2 py-2 font-normal">Role</th>
						<th class="w-64 px-2 py-2 font-normal">Attribute / dimension</th>
						<th class="w-16 px-2 py-2 text-center font-normal">Target</th>
						<th class="w-72 px-2 py-2 font-normal">Semantics</th>
						<th class="px-2 py-2 font-normal">Reason</th>
						<th class="w-8"></th>
					</tr>
				</thead>
				<tbody>
					{#each cols as { c, i } (c.column + ':' + i)}
						<tr class="border-t border-base-100 align-top dark:border-base-850 {c.role === 'ignore' ? 'text-base-400' : ''} {c.target ? 'bg-sky-500/[0.04]' : ''}">
							<td class="px-3 py-1.5 font-mono text-xs font-medium">{c.column}</td>
							<td class="px-2 py-1.5">
								<input
									class="{input} w-full min-w-[10rem] text-xs"
									value={c.header ?? ''}
									title={c.header_cells?.length ? `From ${c.header_cells.join(', ')}` : undefined}
									aria-label="Header of column {c.column}"
									{disabled}
									onchange={(e) => (c.header = e.currentTarget.value || null)}
								/>
							</td>
							<td class="px-2 py-1.5">
								<select
									class="{input} w-full text-xs"
									value={c.role}
									aria-label="Role of column {c.column}"
									{disabled}
									onchange={(e) => setRole(c, e.currentTarget.value)}
								>
									{#each COLUMN_ROLES as r (r)}<option value={r}>{r.replace(/_/g, ' ')}</option>{/each}
								</select>
							</td>
							<td class="px-2 py-1.5">
								{#if c.role === 'attribute'}
									<input
										class="{input} w-full text-xs"
										list="{uid}-attrs"
										value={c.attribute ?? ''}
										placeholder="material, size_inch…"
										aria-label="Attribute of column {c.column}"
										{disabled}
										onchange={(e) => (c.attribute = e.currentTarget.value.trim() || null)}
									/>
								{:else if isDim(c.role)}
									<div class="flex gap-1">
										<input
											class="{input} w-24 text-xs"
											list="{uid}-dims"
											value={c.dimension_kind ?? ''}
											placeholder="kind"
											aria-label="Dimension kind of column {c.column}"
											{disabled}
											onchange={(e) => (c.dimension_kind = e.currentTarget.value.trim() || null)}
										/>
										<input
											class="{input} min-w-0 flex-1 text-xs"
											value={c.dimension_label ?? ''}
											placeholder="label, e.g. ADMIN BLDG"
											aria-label="Dimension label of column {c.column}"
											{disabled}
											onchange={(e) => (c.dimension_label = e.currentTarget.value.trim() || null)}
										/>
									</div>
								{:else}
									<span class="text-xs text-base-400">–</span>
								{/if}
							</td>
							<td class="px-2 py-1.5 text-center">
								<input
									type="checkbox"
									class="mt-1 size-4 accent-sky-600"
									checked={c.target}
									onchange={(e) => (c.target = e.currentTarget.checked)}
									disabled={disabled || c.role === 'ignore'}
									aria-label="Column {c.column} receives answers"
									title={TARGETABLE.includes(c.role) ? '' : 'Unusual target role: check before approving'}
								/>
							</td>
							<td class="px-2 py-1.5 text-xs">
								{#if c.semantics}
									{@const sm = c.semantics}
									<div class="space-y-1">
										<div class="flex flex-wrap items-center gap-1">
											{#if c.role === 'attribute'}
												<select
													class="{input} w-32 py-0.5 text-xs"
													value={sm.attribute_role ?? ''}
													aria-label="Attribute role of column {c.column}"
													title={ROLE_HELP[sm.attribute_role ?? ''] ?? ''}
													{disabled}
													onchange={(e) => setAttributeRole(c, e.currentTarget.value)}
												>
													{#if !sm.attribute_role}<option value="">–</option>{/if}
													{#each EDITABLE_ROLES as r (r)}<option value={r}>{r}</option>{/each}
												</select>
											{:else if sm.attribute_role}
												<span class="rounded-full px-1.5 py-px {roleTone(sm.attribute_role)}" title={ROLE_HELP[sm.attribute_role] ?? ''}>{sm.attribute_role}</span>
											{/if}
											{#if sm.source === 'engineer'}
												<span class="inline-flex items-center gap-0.5 rounded-full bg-base-900/5 px-1.5 py-px text-base-700 dark:bg-base-0/10 dark:text-base-200" title="Set by the engineer: kept when the schema is recomputed">
													engineer
													<button
														class="rounded-full text-base-400 hover:text-base-700 disabled:opacity-40 dark:hover:text-base-100"
														aria-label="Reset the semantics of column {c.column} to the computed ones"
														title="Reset to computed"
														{disabled}
														onclick={() => resetSemantics(c)}><Icon name="x" class="size-3" /></button
													>
												</span>
											{/if}
											{#if sm.derived_from?.length}
												<span class="rounded-full bg-amber-500/10 px-1.5 py-px text-amber-800 dark:text-amber-200" title="Determined by these columns">from {sm.derived_from.join(', ')}</span>
											{/if}
											{#if sm.evidence_required}
												<span class="rounded-full bg-sky-500/10 px-1.5 py-px text-sky-800 dark:text-sky-200" title="Answering or checking it needs document evidence">evidence</span>
											{/if}
											{#if sm.calculation_required}
												<span class="rounded-full bg-emerald-500/10 px-1.5 py-px text-emerald-800 dark:text-emerald-200" title="Its quantities are usually computed (length / area / volume / weight)">calculated</span>
											{/if}
											{#if sm.separates_rows}
												<span class="text-base-400" title="Rows this column tells apart">· splits {sm.separates_rows}</span>
											{/if}
										</div>
										{#if sm.meaning}
											<div class="line-clamp-2 text-base-500" title={[sm.meaning, ...(sm.validation ?? [])].join('\n')}>{sm.meaning}</div>
										{/if}
									</div>
								{:else}
									<span class="text-base-400" title="Computed when the schema is saved or approved">–</span>
								{/if}
							</td>
							<td class="max-w-[18rem] px-2 py-1.5 text-xs text-base-500">
								<span class="line-clamp-2" title={c.reason ?? ''}>{c.reason ?? ''}</span>
							</td>
							<td class="py-1.5 pr-2">
								<button
									class="rounded-lg p-1 text-base-400 transition hover:bg-red-500/10 hover:text-red-600 disabled:opacity-30"
									aria-label="Remove column {c.column} mapping"
									title="Remove mapping"
									{disabled}
									onclick={() => removeColumn(i)}><Icon name="x" class="size-3.5" /></button
								>
							</td>
						</tr>
					{:else}
						<tr><td colspan="8" class="px-3 py-6 text-center text-xs text-base-500">No columns match.</td></tr>
					{/each}
				</tbody>
			</table>
		</div>
		<form
			class="mt-2 flex items-center gap-2 text-xs"
			onsubmit={(e) => {
				e.preventDefault();
				addColumn();
			}}
		>
			<input class="{input} w-20 text-xs uppercase" placeholder="e.g. BM" aria-label="Column letter to add" bind:value={newCol} {disabled} />
			<button type="submit" class="inline-flex items-center gap-1 rounded-full px-2 py-1 text-base-600 hover:bg-base-100 disabled:opacity-40 dark:text-base-300 dark:hover:bg-base-850" disabled={disabled || !newCol.trim()}>
				<Icon name="plus" class="size-3.5" />Add column mapping
			</button>
		</form>
	</div>

	{#if sheet.notes?.length}
		<div>
			<div class="mb-1 text-xs font-medium text-base-500">Notes from the schema agent</div>
			<ul class="list-disc space-y-0.5 pl-5 text-sm text-base-700 dark:text-base-300">
				{#each sheet.notes as n, i (i)}<li>{n}</li>{/each}
			</ul>
		</div>
	{/if}
</div>

<datalist id="{uid}-attrs">
	{#each ['material', 'pipe_class', 'size_inch', 'size_mm', 'face_finish', 'rating', 'standard', 'schedule', 'thickness', 'end_type', 'item_type', 'tag', 'doc_number'] as a (a)}<option value={a}></option>{/each}
</datalist>
<datalist id="{uid}-dims">
	{#each ['location', 'area', 'revision', 'tank'] as a (a)}<option value={a}></option>{/each}
</datalist>
