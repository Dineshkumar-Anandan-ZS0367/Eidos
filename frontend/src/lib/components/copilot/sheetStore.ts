// Client-side cache of one sheet for the workbook viewer: layout (column widths, row heights, hidden flags,
// freeze, merges) and the cells + Copilot overlay of the windows fetched so far. Windows are fixed blocks of
// `rowBlock` rows x `colBlock` columns; each is fetched once (abortable), can be marked stale after a review
// decision (kept on screen until replaced) and is evicted LRU beyond `maxWindows`.
// Plain TypeScript (not reactive): the grid bumps a $state counter on `onChange`.
import {
	EidosApiError,
	getCellWindow,
	type CellWindow,
	type SpecRowOverlay,
	type ViewerCell,
	type ViewerMerge,
	type ViewerOverlay
} from '$lib/api';

export const DEFAULT_COL_PX = 64;
export const DEFAULT_ROW_PX = 20;
const COL_BLOCK = 30;
const MAX_WINDOWS = 300;
const MAX_INFLIGHT = 4;

export const cellKey = (r: number, c: number) => r * 16400 + c;

export const colLetter = (c: number): string => {
	let s = '';
	let n = c;
	while (n > 0) {
		const m = (n - 1) % 26;
		s = String.fromCharCode(65 + m) + s;
		n = Math.floor((n - 1) / 26);
	}
	return s;
};

/** "B7" / "$B$7" -> {r: 7, c: 2}; null when not an A1 address. */
export const parseAddress = (a: string | null | undefined): { r: number; c: number } | null => {
	const m = /^\$?([A-Za-z]{1,3})\$?(\d{1,7})$/.exec((a ?? '').trim());
	if (!m) return null;
	let c = 0;
	for (const ch of m[1].toUpperCase()) c = c * 26 + (ch.charCodeAt(0) - 64);
	const r = parseInt(m[2], 10);
	return r > 0 && c > 0 ? { r, c } : null;
};

export const addressOf = (r: number, c: number) => `${colLetter(c)}${r}`;

type Win = {
	key: string;
	br: number;
	bc: number;
	state: 'loading' | 'done' | 'error';
	stale: boolean;
	ctrl: AbortController | null;
	used: number;
	pinned: boolean;
};

export class SheetStore {
	readonly workbookId: string;
	readonly sheet: string;
	maxRow: number;
	maxCol: number;
	rowBlock: number;
	readonly colBlock = COL_BLOCK;
	freezeRows = 0;
	freezeCols = 0;
	colW: Float64Array;
	rowH: Float64Array;
	colKnown: Uint8Array;
	rowKnown: Uint8Array;
	letters = new Map<number, string>();
	private colX: Float64Array = new Float64Array(0);
	private rowY: Float64Array = new Float64Array(0);
	private dirty = true;
	cells = new Map<number, ViewerCell>();
	overlay = new Map<number, ViewerOverlay>();
	/** Spec answer status of the Copilot cells (ANSWERED, NOT_FOUND ...), from the windows' `spec_status`. */
	specStatus = new Map<number, string>();
	/** plain formula cells (no Copilot provenance) that depend on an edited Copilot cell */
	recheck = new Set<number>();
	merges = new Map<string, ViewerMerge>();
	/** Spec check markers by row (kept across window eviction: one small entry per checked row). */
	specRows = new Map<number, SpecRowOverlay>();
	/** Bumped whenever specRows changes (so per-sheet summaries recompute only then). */
	specVer = 0;
	private wins = new Map<string, Win>();
	private inflight = 0;
	private clock = 0;
	layoutReady = false;
	layoutError = '';
	lastError = '';
	/** Called after any data or layout change (sizesChanged when a width/height changed). */
	onChange: (sizesChanged: boolean) => void = () => {};

