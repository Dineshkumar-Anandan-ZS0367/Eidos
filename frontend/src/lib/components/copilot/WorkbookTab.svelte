<script lang="ts">
	// Workbook tab (docs/COPILOT_VIEWER_CONTRACTS.md, "Viewer UI"): the client workbook as laid out in Excel, with
	// Copilot cells marked by status (colours from /viewer/config), sheet tabs with counts, a filter (all / Copilot
	// cells / needs review) with next/previous, a legend, the reviewed-state export, and the cell diagnosis panel
	// on the right. Deep link: ?tab=workbook&sheet=<name>&cell=<A1>.
	import { onMount, tick, untrack } from 'svelte';
	import { page } from '$app/state';
	import { replaceState } from '$app/navigation';
	import {
		copilotUnavailable,
		downloadReviewedWorkbook,
		getSpecCheck,
		getViewerConfig,
		listViewerSheets,
		type CellDiagnosis,
		type SpecCheckState,
		type ViewerConfig,
		type ViewerSheet,
		type WorkbookDetail
	} from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Switch from '$lib/components/ui/Switch.svelte';
	import { SegmentedToggle } from '$lib/components/skeuo';
	import Unavailable from './Unavailable.svelte';
	import SheetGrid from './SheetGrid.svelte';
	import CellDiagnosisPanel from './CellDiagnosisPanel.svelte';
	import ViewerLegend from './ViewerLegend.svelte';
	import SpecRowCard from './SpecRowCard.svelte';
	import { parseAddress } from './sheetStore';
	import { btnPrimary, input, specPageHref } from './util';
	import { specStatusLabel, specStatusStyles } from './answerTrace';
	import {
		fmtValue,
		statusLabel,
		type GridColorBy,
		type GridFilter,
		type MatchInfo,
		type SelectInfo,
		type SpecInfo,
		type SpecLegendItem
	} from './viewerUtil';

	let {
		workbook,
		onRefresh,
		onOpenSpecCheck = null
	}: {
		workbook: WorkbookDetail;
		onRefresh: () => void | Promise<void>;
		/** Open the Spec check tab (from the row card). */
		onOpenSpecCheck?: (() => void) | null;
	} = $props();

	const PW_KEY = 'eidos.copilot.viewer.panelWidth';
	const COLOR_KEY = 'eidos.copilot.viewer.colorBy';
	const PW_MIN = 320;
	const PW_MAX = 760;

	let config = $state<ViewerConfig | null>(null);
	let configError = $state('');
	let sheets = $state<ViewerSheet[]>([]);
	let loading = $state(true);
	let unavailable = $state(false);
	let error = $state('');

	let activeSheet = $state('');
	let selected = $state<string | null>(null);
	let panelOpen = $state(false);
	let filter = $state<GridFilter>('all');
	let colorBy = $state<GridColorBy>('status');
	let matchInfo = $state<MatchInfo>({ index: -1, total: 0, complete: true });
	let selInfo = $state<SelectInfo | null>(null);
	let nameBox = $state('');
	let nameBoxFocused = $state(false);
	let spec = $state<SpecCheckState | null>(null);
	let specInfo = $state<SpecInfo>({ count: 0, by_status: {} });

	let approvedOnly = $state(true);
	let traceability = $state(false);
	let exporting = $state(false);

	let pw = $state(420);
	let grid = $state<SheetGrid>();
	let panel = $state<CellDiagnosisPanel>();
	const perSheetSel = new Map<string, string | null>();
	let lastUrlKey = '';

	const readPw = () => {
		try {
			const n = Number(localStorage.getItem(PW_KEY));
			if (n >= PW_MIN && n <= PW_MAX) pw = n;
			if (localStorage.getItem(COLOR_KEY) === 'answer') colorBy = 'answer';
		} catch {
			/* ignore */
		}
	};
	const setColorBy = (v: GridColorBy) => {
		colorBy = v;
		try {
			localStorage.setItem(COLOR_KEY, v);
		} catch {
			/* ignore */
		}
	};
	const answerStyles = $derived(specStatusStyles(config));

	const loadSheets = async () => {
		const s = await listViewerSheets(workbook.id);
		sheets = [...s].sort((a, b) => a.index - b.index);
	};

	onMount(async () => {
		readPw();
		const [cfg, sh] = await Promise.allSettled([getViewerConfig(), loadSheets()]);
		if (cfg.status === 'fulfilled') {
			config = cfg.value;
			traceability = cfg.value.traceability_default;
		} else configError = (cfg.reason as Error).message;
		if (sh.status === 'rejected') {
			if (copilotUnavailable(sh.reason)) unavailable = true;
			else error = (sh.reason as Error).message;
		}
		loading = false;
		if (sheets.length) applyUrl(true);
		// the spec check state only adds the legend labels and the page links: optional
		getSpecCheck(workbook.id)
			.then((x) => (spec = x))
			.catch(() => {});
	});

	// ----------------------------------------------------------------------------------- deep link
	const splitCell = (cell: string | null, sheet: string | null) => {
		if (cell && cell.includes('!')) {
			const i = cell.lastIndexOf('!');
			return { sheet: cell.slice(0, i).replace(/^'|'$/g, ''), cell: cell.slice(i + 1) };
		}
		return { sheet, cell };
	};

	/** Apply ?sheet=&cell= (initially, and when the URL changes from outside). */
	const applyUrl = (initial: boolean) => {
		const sp = page.url.searchParams;
		const { sheet: s, cell: c } = splitCell(sp.get('cell'), sp.get('sheet'));
		const key = `${s ?? ''}|${(c ?? '').toUpperCase()}`;
		if (!initial && key === lastUrlKey) return;
		lastUrlKey = key;
		const exists = s && sheets.some((x) => x.name === s);
		if (exists) activeSheet = s!;
		else if (!activeSheet) activeSheet = (sheets.find((x) => !x.hidden && x.filled_cells > 0) ?? sheets.find((x) => !x.hidden) ?? sheets[0]).name;
		const p = parseAddress(c);
		if (p && (exists || !s)) {
			selected = (c ?? '').replace(/\$/g, '').toUpperCase();
			panelOpen = true;
		}
	};

	$effect(() => {
		void page.url.search;
		untrack(() => {
			if (sheets.length && !loading) applyUrl(false);
		});
	});

	// mirror sheet + cell into the URL (shallow, debounced) so the view can be shared or reloaded
	$effect(() => {
		const s = activeSheet;
		const c = selected;
		if (!s) return;
		const t = setTimeout(() => {
			const url = new URL(location.href);
			url.searchParams.set('tab', 'workbook');
			url.searchParams.set('sheet', s);
			if (c) url.searchParams.set('cell', c);
			else url.searchParams.delete('cell');
			lastUrlKey = `${s}|${c ?? ''}`;
			if (url.href !== location.href) {
				try {
					replaceState(url, page.state);
				} catch {
					/* router not ready */
				}
			}
		}, 300);
		return () => clearTimeout(t);
	});

	// ----------------------------------------------------------------------------------- sheets
	const current = $derived(sheets.find((s) => s.name === activeSheet) ?? null);
	const totals = $derived({
		filled: sheets.reduce((a, s) => a + s.filled_cells, 0),
		review: sheets.reduce((a, s) => a + s.needs_review, 0)
	});
	const legendCounts = $derived(current?.by_status ?? null);
	const answerCounts = $derived(current?.by_spec_status ?? null);

	// spec check legend: only when this sheet has spec markers; labels/colours from the display config (or the rows)
	const specLegend = $derived.by((): SpecLegendItem[] | null => {
		if (!specInfo.count) return null;
		const disp = spec?.display ?? {};
		const keys = [...new Set([...Object.keys(disp), ...Object.keys(specInfo.by_status)])];
		return keys.map((k) => ({
			status: k,
			label: disp[k]?.label ?? k,
			color: disp[k]?.color ?? null,
			count: specInfo.by_status[k] ?? 0
		}));
	});
	const specVids = $derived(spec?.mapping?.version_ids?.length ? spec.mapping.version_ids : (workbook.evidence_version_ids ?? []));

	const pickSheet = (name: string) => {
		if (name === activeSheet) return;
		perSheetSel.set(activeSheet, selected);
		activeSheet = name;
		selected = perSheetSel.get(name) ?? null;
		if (!selected) panelOpen = false;
	};

	const onSheetKey = (e: KeyboardEvent, i: number) => {
		if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
		e.preventDefault();
		const n = (i + (e.key === 'ArrowRight' ? 1 : sheets.length - 1)) % sheets.length;
		pickSheet(sheets[n].name);
		tick().then(() => document.getElementById(`wb-sheet-${n}`)?.focus());
	};

	// ----------------------------------------------------------------------------------- grid <-> panel
	const onActivate = (address: string, focus: boolean) => {
		selected = address;
		panelOpen = true;
		if (focus) tick().then(() => panel?.focus());
	};

	const closePanel = () => {
		panelOpen = false;
		tick().then(() => grid?.focusGrid());
	};

	const onJump = (sheet: string, cell: string) => {
		if (sheets.some((s) => s.name === sheet) && sheet !== activeSheet) {
			perSheetSel.set(activeSheet, selected);
			activeSheet = sheet;
		}
		selected = cell.replace(/\$/g, '').toUpperCase();
		panelOpen = true;
	};

	const onDecided = (d: CellDiagnosis, decision: string) => {
		const addr = d.cell?.address || selected;
		if (addr && (!d.cell?.sheet || d.cell.sheet === activeSheet))
			grid?.patchOverlay(addr, {
				status: d.status,
				edited: d.edited ?? false,
				value: d.value,
				version: d.version ?? null,
				needs_recheck: false
			});
		grid?.refresh();
		loadSheets().catch(() => {});
		if (decision !== 'flag') onRefresh();
	};

	$effect(() => {
		const i = selInfo;
		if (!nameBoxFocused) nameBox = i?.address ?? '';
	});

	const goNameBox = () => {
		const { sheet: s, cell: c } = splitCell(nameBox.trim(), null);
		const p = parseAddress(c);
		if (!p) {
			toast.info('Type a cell address such as B7 or Sheet1!B7');
			return;
		}
		if (s && !sheets.some((x) => x.name === s)) {
			toast.info(`No sheet named “${s}”`);
			return;
		}
		onJump(s ?? activeSheet, c!);
		tick().then(() => grid?.focusGrid());
	};

	// ----------------------------------------------------------------------------------- export
	const doExport = async () => {
		exporting = true;
		try {
			const base = workbook.filename.replace(/\.(xlsx|xlsm)$/i, '');
			const name = await downloadReviewedWorkbook(workbook.id, { approvedOnly, traceability }, `${base}_reviewed.xlsx`);
			toast.success(`Downloaded ${name}`);
		} catch (e) {
			if (copilotUnavailable(e)) toast.error('The reviewed export is not available on the server yet.');
			else toast.error(`Export: ${(e as Error).message}`);
		} finally {
			exporting = false;
		}
	};

	// ----------------------------------------------------------------------------------- panel resize
	const savePw = () => {
		try {
			localStorage.setItem(PW_KEY, String(Math.round(pw)));
		} catch {
			/* ignore */
		}
	};
	const onResizeDown = (e: PointerEvent) => {
		e.preventDefault();
		const startX = e.clientX;
		const startW = pw;
		const move = (ev: PointerEvent) => (pw = Math.max(PW_MIN, Math.min(PW_MAX, startW - (ev.clientX - startX))));
		const up = () => {
			window.removeEventListener('pointermove', move);
			window.removeEventListener('pointerup', up);
			savePw();
		};
		window.addEventListener('pointermove', move);
		window.addEventListener('pointerup', up);
	};
	const onResizeKey = (e: KeyboardEvent) => {
		if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
		e.preventDefault();
		pw = Math.max(PW_MIN, Math.min(PW_MAX, pw + (e.key === 'ArrowLeft' ? 24 : -24)));
		savePw();
	};

	const FILTERS: { id: GridFilter; label: string }[] = [
		{ id: 'all', label: 'All cells' },
		{ id: 'copilot', label: 'Copilot cells' },
		{ id: 'review', label: 'Needs review' }
	];
