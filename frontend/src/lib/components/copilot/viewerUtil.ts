// Workbook viewer helpers: everything visual about Copilot cells (labels, colours, markers, review decisions)
// is read from the `copilot_viewer` ruleset (ViewerConfig). This module only translates it to CSS.
import type { CellBorder, CellStyle, SpecRowOverlay, ViewerConfig, ViewerOverlay, ViewerStyle } from '$lib/api';

export type GridFilter = 'all' | 'copilot' | 'review';
/** What colours the Copilot cells: the review status (copilot_viewer) or the spec answer status (copilot_status). */
export type GridColorBy = 'status' | 'answer';
export type SelectInfo = {
	address: string;
	text: string;
	formula: string | null;
	overlay: ViewerOverlay | null;
	/** Spec answer status of the cell (ANSWERED ...), when the window carried it. */
	answerStatus: string | null;
	/** The spec check marker of the selected row, when the row was checked. */
	spec: SpecRowOverlay | null;
};
/** Spec check markers known for the shown sheet. */
export type SpecInfo = { count: number; by_status: Record<string, number> };
/** One spec status of the viewer legend. */
export type SpecLegendItem = { status: string; label: string; color: string | null; count: number };
export type MatchInfo = { index: number; total: number; complete: boolean };

export const humanize = (s: string | null | undefined) =>
	(s ?? '').replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());

export const statusStyle = (cfg: ViewerConfig | null, status: string | null | undefined): ViewerStyle | null =>
	(cfg && status ? cfg.status_styles[status] : null) ?? null;

export const statusLabel = (cfg: ViewerConfig | null, status: string | null | undefined) =>
	statusStyle(cfg, status)?.label || humanize(status);

export const fillMethodLabel = (cfg: ViewerConfig | null, m: string | null | undefined) =>
	(cfg && m ? cfg.fill_methods[m]?.label : null) || humanize(m);

/** The one or two characters drawn in a Copilot cell's corner for its fill method. */
export const fillMethodMarker = (cfg: ViewerConfig | null, m: string | null | undefined) => {
	if (!m) return '';
	const fm = cfg?.fill_methods[m];
	const mk = fm?.marker ?? (fm?.['short'] as string | undefined);
	if (mk) return String(mk).slice(0, 2);
	return (fm?.label || m).trim().charAt(0).toUpperCase();
};

export const decisionLabel = (cfg: ViewerConfig | null, d: string) => {
	const labels = (cfg?.['decision_labels'] ?? null) as Record<string, string> | null;
	return labels?.[d] || humanize(d);
};

/** Statuses of the ruleset's review group (the group whose name mentions "review"). */
export const reviewStatuses = (cfg: ViewerConfig | null): Set<string> => {
	const g = cfg?.status_groups ?? {};
	const key = Object.keys(g).find((k) => /review/i.test(k));
	return new Set(key ? g[key] : []);
};

export const overlayMatches = (o: ViewerOverlay | undefined, filter: GridFilter, review: Set<string>) => {
	if (filter === 'all') return true;
	if (!o) return false;
	if (filter === 'copilot') return true;
	return !!o.needs_recheck || review.has(o.status);
};

const HEX = /^#?([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i;
/** "#RRGGBB" / "RRGGBB" / "AARRGGBB" / any CSS colour -> a CSS colour (null when empty). */
export const cssColor = (v: string | null | undefined): string | null => {
	if (!v) return null;
	const s = String(v).trim();
	const m = HEX.exec(s);
	if (m) {
		const h = m[1];
		return h.length === 8 ? `#${h.slice(2)}` : `#${h}`;
	}
	return s;
};

/** Relative luminance of a hex colour (null when not hex): picks readable text on API backgrounds. */
export const luminance = (v: string | null | undefined): number | null => {
	const c = cssColor(v);
	const m = c ? /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(c) : null;
	if (!m) return null;
	let h = m[1];
	if (h.length === 3) h = h.split('').map((x) => x + x).join('');
	const [r, g, b] = [0, 2, 4].map((i) => {
		const x = parseInt(h.slice(i, i + 2), 16) / 255;
		return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
	});
	return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};

