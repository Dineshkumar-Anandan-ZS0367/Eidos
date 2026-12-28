<script lang="ts">
	// Virtualized sheet grid for the workbook viewer (docs/COPILOT_VIEWER_CONTRACTS.md, "Viewer UI").
	// One native scroller holds a spacer of the sheet's full size; four panes are laid out with position: sticky
	// (corner, frozen rows + column letters, frozen columns + row numbers, body) so scrolling stays native and
	// smooth. Only the rows/columns in view (+ overscan) are drawn; cells come from fixed windows that SheetStore
	// fetches, caches and aborts. Geometry (widths, heights, hidden, freeze) is loaded before the first paint,
	// so windows landing later never move anything. Colours of Copilot cells come from the viewer config.
	import { tick, untrack } from 'svelte';
	import type { SpecRowOverlay, ViewerCell, ViewerConfig, ViewerOverlay, ViewerSheet } from '$lib/api';
	import { copilotUnavailable } from '$lib/api';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import { addressOf, cellKey, parseAddress, sheetStore, invalidateWorkbookSheets, type SheetStore } from './sheetStore';
	import {
		cellCss,
		configCss,
		cssColor,
		fillMethodLabel,
		fillMethodMarker,
		luminance,
		overlayMatches,
		reviewStatuses,
		statusLabel,
		statusStyle,
		type GridColorBy,
		type GridFilter,
		type MatchInfo,
		type SelectInfo,
		type SpecInfo
	} from './viewerUtil';
	import { specStatusLabel, specStatusStyles } from './answerTrace';

	let {
		workbookId,
		sheet,
		config,
		filter = 'all',
		colorBy = 'status',
		selected = $bindable(null),
		onActivate,
		onEscape,
		onSelectInfo,
		onMatchInfo,
		onSpecInfo,
		onUnavailable
	}: {
		workbookId: string;
		sheet: ViewerSheet;
		config: ViewerConfig | null;
		filter?: GridFilter;
		/** Colour Copilot cells by review status (default) or by spec answer status (one map lookup per cell). */
		colorBy?: GridColorBy;
		/** Selected A1 address on this sheet. */
		selected?: string | null;
		/** Open the diagnosis (Enter, double click, or a click on a Copilot cell). focus: move focus to the panel. */
		onActivate: (address: string, focus: boolean) => void;
		onEscape: () => void;
		onSelectInfo?: (info: SelectInfo | null) => void;
		onMatchInfo?: (info: MatchInfo) => void;
		/** Spec check markers known for this sheet (count per status), whenever they change. */
		onSpecInfo?: (info: SpecInfo) => void;
		onUnavailable?: () => void;
	} = $props();

	const CH = 22; // column-letter header height
	const OVER_R = 12; // overscan rows
	const OVER_C = 3; // overscan columns
	const Q_R = 8; // the drawn row range moves in steps of Q_R rows (fewer re-renders while scrolling)
	const Q_C = 2;
	const OVERFLOW_MAX = 1200; // px a left-aligned text may spill into empty neighbours

	let scroller = $state<HTMLDivElement>();
	let store = $state<SheetStore | null>(null);
	let ver = $state(0);
	let scrollTop = $state(0);
	let scrollLeft = $state(0);
	let vw = $state(800);
	let vh = $state(500);
	let ready = $state(false);
	let fatal = $state('');
	let loadingNow = $state(false);
	let windowError = $state('');

	const savedScroll = new Map<string, { top: number; left: number }>();
	let anchor = { r: 1, dy: 0, c: 1, dx: 0 };
	let lastRevealed: string | null = null;

	const sheetName = $derived(sheet.name);

	// ----------------------------------------------------------------------------------- store lifecycle
	$effect(() => {
		const wid = workbookId;
		const name = sheetName;
		const s = untrack(() =>
			sheetStore(wid, name, sheet.max_row, sheet.max_col, config?.page_size ?? 200)
		);
		const ctrl = new AbortController();
		store = s;
		fatal = '';
		windowError = '';
		lastRevealed = null;
		ready = s.layoutReady && untrack(() => visibleLoaded(s));
		s.onChange = (sizes) => {
			loadingNow = s.loading;
			windowError = s.lastError;
			if (sizes) keepAnchor(s);
			ver++;
		};
		const restore = savedScroll.get(`${wid}\u0000${name}`) ?? { top: 0, left: 0 };
		tick().then(() => {
			if (!scroller || store !== s) return;
			scroller.scrollTop = restore.top;
			scroller.scrollLeft = restore.left;
			readScroll();
		});
		if (!s.layoutReady) {
			s.loadLayout(ctrl.signal)
				.then(() => {
					if (store === s) ver++;
				})
				.catch((e) => {
					if (ctrl.signal.aborted || store !== s) return;
					if (copilotUnavailable(e)) onUnavailable?.();
					fatal = (e as Error).message;
				});
		}
		return () => {
			ctrl.abort();
			s.abortAll();
			s.onChange = () => {};
			if (scroller) savedScroll.set(`${wid}\u0000${name}`, { top: scroller.scrollTop, left: scroller.scrollLeft });
		};
	});

	$effect(() => {
		if (!scroller) return;
		const ro = new ResizeObserver(() => {
			if (!scroller) return;
			vw = scroller.clientWidth;
			vh = scroller.clientHeight;
		});
		ro.observe(scroller);
		return () => ro.disconnect();
	});

	const readScroll = () => {
		if (!scroller) return;
		scrollTop = scroller.scrollTop;
		scrollLeft = scroller.scrollLeft;
		if (store) {
			const g = geo;
			const yb = scrollTop + g.FH;
			const xb = scrollLeft + g.FW;
			const r = store.rowAt(yb);
			const c = store.colAt(xb);
			anchor = { r, dy: yb - store.y(r), c, dx: xb - store.x(c) };
		}
	};

	/** Sizes learned late (only when the layout probes failed): keep the top-left cell in place. */
	const keepAnchor = (s: SheetStore) => {
		tick().then(() => {
			if (!scroller || store !== s) return;
			const g = geo;
			scroller.scrollTop = Math.max(0, s.y(anchor.r) + anchor.dy - g.FH);
			scroller.scrollLeft = Math.max(0, s.x(anchor.c) + anchor.dx - g.FW);
			readScroll();
		});
	};

	// ----------------------------------------------------------------------------------- geometry
	const geo = $derived.by(() => {
		void ver;
		const s = store;
		if (!s) return { RH: 40, fr: 0, fc: 0, FH: 0, FW: 0, W: 0, H: 0 };
		const RH = Math.max(36, 14 + 7 * String(s.maxRow).length);
		let fr = s.freezeRows;
		let fc = s.freezeCols;
		let FH = s.y(fr + 1) - s.y(1);
		let FW = s.x(fc + 1) - s.x(1);
		// a freeze larger than most of the view would leave nothing to scroll: ignore it
		if (FH > Math.max(0, vh - CH) * 0.6) {
			fr = 0;
			FH = 0;
		}
		if (FW > Math.max(0, vw - RH) * 0.6) {
			fc = 0;
			FW = 0;
		}
		return { RH, fr, fc, FH, FW, W: s.width, H: s.height };
	});

	const range = $derived.by(() => {
		void ver;
		const s = store;
		if (!s) return { rs: 1, re: 0, cs: 1, ce: 0 };
		const { RH, fr, fc, FH, FW } = geo;
		const y0 = scrollTop + FH;
		const y1 = scrollTop + Math.max(0, vh - CH);
		const x0 = scrollLeft + FW;
		const x1 = scrollLeft + Math.max(0, vw - RH);
		const rs = Math.max(fr + 1, Math.floor((s.rowAt(y0) - OVER_R) / Q_R) * Q_R + 1);
		const re = Math.min(s.maxRow, Math.ceil((s.rowAt(y1) + OVER_R) / Q_R) * Q_R);
		const cs = Math.max(fc + 1, Math.floor((s.colAt(x0) - OVER_C) / Q_C) * Q_C + 1);
		const ce = Math.min(s.maxCol, Math.ceil((s.colAt(x1) + OVER_C) / Q_C) * Q_C);
		return { rs, re, cs, ce };
	});
	// primitives, so the drawn lists only rebuild when the range really moves
	const rs = $derived(range.rs);
	const re = $derived(range.re);
	const cs = $derived(range.cs);
	const ce = $derived(range.ce);

	const neededBlocks = (s: SheetStore) => {
		const { fr, fc } = geo;
		const out = [...s.blocksFor(rs, re, cs, ce)];
		if (fr) out.push(...s.blocksFor(1, fr, cs, ce));
		if (fc) out.push(...s.blocksFor(rs, re, 1, fc));
		if (fr && fc) out.push(...s.blocksFor(1, fr, 1, fc));
		const seen = new Set<string>();
		return out.filter(([a, b]) => {
			const k = `${a}:${b}`;
			if (seen.has(k)) return false;
			seen.add(k);
			return true;
		});
	};

	const visibleLoaded = (s: SheetStore) => neededBlocks(s).every(([a, b]) => s.isLoaded(a, b));

	// fetch what is in view (+ the whole sheet while a filter is on, so the match list is complete)
	$effect(() => {
		void ver;
		const s = store;
		if (!s || !s.layoutReady) return;
		const f = filter;
		void [rs, re, cs, ce];
		untrack(() => {
			const vis = neededBlocks(s);
			s.ensure(f === 'all' ? vis : [...vis, ...s.allBlocks()], f !== 'all');
			loadingNow = s.loading;
			if (!ready && (vis.every(([a, b]) => s.isLoaded(a, b)) || s.lastError)) ready = true;
		});
	});

	// ----------------------------------------------------------------------------------- drawing
	type Item = {
		k: number;
		r: number;
		c: number;
		style: string;
		textStyle: string;
		cls: string;
		text: string;
		title: string;
		o: ViewerOverlay | null;
		rc: boolean;
		marker: string;
		dim: boolean;
	};
	type Zone = { r0: number; r1: number; c0: number; c1: number };

	const review = $derived(reviewStatuses(config));
	const depStyle = $derived(config?.dependent_style ?? null);
	const answerStyles = $derived(specStatusStyles(config));

	const justify = (ha: string) => (ha === 'center' || ha === 'centerContinuous' ? 'center' : ha === 'right' ? 'flex-end' : 'flex-start');
	const alignV = (va: string) => (va === 'top' ? 'flex-start' : va === 'center' ? 'center' : 'flex-end');

	const makeItem = (
		s: SheetStore,
		r: number,
		c: number,
		x: number,
		y: number,
		w: number,
		h: number,
		zone: Zone,
		merged: boolean,
		covered: Set<number>
	): Item | null => {
		const k = cellKey(r, c);
		const cell: ViewerCell | undefined = s.cells.get(k);
		const o = s.overlay.get(k) ?? null;
		const rc = !o && s.recheck.has(k);
		const st = cell?.st ?? null;
		const text = cell?.t ?? '';
		if (!o && !rc && !merged && !text && !st?.bg && !st?.bd) return null;
		const kind = cell?.k ?? '';
		const ha = st?.ha ?? (kind === 'n' ? 'right' : kind === 'b' || kind === 'e' ? 'center' : 'left');
		const va = st?.va ?? 'bottom';
		const ans = o ? (s.specStatus.get(k) ?? null) : null;
		const sStyle = o ? (colorBy === 'answer' ? (ans ? (answerStyles[ans] ?? null) : null) : statusStyle(config, o.status)) : null;
		const bg = sStyle?.bg ?? st?.bg ?? null;
		let style = `left:${x}px;top:${y}px;width:${w}px;height:${h}px;justify-content:${justify(ha)};align-items:${alignV(va)};`;
		style += cellCss(st);
		let cls = '';
		const lum = luminance(bg);
		const fgOwn = cssColor(st?.fg);
		// Excel's "automatic" black would vanish on the dark theme: drop near-black text when there is no fill
		if (!bg && fgOwn && (luminance(fgOwn) ?? 1) < 0.03) style += ';color:inherit';
		if (bg && !fgOwn && !sStyle?.fg && lum !== null) cls += lum > 0.35 ? ' text-base-900' : ' text-base-0';
		if (!bg && merged) cls += ' bg-base-0 dark:bg-base-900';
		if (o) {
			// without a configured style (config unavailable) a Copilot cell is still outlined, in the text colour
			style += ';' + (configCss(sStyle) || 'box-shadow:inset 0 0 0 1.5px currentColor');
			if (o.needs_recheck && depStyle) {
				const bd = cssColor(depStyle.border) ?? cssColor(depStyle.fg);
				if (depStyle.bg) style += `;background:${cssColor(depStyle.bg)}`;
				if (depStyle.fg) style += `;color:${cssColor(depStyle.fg)}`;
				if (bd) style += `;outline:1.5px dashed ${bd};outline-offset:-2px`;
			}
		}
		// left-aligned, unwrapped text spills over empty neighbours, as in Excel
		let tw = w;
		if (text && !merged && !st?.wrap && ha === 'left' && (kind === 's' || kind === '' || kind === 'f') && Number.isNaN(Number(text))) {
			for (let cc = c + 1; cc <= zone.c1 && tw < OVERFLOW_MAX; cc++) {
				const kk = cellKey(r, cc);
				const n = s.cells.get(kk);
				if ((n && n.t) || s.overlay.has(kk) || covered.has(kk)) break;
				tw += s.colW[cc];
			}
		}
		const indent = st?.indent ? Math.min(12, st.indent) * 9 : 0;
		const textStyle = `width:${tw}px;${indent ? `padding-left:${indent + 3}px;` : ''}${st?.wrap ? 'white-space:pre-wrap;word-break:break-word;' : ''}${ha === 'right' ? 'text-align:right;' : ha === 'center' ? 'text-align:center;' : ''}`;
		cls += tw > w ? ' z-[1] overflow-visible' : ' overflow-hidden';
		const addr = cell?.a ?? addressOf(r, c);
		if (rc && depStyle) {
			const bd = cssColor(depStyle.border) ?? cssColor(depStyle.fg);
			if (depStyle.bg) style += `;background:${cssColor(depStyle.bg)}`;
			if (bd) style += `;outline:1.5px dashed ${bd};outline-offset:-2px`;
		}
		const title = rc
			? `${addr}${cell?.f ? ` = ${cell.f}` : ''} · needs recheck (depends on an edited Copilot cell)`
			: o
			? `${addr} · ${statusLabel(config, o.status)}${ans ? ` · ${specStatusLabel(answerStyles, ans)}` : ''}${o.fill_method ? ` · ${fillMethodLabel(config, o.fill_method)}` : ''}${o.edited ? ' · edited' : ''}${o.needs_recheck ? ' · needs recheck' : ''}`
			: cell?.f
				? `${addr} = ${cell.f}`
				: '';
		return {
			k,
			r,
			c,
			style,
			textStyle,
			cls,
			text,
			title,
			o,
			rc,
			marker: o ? fillMethodMarker(config, o.fill_method) : '',
			dim: filter !== 'all' && !overlayMatches(o ?? undefined, filter, review)
		};
	};

	/** Cells of one pane: rows [ra..rb] x cols [ca..cb]; zone = the pane's full extent; (ox, oy) its origin. */
	const buildPane = (s: SheetStore, ra: number, rb: number, ca: number, cb: number, zone: Zone, ox: number, oy: number): Item[] => {
		const items: Item[] = [];
		if (rb < ra || cb < ca) return items;
		const covered = new Set<number>();
		const anchors: { r: number; c: number; r1: number; c1: number }[] = [];
		for (const m of s.merges.values()) {
			if (m.r1 < ra || m.r0 > rb || m.c1 < ca || m.c0 > cb) continue;
			for (let r = Math.max(m.r0, ra); r <= Math.min(m.r1, rb); r++)
				for (let c = Math.max(m.c0, ca); c <= Math.min(m.c1, cb); c++) covered.add(cellKey(r, c));
			if (m.r0 >= zone.r0 && m.r0 <= zone.r1 && m.c0 >= zone.c0 && m.c0 <= zone.c1)
				anchors.push({ r: m.r0, c: m.c0, r1: m.r1, c1: m.c1 });
		}
		for (const a of anchors) {
			const w = s.x(a.c1 + 1) - s.x(a.c);
			const h = s.y(a.r1 + 1) - s.y(a.r);
			if (w <= 0 || h <= 0) continue;
			const it = makeItem(s, a.r, a.c, s.x(a.c) - ox, s.y(a.r) - oy, w, h, zone, true, covered);
			if (it) items.push(it);
		}
		for (let r = ra; r <= rb; r++) {
			const h = s.rowH[r];
			if (!h) continue;
			for (let c = ca; c <= cb; c++) {
				const w = s.colW[c];
				if (!w) continue;
				const k = cellKey(r, c);
				if (covered.has(k)) continue;
				if (!s.cells.has(k) && !s.overlay.has(k)) continue;
				const it = makeItem(s, r, c, s.x(c) - ox, s.y(r) - oy, w, h, zone, false, covered);
				if (it) items.push(it);
			}
		}
		return items;
	};

	type Line = { k: number; at: number };
	const lines = (s: SheetStore, a: number, b: number, axis: 'c' | 'r', origin: number): Line[] => {
		const out: Line[] = [];
		for (let i = a; i <= b; i++) {
			const size = axis === 'c' ? s.colW[i] : s.rowH[i];
			if (!size) continue;
			out.push({ k: i, at: (axis === 'c' ? s.x(i + 1) : s.y(i + 1)) - origin - 1 });
		}
		return out;
	};

	const panes = $derived.by(() => {
		void ver;
		void filter;
		void config;
		void colorBy;
		const s = store;
		if (!s) return null;
		const { fr, fc, FH, FW } = geo;
		const body = { r0: fr + 1, r1: s.maxRow, c0: fc + 1, c1: s.maxCol };
		return {
			corner: fr && fc ? buildPane(s, 1, fr, 1, fc, { r0: 1, r1: fr, c0: 1, c1: fc }, 0, 0) : [],
			top: fr ? buildPane(s, 1, fr, cs, ce, { r0: 1, r1: fr, c0: fc + 1, c1: s.maxCol }, FW, 0) : [],
			left: fc ? buildPane(s, rs, re, 1, fc, { r0: fr + 1, r1: s.maxRow, c0: 1, c1: fc }, 0, FH) : [],
			body: buildPane(s, rs, re, cs, ce, body, FW, FH),
			vBody: lines(s, cs, ce, 'c', FW),
			hBody: lines(s, rs, re, 'r', FH),
			vFrozen: lines(s, 1, fc, 'c', 0),
			hFrozen: lines(s, 1, fr, 'r', 0)
		};
	});

	const colHeads = $derived.by(() => {
		void ver;
		const s = store;
		if (!s) return { frozen: [], body: [] };
		const { fc, FW } = geo;
		const mk = (a: number, b: number, ox: number) => {
			const out: { c: number; x: number; w: number; label: string; gap: boolean }[] = [];
			for (let c = a; c <= b; c++) {
				const w = s.colW[c];
				if (!w) continue;
				out.push({ c, x: s.x(c) - ox, w, label: s.letter(c), gap: c > 1 && !s.colW[c - 1] });
			}
			return out;
		};
		return { frozen: mk(1, fc, 0), body: mk(cs, ce, FW) };
	});

	const rowHeads = $derived.by(() => {
		void ver;
		const s = store;
		if (!s) return { frozen: [], body: [] };
		const { fr, FH } = geo;
		const mk = (a: number, b: number, oy: number) => {
			const out: { r: number; y: number; h: number; gap: boolean; sp: SpecRowOverlay | null; spColor: string | null }[] = [];
			for (let r = a; r <= b; r++) {
				const h = s.rowH[r];
				if (!h) continue;
				const sp = s.specRows.get(r) ?? null;
				out.push({ r, y: s.y(r) - oy, h, gap: r > 1 && !s.rowH[r - 1], sp, spColor: sp ? cssColor(sp.color) : null });
			}
			return out;
		};
		return { frozen: mk(1, fr, 0), body: mk(rs, re, FH) };
	});

	// ----------------------------------------------------------------------------------- selection
	const sel = $derived(parseAddress(selected));

	const selBox = $derived.by(() => {
		void ver;
		const s = store;
		const p = sel;
		if (!s || !p || p.r > s.maxRow || p.c > s.maxCol) return null;
		const m = s.mergeAt(p.r, p.c);
		const r0 = m?.r0 ?? p.r;
		const c0 = m?.c0 ?? p.c;
		const r1 = m?.r1 ?? p.r;
		const c1 = m?.c1 ?? p.c;
		const { fr, fc } = geo;
		return {
			zone: (r0 <= fr ? (c0 <= fc ? 'corner' : 'top') : c0 <= fc ? 'left' : 'body') as 'corner' | 'top' | 'left' | 'body',
			x: s.x(c0),
			y: s.y(r0),
			w: s.x(c1 + 1) - s.x(c0),
			h: s.y(r1 + 1) - s.y(r0),
			r0,
			r1,
			c0,
			c1
		};
	});

	const select = (r: number, c: number) => {
		const s = store;
		if (!s) return;
		r = Math.max(1, Math.min(s.maxRow, r));
		c = Math.max(1, Math.min(s.maxCol, c));
		const m = s.mergeAt(r, c);
		selected = addressOf(m?.r0 ?? r, m?.c0 ?? c);
	};

	/** Scroll the minimum needed to show a cell (frozen panes never scroll in their axis). */
	const reveal = (address: string) => {
		const s = store;
		const p = parseAddress(address);
		if (!s || !p || !scroller) return;
		const m = s.mergeAt(p.r, p.c);
		const r0 = m?.r0 ?? p.r;
		const c0 = m?.c0 ?? p.c;
		const r1 = m?.r1 ?? p.r;
		const c1 = m?.c1 ?? p.c;
		const { RH, fr, fc, FH, FW } = geo;
		if (r0 > fr) {
			const top = s.y(r0);
			const bot = s.y(r1 + 1);
			const viewH = scroller.clientHeight - CH;
			if (top < scroller.scrollTop + FH) scroller.scrollTop = Math.max(0, top - FH);
			else if (bot > scroller.scrollTop + viewH) scroller.scrollTop = Math.min(top - FH, bot - viewH);
		}
		if (c0 > fc) {
			const left = s.x(c0);
			const right = s.x(c1 + 1);
			const viewW = scroller.clientWidth - RH;
			if (left < scroller.scrollLeft + FW) scroller.scrollLeft = Math.max(0, left - FW);
			else if (right > scroller.scrollLeft + viewW) scroller.scrollLeft = Math.min(left - FW, right - viewW);
		}
		readScroll();
	};

	// reveal a selection made anywhere (keys, deep link, dependents list) once the sheet is drawn
	$effect(() => {
		const a = selected;
		const rdy = ready;
		untrack(() => {
			if (rdy && a && a !== lastRevealed) {
				lastRevealed = a;
				tick().then(() => reveal(a));
			}
		});
	});

	// selection details for the formula bar
	$effect(() => {
		void ver;
		const p = sel;
		const s = store;
		untrack(() => {
			if (!onSelectInfo) return;
			if (!p || !s) return onSelectInfo(null);
			const cell = s.cell(p.r, p.c);
			onSelectInfo({
				address: addressOf(p.r, p.c),
				text: cell?.t ?? '',
				formula: cell?.f ?? null,
				overlay: s.over(p.r, p.c) ?? null,
				answerStatus: s.specStatus.get(cellKey(p.r, p.c)) ?? null,
				spec: s.spec(p.r) ?? null
			});
		});
	});

	// spec markers of this sheet: recomputed only when the store's spec rows change
	const specVer = $derived((void ver, store?.specVer ?? 0));
	$effect(() => {
		void specVer;
		const s = store;
		untrack(() => {
			if (!onSpecInfo) return;
			const by: Record<string, number> = {};
			if (s) for (const x of s.specRows.values()) by[x.status] = (by[x.status] ?? 0) + 1;
			onSpecInfo({ count: s?.specRows.size ?? 0, by_status: by });
		});
	});

	// ----------------------------------------------------------------------------------- filter matches
	const matches = $derived.by(() => {
		void ver;
		const s = store;
		if (!s || filter === 'all') return [] as { r: number; c: number }[];
		const out: { r: number; c: number }[] = [];
		for (const [k, o] of s.overlay) {
			if (!overlayMatches(o, filter, review)) continue;
			const c = k % 16400;
			out.push({ r: (k - c) / 16400, c });
		}
		return out.sort((a, b) => a.r - b.r || a.c - b.c);
	});
	const matchIndex = $derived(sel ? matches.findIndex((m) => m.r === sel.r && m.c === sel.c) : -1);

	$effect(() => {
		const info = { index: matchIndex, total: matches.length, complete: !!store && (void ver, store.complete) };
		untrack(() => onMatchInfo?.(info));
	});

	// ----------------------------------------------------------------------------------- public API
	/** Step to the next / previous cell that passes the filter. */
	export function nextMatch(dir: 1 | -1) {
		if (!matches.length) return;
		let i: number;
		if (matchIndex >= 0) i = (matchIndex + dir + matches.length) % matches.length;
		else if (sel) {
			const after = matches.findIndex((m) => m.r > sel.r || (m.r === sel.r && m.c > sel.c));
			i = dir === 1 ? (after < 0 ? 0 : after) : (after <= 0 ? matches.length - 1 : after - 1);
		} else i = dir === 1 ? 0 : matches.length - 1;
		const m = matches[i];
		select(m.r, m.c);
		const a = selected;
		if (a) tick().then(() => reveal(a));
	}

	/** Refetch every cached window of the workbook (after a review decision). */
	export function refresh() {
		invalidateWorkbookSheets(workbookId);
		store?.clearErrors();
		windowError = '';
		ver++;
	}

	/** Patch the overlay of a cell right away (the refetch confirms it). */
	export function patchOverlay(address: string, patch: Partial<ViewerOverlay>) {
		store?.patchOverlay(address, patch);
		ver++;
	}

	export function focusGrid() {
		scroller?.focus({ preventScroll: true });
	}

	const retry = () => {
		store?.clearErrors();
		windowError = '';
		ver++;
	};

	// ----------------------------------------------------------------------------------- input
	const hitTest = (e: MouseEvent): { r: number; c: number; head: 'row' | 'col' | 'corner' | null } | null => {
		const s = store;
		if (!s || !scroller) return null;
		const rect = scroller.getBoundingClientRect();
		const px = e.clientX - rect.left;
		const py = e.clientY - rect.top;
		if (px > scroller.clientWidth || py > scroller.clientHeight) return null; // scrollbars
		const { RH, FH, FW } = geo;
		const lx = px - RH;
		const ly = py - CH;
		const sx = lx < FW ? lx : lx + scroller.scrollLeft;
		const sy = ly < FH ? ly : ly + scroller.scrollTop;
		if (sx >= s.width && lx >= 0) return null;
		if (sy >= s.height && ly >= 0) return null;
		const head = px < RH && py < CH ? 'corner' : px < RH ? 'row' : py < CH ? 'col' : null;
		return { r: s.rowAt(Math.max(0, sy)), c: s.colAt(Math.max(0, sx)), head };
	};

	const onPointerDown = (e: PointerEvent) => {
		if (e.button !== 0) return;
		const h = hitTest(e);
		if (!h || h.head === 'corner') return;
		const s = store;
		if (!s) return;
		if (h.head === 'row') {
			select(h.r, Math.max(geo.fc + 1, sel?.c ?? 1));
			if (s.specRows.has(h.r) && selected) onActivate(selected, false);
			return;
		}
		if (h.head === 'col') return select(Math.max(geo.fr + 1, sel?.r ?? 1), h.c);
		select(h.r, h.c);
		const m = s.mergeAt(h.r, h.c);
		const a = addressOf(m?.r0 ?? h.r, m?.c0 ?? h.c);
		if (s.overlay.has(cellKey(m?.r0 ?? h.r, m?.c0 ?? h.c)) || s.specRows.has(m?.r0 ?? h.r)) onActivate(a, false);
	};

	const onDblClick = (e: MouseEvent) => {
		const h = hitTest(e);
		if (!h || h.head) return;
		if (selected) onActivate(selected, true);
	};

	/** Next visible row/column from i in direction d (hidden ones have size 0). */
	const step = (sizes: Float64Array, i: number, d: number, max: number) => {
		let j = i + d;
		while (j >= 1 && j <= max && !sizes[j]) j += d;
		return j < 1 || j > max ? i : j;
	};

	const onKey = (e: KeyboardEvent) => {
		const s = store;
		if (!s) return;
		if (e.key === 'Escape') {
			e.preventDefault();
			onEscape();
			return;
		}
		const cur = sel ?? { r: geo.fr + 1, c: geo.fc + 1 };
		const m = s.mergeAt(cur.r, cur.c);
		const r0 = m?.r0 ?? cur.r;
		const r1 = m?.r1 ?? cur.r;
		const c0 = m?.c0 ?? cur.c;
		const c1 = m?.c1 ?? cur.c;
		const pageRows = () => {
			const viewH = Math.max(CH, (scroller?.clientHeight ?? 400) - CH - geo.FH);
			return viewH;
		};
		let r = cur.r;
		let c = cur.c;
		switch (e.key) {
			case 'ArrowDown':
				r = step(s.rowH, r1, 1, s.maxRow);
				c = c0;
				break;
			case 'ArrowUp':
				r = step(s.rowH, r0, -1, s.maxRow);
				c = c0;
				break;
			case 'ArrowRight':
				c = step(s.colW, c1, 1, s.maxCol);
				r = r0;
				break;
			case 'ArrowLeft':
				c = step(s.colW, c0, -1, s.maxCol);
				r = r0;
				break;
			case 'PageDown':
				r = Math.min(s.maxRow, s.rowAt(s.y(r0) + pageRows()));
				break;
			case 'PageUp':
				r = Math.max(1, s.rowAt(Math.max(0, s.y(r0) - pageRows())));
				break;
			case 'Home':
				if (e.ctrlKey || e.metaKey) r = step(s.rowH, 0, 1, s.maxRow);
				c = step(s.colW, 0, 1, s.maxCol);
				break;
			case 'End':
				if (e.ctrlKey || e.metaKey) r = step(s.rowH, s.maxRow + 1, -1, s.maxRow);
				c = step(s.colW, s.maxCol + 1, -1, s.maxCol);
				break;
			case 'Enter':
				e.preventDefault();
				onActivate(addressOf(r0, c0), true);
				return;
			default:
				return;
		}
		e.preventDefault();
		select(r, c);
	};

	const specTitle = (sp: SpecRowOverlay) => `${sp.label}${sp.finding ? `: ${sp.finding}` : ''}`;

	// screen-reader summary of the selection
	const announce = $derived.by(() => {
		void ver;
		const s = store;
		const p = sel;
		if (!s || !p) return '';
		const cell = s.cell(p.r, p.c);
		const o = s.over(p.r, p.c);
		const sp = s.spec(p.r);
		return [
			addressOf(p.r, p.c),
			cell?.t ? cell.t : 'empty',
			o ? `Copilot: ${statusLabel(config, o.status)}${o.edited ? ', edited' : ''}${o.needs_recheck ? ', needs recheck' : ''}` : '',
			sp ? `Spec check: ${sp.label}${sp.finding ? `, ${sp.finding}` : ''}` : ''
		]
			.filter(Boolean)
			.join(', ');
	});