</script>

<div class="space-y-3 pt-3">
	{#if loading}
		<div class="py-16"><Spinner className="size-5" /></div>
	{:else if unavailable}
		<Unavailable
			title="The workbook viewer is not available yet"
			message="The viewer endpoints of the BOQ Copilot are not enabled on this server yet. Once they are, the workbook appears here with every Copilot cell marked."
			icon="grid"
		/>
	{:else if error}
		<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
	{:else if !sheets.length}
		<Unavailable title="No sheets" message="This workbook has no sheets to show." icon="grid" />
	{:else}
		<!-- sheet tabs -->
		<div class="flex items-center gap-1 overflow-x-auto pb-0.5 scrollbar-none" role="tablist" aria-label="Sheets">
			{#each sheets as s, i (s.name)}
				<button
					id="wb-sheet-{i}"
					role="tab"
					aria-selected={s.name === activeSheet}
					aria-controls="wb-grid"
					tabindex={s.name === activeSheet ? 0 : -1}
					title="{s.name}{s.hidden ? ' (hidden sheet)' : ''} · {s.max_row}×{s.max_col} · {s.filled_cells} Copilot cells, {s.needs_review} need review"
					class="inline-flex shrink-0 items-center gap-1.5 rounded-full px-3 py-1 text-sm transition {s.name === activeSheet
						? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
						: 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'} {s.hidden ? 'italic opacity-70' : ''}"
					onclick={() => pickSheet(s.name)}
					onkeydown={(e) => onSheetKey(e, i)}
				>
					{s.name}
					{#if s.filled_cells}<span class="opacity-60 tabular-nums">{s.filled_cells}</span>{/if}
					{#if s.needs_review}
						<span class="rounded-full bg-amber-500/20 px-1.5 text-[11px] font-medium text-amber-800 tabular-nums dark:text-amber-200" aria-label="{s.needs_review} need review">{s.needs_review}</span>
					{/if}
				</button>
			{/each}
		</div>

		<!-- toolbar -->
		<div class="flex flex-wrap items-center gap-2">
			<div class="inline-flex rounded-full border border-base-200 p-0.5 dark:border-base-750" role="radiogroup" aria-label="Show">
				{#each FILTERS as f (f.id)}
					<button
						role="radio"
						aria-checked={filter === f.id}
						class="rounded-full px-3 py-1 text-sm transition {filter === f.id ? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900' : 'text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850'}"
						onclick={() => (filter = f.id)}
					>
						{f.label}
					</button>
				{/each}
			</div>
			{#if filter !== 'all'}
				<div class="inline-flex items-center gap-1 text-sm">
					<button class="rounded-full p-1.5 text-base-500 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850" aria-label="Previous match" disabled={!matchInfo.total} onclick={() => grid?.nextMatch(-1)}><Icon name="chevron-up" /></button>
					<span class="min-w-16 text-center text-xs text-base-500 tabular-nums" aria-live="polite">
						{#if matchInfo.total}{matchInfo.index >= 0 ? matchInfo.index + 1 : '–'} of {matchInfo.total}{:else if matchInfo.complete}none{/if}{#if !matchInfo.complete}<span title="Loading the rest of the sheet"> …</span>{/if}
					</span>
					<button class="rounded-full p-1.5 text-base-500 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850" aria-label="Next match" disabled={!matchInfo.total} onclick={() => grid?.nextMatch(1)}><Icon name="chevron-down" /></button>
				</div>
			{/if}

			<div class="inline-flex items-center gap-2 text-sm text-base-600 dark:text-base-300">
				<span class="text-xs text-base-500">Colour by</span>
				<SegmentedToggle
					label="Colour Copilot cells by"
					value={colorBy}
					onChange={setColorBy}
					compactLabels
					options={[
						{ value: 'status', label: 'Review status', icon: 'check-circle', hint: 'The review status of each Copilot cell (supported, needs review, approved ...)' },
						{ value: 'answer', label: 'Answer status', icon: 'shield', hint: 'The spec answer status: answered, needs more evidence, conflicting, not found, calculation error ...' }
					]}
				/>
			</div>

			<div class="ml-auto flex flex-wrap items-center gap-3">
				<label class="inline-flex items-center gap-2 text-sm text-base-600 dark:text-base-300">
					<Switch bind:checked={approvedOnly} label="Approved values only" />Approved only
				</label>
				<label
					class="inline-flex items-center gap-2 text-sm text-base-600 dark:text-base-300"
					title="One row per Copilot cell: value, fill method, status, sources, calculation, review, plus the Answer status and the Confidence factors"
				>
					<Switch bind:checked={traceability} label="Add a Traceability sheet" />Traceability sheet
				</label>
				<button class={btnPrimary} disabled={exporting} onclick={doExport} title="Download the workbook with the reviewed values (edits win)">
					{#if exporting}<Spinner className="size-3.5" />{:else}<Icon name="upload" class="size-4 rotate-180" />{/if}Download Excel
				</button>
			</div>
		</div>

		<!-- name box + formula bar -->
		<div class="flex items-center gap-2 text-sm">
			<form
				class="contents"
				onsubmit={(e) => {
					e.preventDefault();
					goNameBox();
				}}
			>
				<input
					class="{input} w-28 font-mono text-xs"
					bind:value={nameBox}
					onfocus={() => (nameBoxFocused = true)}
					onblur={() => (nameBoxFocused = false)}
					aria-label="Go to cell"
					placeholder="Go to B7"
					spellcheck="false"
				/>
			</form>
			<div class="flex min-w-0 flex-1 items-center gap-2 rounded-lg border border-base-200 px-2 py-1 dark:border-base-750" aria-label="Selected cell content">
				<span class="font-serif text-xs text-base-400 italic" aria-hidden="true">fx</span>
				<span class="min-w-0 flex-1 truncate font-mono text-xs" title={selInfo?.formula ? `=${selInfo.formula.replace(/^=/, '')}` : (selInfo?.text ?? '')}>
					{#if selInfo?.formula}={selInfo.formula.replace(/^=/, '')}{:else}{selInfo?.text ?? ''}{/if}
				</span>
				{#if selInfo?.overlay}
					<span class="shrink-0 text-xs text-base-500">
						Copilot · {statusLabel(config, selInfo.overlay.status)}{selInfo.answerStatus ? ` · ${specStatusLabel(answerStyles, selInfo.answerStatus)}` : ''}{selInfo.overlay.edited ? ` · edited (AI: ${fmtValue(selInfo.overlay.original_ai_value) || 'none'})` : ''}
					</span>
				{/if}
			</div>
		</div>

		{#if config}
			<ViewerLegend {config} counts={legendCounts} spec={specLegend} {colorBy} {answerCounts} />
		{:else if configError}
			<div class="rounded-2xl bg-base-100 px-3 py-2 text-xs text-base-600 dark:bg-base-850 dark:text-base-300">
				The viewer settings could not be loaded ({configError}): Copilot cells are outlined without status colours.
			</div>
		{/if}

		{#if totals.filled === 0}
			<div class="rounded-2xl bg-base-50 px-3 py-2 text-xs text-base-600 dark:bg-base-850 dark:text-base-300">
				No Copilot values in this workbook yet. Run the Copilot; filled cells will be marked here.
			</div>
		{/if}

		<!-- grid + diagnosis -->
		<div class="flex h-[calc(100dvh-17rem)] min-h-[440px] gap-0">
			<div id="wb-grid" class="h-full min-w-0 flex-1" role="tabpanel" aria-label="Sheet {activeSheet}">
				{#if current}
					<SheetGrid
						bind:this={grid}
						bind:selected
						workbookId={workbook.id}
						sheet={current}
						{config}
						{filter}
						{colorBy}
						{onActivate}
						onEscape={() => (panelOpen = false)}
						onSelectInfo={(i) => (selInfo = i)}
						onMatchInfo={(m) => (matchInfo = m)}
						onSpecInfo={(x) => (specInfo = x)}
						onUnavailable={() => (unavailable = true)}
					/>
				{/if}
			</div>

			{#if panelOpen && selected && current}
				<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
				<div
					class="hidden w-3 shrink-0 cursor-col-resize items-center justify-center lg:flex"
					role="separator"
					aria-orientation="vertical"
					aria-label="Resize the diagnosis panel"
					aria-valuenow={Math.round(pw)}
					aria-valuemin={PW_MIN}
					aria-valuemax={PW_MAX}
					tabindex="0"
					onpointerdown={onResizeDown}
					onkeydown={onResizeKey}
				>
					<span class="h-10 w-1 rounded-full bg-base-200 dark:bg-base-750"></span>
				</div>
				<aside
					class="fixed inset-y-0 right-0 z-[95] w-full max-w-md bg-base-0 shadow-2xl lg:static lg:z-auto lg:w-[var(--pw)] lg:max-w-none lg:shrink-0 lg:overflow-hidden lg:rounded-2xl lg:border lg:border-base-200 lg:shadow-none dark:bg-base-850 lg:dark:border-base-800"
					style="--pw:{pw}px"
					aria-label="Cell diagnosis"
				>
					<CellDiagnosisPanel
						bind:this={panel}
						workbookId={workbook.id}
						sheet={activeSheet}
						address={selected}
						{config}
						onClose={closePanel}
						{onJump}
						{onDecided}
					>
						{#snippet extra()}
							{#if selInfo?.spec && selInfo.address === selected}
								{@const sp = selInfo.spec}
								<SpecRowCard
									spec={sp}
									pageHref={specPageHref(specVids, sp.spec_page, `Spec check · ${activeSheet} row ${sp.row}`, sp.spec_version_id)}
									onShowAll={onOpenSpecCheck}
								/>
							{/if}
						{/snippet}
					</CellDiagnosisPanel>
				</aside>
			{/if}
		</div>
		<div class="text-xs text-base-400">
			Arrows move · PgUp/PgDn page · Home/End row start/end (Ctrl: sheet) · Enter opens the diagnosis · Esc closes it
		</div>
	{/if}
</div>