const BORDER_W: Record<string, string> = {
	hair: '1px dotted',
	dotted: '1px dotted',
	dashed: '1px dashed',
	thin: '1px solid',
	dashdot: '1px dashed',
	dashdotdot: '1px dashed',
	mediumdashed: '2px dashed',
	mediumdashdot: '2px dashed',
	slantdashdot: '2px dashed',
	medium: '2px solid',
	thick: '3px solid',
	double: '3px double'
};

/** Border edge from the API ("thin", "thin #000000", "#000000", {style, color}) -> CSS (theme-coloured by default). */
export const borderCss = (b: CellBorder | undefined): string | null => {
	if (!b) return null;
	let style = '';
	let color: string | null = null;
	if (typeof b === 'string') {
		for (const part of b.trim().split(/\s+/)) {
			if (HEX.test(part) || part.startsWith('rgb')) color = cssColor(part);
			else style = part.toLowerCase();
		}
		if (!style && color) style = 'thin';
	} else {
		style = String(b.style ?? 'thin').toLowerCase();
		color = cssColor(b.color ?? null);
		if (b.width) return `${b.width}px solid ${color ?? 'currentColor'}`;
	}
	if (!style || style === 'none') return null;
	return `${BORDER_W[style] ?? '1px solid'} ${color ?? 'var(--color-base-700)'}`;
};

/** Inline CSS for a cell's own style (st). */
export const cellCss = (st: CellStyle | null | undefined): string => {
	if (!st) return '';
	const out: string[] = [];
	const bg = cssColor(st.bg);
	const fg = cssColor(st.fg);
	if (bg) out.push(`background:${bg}`);
	if (fg) out.push(`color:${fg}`);
	if (st.b) out.push('font-weight:600');
	if (st.i) out.push('font-style:italic');
	if (st.u) out.push('text-decoration:underline');
	if (st.bd) {
		const e = st.bd;
		const t = borderCss(e.t);
		const r = borderCss(e.r);
		const b = borderCss(e.b);
		const l = borderCss(e.l);
		if (t) out.push(`border-top:${t}`);
		if (r) out.push(`border-right:${r}`);
		if (b) out.push(`border-bottom:${b}`);
		if (l) out.push(`border-left:${l}`);
	}
	return out.join(';');
};

/** Inline CSS for a style object from the config (status or dependent style). */
export const configCss = (s: ViewerStyle | null | undefined, kind: 'cell' | 'swatch' = 'cell'): string => {
	if (!s) return '';
	const out: string[] = [];
	const bg = cssColor(s.bg);
	const fg = cssColor(s.fg);
	const bd = cssColor(s.border);
	if (bg) out.push(`background:${bg}`);
	if (fg) out.push(`color:${fg}`);
	if (bd) out.push(kind === 'cell' ? `box-shadow:inset 0 0 0 1.5px ${bd}` : `border:1.5px solid ${bd}`);
	return out.join(';');
};

export const fmtValue = (v: unknown): string => {
	if (v === null || v === undefined || v === '') return '';
	if (typeof v === 'number') return Number.isInteger(v) ? v.toLocaleString() : (+v.toFixed(4)).toLocaleString();
	if (typeof v === 'object') {
		const o = v as Record<string, unknown>;
		if ('value' in o) return `${fmtValue(o.value)}${o.unit ? ` ${o.unit}` : ''}`;
		return JSON.stringify(v);
	}
	return String(v);
};

export const fmtWhen = (s: string | null | undefined) => {
	if (!s) return '';
	const d = new Date(s);
	return Number.isNaN(d.getTime()) ? s : d.toLocaleString();
};

/** Parse a reviewer's typed value: blank -> null (never 0), numbers (with thousands commas) -> number. */
export const parseTypedValue = (s: string): number | string | null => {
	const t = s.trim();
	if (t === '') return null;
	const n = Number(t.replace(/,/g, ''));
	return Number.isFinite(n) && /^[-+]?[\d,]*\.?\d+(e[-+]?\d+)?$/i.test(t) ? n : t;
};