	constructor(workbookId: string, sheet: string, maxRow: number, maxCol: number, rowBlock: number) {
		this.workbookId = workbookId;
		this.sheet = sheet;
		this.maxRow = Math.max(1, maxRow);
		this.maxCol = Math.max(1, maxCol);
		this.rowBlock = Math.max(20, rowBlock);
		this.colW = new Float64Array(this.maxCol + 1).fill(DEFAULT_COL_PX);
		this.rowH = new Float64Array(this.maxRow + 1).fill(DEFAULT_ROW_PX);
		this.colKnown = new Uint8Array(this.maxCol + 1);
		this.rowKnown = new Uint8Array(this.maxRow + 1);
	}

	// ----------------------------------------------------------------------------------- geometry
	private resize(maxRow: number, maxCol: number) {
		if (maxRow > this.maxRow) {
			const h = new Float64Array(maxRow + 1).fill(DEFAULT_ROW_PX);
			h.set(this.rowH);
			const k = new Uint8Array(maxRow + 1);
			k.set(this.rowKnown);
			this.rowH = h;
			this.rowKnown = k;
			this.maxRow = maxRow;
			this.dirty = true;
		}
		if (maxCol > this.maxCol) {
			const w = new Float64Array(maxCol + 1).fill(DEFAULT_COL_PX);
			w.set(this.colW);
			const k = new Uint8Array(maxCol + 1);
			k.set(this.colKnown);
			this.colW = w;
			this.colKnown = k;
			this.maxCol = maxCol;
			this.dirty = true;
		}
	}

	private rebuild() {
		if (!this.dirty) return;
		const x = new Float64Array(this.maxCol + 2);
		for (let c = 1; c <= this.maxCol; c++) x[c + 1] = x[c] + this.colW[c];
		const y = new Float64Array(this.maxRow + 2);
		for (let r = 1; r <= this.maxRow; r++) y[r + 1] = y[r] + this.rowH[r];
		this.colX = x;
		this.rowY = y;
		this.dirty = false;
	}

	/** Left edge of column c (c in 1..maxCol+1). */
	x(c: number) {
		this.rebuild();
		return this.colX[Math.max(1, Math.min(this.maxCol + 1, c))];
	}
	/** Top edge of row r (r in 1..maxRow+1). */
	y(r: number) {
		this.rebuild();
		return this.rowY[Math.max(1, Math.min(this.maxRow + 1, r))];
	}
	get width() {
		return this.x(this.maxCol + 1);
	}
	get height() {
		return this.y(this.maxRow + 1);
	}

	private static find(arr: Float64Array, v: number, n: number) {
		// last index i in 1..n with arr[i] <= v
		let lo = 1;
		let hi = n;
		while (lo < hi) {
			const mid = (lo + hi + 1) >> 1;
			if (arr[mid] <= v) lo = mid;
			else hi = mid - 1;
		}
		return lo;
	}
	colAt(px: number) {
		this.rebuild();
		return SheetStore.find(this.colX, px, this.maxCol);
	}
	rowAt(px: number) {
		this.rebuild();
		return SheetStore.find(this.rowY, px, this.maxRow);
	}

	letter(c: number) {
		return this.letters.get(c) ?? colLetter(c);
	}

	// ----------------------------------------------------------------------------------- data
	spec(r: number) {
		return this.specRows.get(r);
	}

	/** Spec rows of a window: rows [r0..r1] are replaced (clear = drop rows the window no longer lists). */
	private applySpec(w: CellWindow, r0: number, r1: number, clear: boolean) {
		const list = w.spec_rows ?? [];
		if (!clear && !list.length) return;
		const top = Math.min(r1, w.window?.r1 ?? r1);
		let changed = false;
		if (clear)
			for (let r = r0; r <= top; r++)
				if (this.specRows.delete(r)) changed = true;
		for (const x of list) {
			if (x.row < r0 || x.row > top) continue;
			this.specRows.set(x.row, x);
			changed = true;
		}
		if (changed) this.specVer++;
	}

	cell(r: number, c: number) {
		return this.cells.get(cellKey(r, c));
	}
	over(r: number, c: number) {
		return this.overlay.get(cellKey(r, c));
	}