</script>

{#snippet cells(items: Item[])}
	{#each items as it (it.k)}
		<div
			class="cell absolute flex {it.cls}"
			class:opacity-30={it.dim}
			style={it.style}
			title={it.title || undefined}
		>
			<span class="block overflow-hidden px-[3px] leading-[15px] text-ellipsis whitespace-pre" style={it.textStyle}>{it.text}</span>
			{#if it.o}
				{#if it.marker}<span class="pointer-events-none absolute top-0 left-px text-[8px] leading-[9px] font-semibold opacity-80" aria-hidden="true">{it.marker}</span>{/if}
				{#if it.o.edited}<span class="pointer-events-none absolute top-0 right-0 size-0 border-t-[7px] border-l-[7px] border-t-current border-l-transparent" aria-hidden="true"></span>{/if}
				{#if it.o.needs_recheck}<span class="pointer-events-none absolute right-px bottom-0 text-[9px] leading-[10px] font-bold" aria-hidden="true">↻</span>{/if}
			{:else if it.rc}
				<span class="pointer-events-none absolute right-px bottom-0 text-[9px] leading-[10px] font-bold" aria-hidden="true">↻</span>
			{/if}
		</div>
	{/each}
{/snippet}

{#snippet specMark(sp: SpecRowOverlay | null, color: string | null)}
	{#if sp}<span class="pointer-events-none absolute inset-y-px left-px w-[5px] rounded-[2px] {color ? '' : 'bg-current'}" style={color ? `background:${color}` : undefined} aria-hidden="true"></span>{/if}
{/snippet}

{#snippet gridlines(v: Line[], h: Line[], width: number, height: number)}
	{#each v as l (l.k)}<div class="pointer-events-none absolute top-0 w-px bg-base-150 dark:bg-base-800" style="left:{l.at}px;height:{height}px"></div>{/each}
	{#each h as l (l.k)}<div class="pointer-events-none absolute left-0 h-px bg-base-150 dark:bg-base-800" style="top:{l.at}px;width:{width}px"></div>{/each}
{/snippet}

{#snippet selection(zone: 'corner' | 'top' | 'left' | 'body', ox: number, oy: number)}
	{#if selBox && selBox.zone === zone}
		<div
			class="pointer-events-none absolute z-[2] rounded-[1px] ring-2 ring-sky-500 ring-inset"
			style="left:{selBox.x - ox}px;top:{selBox.y - oy}px;width:{Math.max(2, selBox.w)}px;height:{Math.max(2, selBox.h)}px"
		></div>
	{/if}
{/snippet}

<div class="relative h-full min-h-0 w-full">
	<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
	<div
		bind:this={scroller}
		class="sheet-scroller h-full w-full overflow-auto overscroll-contain rounded-2xl border border-base-200 bg-base-0 text-[12px] text-base-900 outline-none focus-visible:ring-2 focus-visible:ring-sky-500/60 dark:border-base-800 dark:bg-base-900 dark:text-base-100"
		tabindex="0"
		role="grid"
		aria-label="Sheet {sheet.name}"
		aria-rowcount={store?.maxRow ?? sheet.max_row}
		aria-colcount={store?.maxCol ?? sheet.max_col}
		aria-describedby="sheet-grid-live"
		onscroll={readScroll}
		onpointerdown={onPointerDown}
		ondblclick={onDblClick}
		onkeydown={onKey}
	>
		{#if store && panes}
			{@const g = geo}
			<div class="relative" style="width:{g.RH + g.W}px;height:{CH + g.H}px">
				<!-- top band: corner + column letters + frozen rows -->
				<div class="sticky top-0 z-20 flex" style="height:{CH + g.FH}px;width:{g.RH + g.W}px">
					<div class="sticky left-0 z-10 shrink-0 overflow-clip bg-base-0 dark:bg-base-900" style="width:{g.RH + g.FW}px;height:{CH + g.FH}px">
						<div class="absolute top-0 left-0 border-r border-b border-base-200 bg-base-50 dark:border-base-750 dark:bg-base-850" style="width:{g.RH}px;height:{CH}px"></div>
						{#each colHeads.frozen as h (h.c)}
							<div
								class="absolute top-0 flex items-center justify-center border-r border-b border-base-200 text-[11px] text-base-500 dark:border-base-750 {selBox && h.c >= selBox.c0 && h.c <= selBox.c1 ? 'bg-sky-500/15 font-medium text-base-800 dark:text-base-100' : 'bg-base-50 dark:bg-base-850'} {h.gap ? 'border-l-2 border-l-base-400' : ''}"
								style="left:{g.RH + h.x}px;width:{h.w}px;height:{CH}px"
							>{h.label}</div>
						{/each}
						{#each rowHeads.frozen as h (h.r)}
							<div
								class="absolute left-0 flex items-center justify-end border-r border-b border-base-200 pr-1.5 text-[11px] text-base-500 tabular-nums dark:border-base-750 {selBox && h.r >= selBox.r0 && h.r <= selBox.r1 ? 'bg-sky-500/15 font-medium text-base-800 dark:text-base-100' : 'bg-base-50 dark:bg-base-850'} {h.gap ? 'border-t-2 border-t-base-400' : ''}"
								style="top:{CH + h.y}px;width:{g.RH}px;height:{h.h}px"
								title={h.sp ? specTitle(h.sp) : undefined}
							>{@render specMark(h.sp, h.spColor)}{h.r}</div>
						{/each}
						{#if g.fr && g.fc}
							<div class="absolute overflow-clip" style="left:{g.RH}px;top:{CH}px;width:{g.FW}px;height:{g.FH}px">
								{@render gridlines(panes.vFrozen, panes.hFrozen, g.FW, g.FH)}
								{@render cells(panes.corner)}
								{@render selection('corner', 0, 0)}
							</div>
						{/if}
						<div class="pointer-events-none absolute right-0 bottom-0 h-px bg-base-300 dark:bg-base-700" style="width:{g.FW}px" class:hidden={!g.fr}></div>
						<div class="pointer-events-none absolute top-0 right-0 w-px bg-base-300 dark:bg-base-700" style="height:{CH + g.FH}px" class:hidden={!g.fc}></div>
					</div>
					<div class="relative shrink-0 overflow-clip bg-base-0 dark:bg-base-900" style="width:{g.W - g.FW}px;height:{CH + g.FH}px">
						{#each colHeads.body as h (h.c)}
							<div
								class="absolute top-0 flex items-center justify-center border-r border-b border-base-200 text-[11px] text-base-500 dark:border-base-750 {selBox && h.c >= selBox.c0 && h.c <= selBox.c1 ? 'bg-sky-500/15 font-medium text-base-800 dark:text-base-100' : 'bg-base-50 dark:bg-base-850'} {h.gap ? 'border-l-2 border-l-base-400' : ''}"
								style="left:{h.x}px;width:{h.w}px;height:{CH}px"
							>{h.label}</div>
						{/each}
						{#if g.fr}
							<div class="absolute left-0 overflow-clip" style="top:{CH}px;width:{g.W - g.FW}px;height:{g.FH}px">
								{@render gridlines(panes.vBody, panes.hFrozen, g.W - g.FW, g.FH)}
								{@render cells(panes.top)}
								{@render selection('top', g.FW, 0)}
							</div>
							<div class="pointer-events-none absolute bottom-0 left-0 h-px w-full bg-base-300 dark:bg-base-700"></div>
						{/if}
					</div>
				</div>

				<!-- lower band: row numbers + frozen columns, body -->
				<div class="flex" style="height:{g.H - g.FH}px;width:{g.RH + g.W}px">
					<div class="sticky left-0 z-10 shrink-0 overflow-clip bg-base-0 dark:bg-base-900" style="width:{g.RH + g.FW}px;height:{g.H - g.FH}px">
						{#each rowHeads.body as h (h.r)}
							<div
								class="absolute left-0 flex items-center justify-end border-r border-b border-base-200 pr-1.5 text-[11px] text-base-500 tabular-nums dark:border-base-750 {selBox && h.r >= selBox.r0 && h.r <= selBox.r1 ? 'bg-sky-500/15 font-medium text-base-800 dark:text-base-100' : 'bg-base-50 dark:bg-base-850'} {h.gap ? 'border-t-2 border-t-base-400' : ''}"
								style="top:{h.y}px;width:{g.RH}px;height:{h.h}px"
								title={h.sp ? specTitle(h.sp) : undefined}
							>{@render specMark(h.sp, h.spColor)}{h.r}</div>
						{/each}
						{#if g.fc}
							<div class="absolute top-0 overflow-clip" style="left:{g.RH}px;width:{g.FW}px;height:{g.H - g.FH}px">
								{@render gridlines(panes.vFrozen, panes.hBody, g.FW, g.H - g.FH)}
								{@render cells(panes.left)}
								{@render selection('left', 0, g.FH)}
							</div>
							<div class="pointer-events-none absolute top-0 right-0 h-full w-px bg-base-300 dark:bg-base-700"></div>
						{/if}
					</div>
					<div class="relative shrink-0 overflow-clip" style="width:{g.W - g.FW}px;height:{g.H - g.FH}px">
						{@render gridlines(panes.vBody, panes.hBody, g.W - g.FW, g.H - g.FH)}
						{@render cells(panes.body)}
						{@render selection('body', g.FW, g.FH)}
					</div>
				</div>
			</div>
		{/if}
	</div>

	<div id="sheet-grid-live" class="sr-only" aria-live="polite">{announce}</div>

	{#if fatal}
		<div class="absolute inset-0 flex flex-col items-center justify-center gap-2 rounded-2xl bg-base-0/90 px-6 text-center dark:bg-base-900/90">
			<Icon name="alert" class="size-6 text-red-500" />
			<div class="text-sm font-medium">Could not load this sheet</div>
			<div class="max-w-md text-xs text-base-500">{fatal}</div>
		</div>
	{:else if !ready}
		<div class="absolute inset-0 flex items-center justify-center rounded-2xl bg-base-0 dark:bg-base-900" aria-hidden="true">
			<div class="flex items-center gap-2 text-sm text-base-500"><Spinner className="size-4" />Loading {sheet.name}…</div>
		</div>
	{/if}

	<div class="pointer-events-none absolute right-4 bottom-4 flex items-center gap-2">
		{#if windowError && ready}
			<span class="pointer-events-auto inline-flex items-center gap-1.5 rounded-full bg-red-500/10 px-2.5 py-1 text-xs text-red-700 shadow-sm backdrop-blur dark:text-red-300">
				<Icon name="alert" class="size-3.5" />Some cells failed to load
				<button class="underline" onclick={retry}>Retry</button>
			</span>
		{/if}
		{#if loadingNow && ready}
			<span class="rounded-full bg-base-0/90 p-1.5 shadow-sm dark:bg-base-850/90" title="Loading cells"><Spinner className="size-3.5" /></span>
		{/if}
	</div>
</div>

<style>
	.cell {
		box-sizing: border-box;
	}
	.sheet-scroller {
		overflow-anchor: none;
		contain: layout paint;
	}
</style>