	/** The merge containing (r, c), if any. */
	mergeAt(r: number, c: number): ViewerMerge | null {
		for (const m of this.merges.values()) if (r >= m.r0 && r <= m.r1 && c >= m.c0 && c <= m.c1) return m;
		return null;
	}

	private applySizes(w: CellWindow): boolean {
		let changed = false;
		for (const col of w.columns) {
			const c = Number(col.col);
			if (!(c >= 1 && c <= this.maxCol)) continue;
			if (col.letter) this.letters.set(c, col.letter);
			const px = col.hidden ? 0 : Number.isFinite(Number(col.width_px)) && col.width_px !== null ? Math.max(0, Number(col.width_px)) : DEFAULT_COL_PX;
			if (this.colW[c] !== px) {
				this.colW[c] = px;
				changed = true;
			}
			this.colKnown[c] = 1;
		}
		for (const row of w.rows) {
			const r = Number(row.row);
			if (!(r >= 1 && r <= this.maxRow)) continue;
			const px = row.hidden ? 0 : Number.isFinite(Number(row.height_px)) && row.height_px !== null ? Math.max(0, Number(row.height_px)) : DEFAULT_ROW_PX;
			if (this.rowH[r] !== px) {
				this.rowH[r] = px;
				changed = true;
			}
			this.rowKnown[r] = 1;
		}
		if (changed) this.dirty = true;
		return changed;
	}

	private applyMeta(w: CellWindow) {
		if (w.max_row > 0 || w.max_col > 0) this.resize(w.max_row, w.max_col);
		if (w.freeze) {
			const p = parseAddress(w.freeze);
			if (p) {
				this.freezeRows = Math.min(this.maxRow, p.r - 1);
				this.freezeCols = Math.min(this.maxCol, p.c - 1);
			}
		}
		for (const m of w.merges) {
			if (m && m.ref && m.r1 >= m.r0 && m.c1 >= m.c0) this.merges.set(m.ref, m);
		}
	}

	private applyCells(w: CellWindow, r0: number, r1: number, c0: number, c1: number) {
		for (let r = r0; r <= r1; r++)
			for (let c = c0; c <= c1; c++) {
				const k = cellKey(r, c);
				this.cells.delete(k);
				this.overlay.delete(k);
				this.specStatus.delete(k);
				this.recheck.delete(k);
			}
		for (const a of w.recheck ?? []) {
			const p = parseAddress(a);
			if (p) this.recheck.add(cellKey(p.r, p.c));
		}
		for (const cell of w.cells) {
			let { r, c } = cell;
			if (!(r > 0 && c > 0)) {
				const p = parseAddress(cell.a);
				if (!p) continue;
				r = p.r;
				c = p.c;
				cell.r = r;
				cell.c = c;
			}
			this.cells.set(cellKey(r, c), cell);
		}
		for (const o of w.overlay) {
			const p = parseAddress(o.a);
			if (p) this.overlay.set(cellKey(p.r, p.c), o);
		}
		for (const [a, st] of Object.entries(w.spec_status ?? {})) {
			const p = parseAddress(a);
			if (p && st) this.specStatus.set(cellKey(p.r, p.c), st);
		}
	}

	/**
	 * Layout probes: every row's height (one column wide) and every column's width (one row tall), so the grid
	 * has its final geometry before the first paint and windows never shift it later.
	 */
	async loadLayout(signal: AbortSignal) {
		try {
			const [rows, cols] = await Promise.all([
				getCellWindow(this.workbookId, this.sheet, { r0: 1, r1: Math.min(this.maxRow, 20000), c0: 1, c1: 1 }, signal),
				getCellWindow(this.workbookId, this.sheet, { r0: 1, r1: 1, c0: 1, c1: this.maxCol }, signal)
			]);
			for (const w of [rows, cols]) {
				this.applyMeta(w);
				this.applySizes(w);
			}
			// the row probe spans the sheet (up to the server's window limit): every spec marker before the first paint
			this.applySpec(rows, 1, Math.min(this.maxRow, 20000), true);
			this.layoutError = '';
		} catch (e) {
			if (signal.aborted) throw e;
			// probes are an optimisation: windows still bring their own sizes
			this.layoutError = (e as Error).message;
			if (e instanceof EidosApiError && [404, 405, 501].includes(e.status)) throw e;
		}
		this.layoutReady = true;
	}

	// ----------------------------------------------------------------------------------- windows
	private winKey(br: number, bc: number) {
		return `${br}:${bc}`;
	}
	private rect(br: number, bc: number) {
		const r0 = br * this.rowBlock + 1;
		const c0 = bc * this.colBlock + 1;
		return {
			r0,
			r1: Math.min(this.maxRow, r0 + this.rowBlock - 1),
			c0,
			c1: Math.min(this.maxCol, c0 + this.colBlock - 1)
		};
	}

	/** Block keys covering rows [r0..r1] x cols [c0..c1]. */
	blocksFor(r0: number, r1: number, c0: number, c1: number): [number, number][] {
		const out: [number, number][] = [];
		if (r1 < r0 || c1 < c0) return out;
		const b0 = Math.floor((r0 - 1) / this.rowBlock);
		const b1 = Math.floor((Math.min(r1, this.maxRow) - 1) / this.rowBlock);
		const d0 = Math.floor((c0 - 1) / this.colBlock);
		const d1 = Math.floor((Math.min(c1, this.maxCol) - 1) / this.colBlock);
		for (let br = b0; br <= b1; br++) for (let bc = d0; bc <= d1; bc++) out.push([br, bc]);
		return out;
	}

	allBlocks(): [number, number][] {
		return this.blocksFor(1, this.maxRow, 1, this.maxCol);
	}

	isLoaded(br: number, bc: number) {
		const w = this.wins.get(this.winKey(br, bc));
		return !!w && w.state === 'done' && !w.stale;
	}

	/** Every window of the sheet loaded and fresh (the overlay is complete). */
	get complete() {
		return this.allBlocks().every(([br, bc]) => this.isLoaded(br, bc));
	}
	get loadedFraction() {
		const all = this.allBlocks();
		return all.length ? all.filter(([br, bc]) => this.isLoaded(br, bc)).length / all.length : 1;
	}
	get loading() {
		return this.inflight > 0;
	}

	/**
	 * Make sure `needed` blocks are loaded (nearest first, a few at a time). Loading windows that are neither
	 * needed nor pinned are aborted. `pinned` blocks (a full-sheet prefetch for the filter) are never aborted.
	 */
	ensure(needed: [number, number][], pinned = false) {
		const want = new Set(needed.map(([a, b]) => this.winKey(a, b)));
		for (const w of this.wins.values()) {
			if (w.state === 'loading' && !want.has(w.key) && !w.pinned) {
				w.ctrl?.abort();
				this.wins.delete(w.key);
				this.inflight--;
			}
		}
		const now = ++this.clock;
		for (const [br, bc] of needed) {
			const k = this.winKey(br, bc);
			const w = this.wins.get(k);
			if (w) {
				w.used = now;
				if (pinned) w.pinned = true;
				// failed windows wait for clearErrors() (the Retry button) instead of looping
				if (w.state === 'loading' || w.state === 'error' || (w.state === 'done' && !w.stale)) continue;
			}
			if (this.inflight >= MAX_INFLIGHT) break;
			this.fetch(br, bc, pinned, w?.stale ?? false);
		}
		this.evict(want);
	}

	private async fetch(br: number, bc: number, pinned: boolean, wasStale: boolean) {
		const key = this.winKey(br, bc);
		const ctrl = new AbortController();
		const win: Win = { key, br, bc, state: 'loading', stale: wasStale, ctrl, used: this.clock, pinned };
		this.wins.set(key, win);
		this.inflight++;
		const { r0, r1, c0, c1 } = this.rect(br, bc);
		try {
			const w = await getCellWindow(this.workbookId, this.sheet, { r0, r1, c0, c1 }, ctrl.signal);
			if (this.wins.get(key) !== win) return;
			this.applyMeta(w);
			const sizes = this.applySizes(w);
			this.applyCells(w, r0, r1, c0, c1);
			this.applySpec(w, r0, r1, true);
			win.state = 'done';
			win.stale = false;
			win.ctrl = null;
			this.lastError = '';
			this.inflight--;
			this.onChange(sizes);
		} catch (e) {
			if (ctrl.signal.aborted || this.wins.get(key) !== win) return;
			win.state = 'error';
			win.ctrl = null;
			this.inflight--;
			this.lastError = (e as Error).message;
			this.onChange(false);
		}
	}

	private evict(keep: Set<string>) {
		if (this.wins.size <= MAX_WINDOWS) return;
		const done = [...this.wins.values()]
			.filter((w) => w.state !== 'loading' && !keep.has(w.key) && !w.pinned)
			.sort((a, b) => a.used - b.used);
		while (this.wins.size > MAX_WINDOWS && done.length) {
			const w = done.shift()!;
			const { r0, r1, c0, c1 } = this.rect(w.br, w.bc);
			for (let r = r0; r <= r1; r++)
				for (let c = c0; c <= c1; c++) {
					const k = cellKey(r, c);
					this.cells.delete(k);
					this.overlay.delete(k);
					this.specStatus.delete(k);
				}
			this.wins.delete(w.key);
		}
	}

	/** After a review decision: keep what is drawn, but refetch every window when it is next needed. */
	invalidate() {
		for (const w of this.wins.values()) {
			if (w.state === 'loading') {
				w.ctrl?.abort();
				this.wins.delete(w.key);
				this.inflight--;
			} else w.stale = true;
		}
	}

	/** Retry windows that failed. */
	clearErrors() {
		for (const w of [...this.wins.values()]) if (w.state === 'error') this.wins.delete(w.key);
		this.lastError = '';
	}

	abortAll() {
		for (const w of this.wins.values()) if (w.state === 'loading') w.ctrl?.abort();
		for (const w of [...this.wins.values()]) if (w.state === 'loading') this.wins.delete(w.key);
		this.inflight = 0;
	}

	/** Patch one overlay entry locally (immediately after a decision, before the refetch lands). */
	patchOverlay(address: string, patch: Partial<ViewerOverlay>) {
		const p = parseAddress(address);
		if (!p) return;
		const k = cellKey(p.r, p.c);
		const cur = this.overlay.get(k);
		if (cur) this.overlay.set(k, { ...cur, ...patch });
	}
}

// ------------------------------------------------------------------------------------------- store cache
const MAX_STORES = 8;
const stores = new Map<string, SheetStore>();

/** One store per (workbook, sheet), kept across sheet switches (LRU). */
export const sheetStore = (
	workbookId: string,
	sheet: string,
	maxRow: number,
	maxCol: number,
	rowBlock: number
): SheetStore => {
	const k = `${workbookId}\u0000${sheet}`;
	let s = stores.get(k);
	if (s) {
		stores.delete(k);
		stores.set(k, s);
		return s;
	}
	s = new SheetStore(workbookId, sheet, maxRow, maxCol, rowBlock);
	stores.set(k, s);
	while (stores.size > MAX_STORES) {
		const oldest = stores.keys().next().value as string;
		stores.get(oldest)?.abortAll();
		stores.delete(oldest);
	}
	return s;
};

/** Mark every cached sheet of a workbook stale (dependents of an edit may sit on any sheet). */
export const invalidateWorkbookSheets = (workbookId: string) => {
	for (const [k, s] of stores) if (k.startsWith(`${workbookId}\u0000`)) s.invalidate();
};

/** Forget every cached sheet of a workbook (e.g. after a new spec check: markers and layout are fetched anew). */
export const dropWorkbookSheets = (workbookId: string) => {
	for (const [k, s] of [...stores]) {
		if (!k.startsWith(`${workbookId}\u0000`)) continue;
		s.abortAll();
		stores.delete(k);
	}
};
