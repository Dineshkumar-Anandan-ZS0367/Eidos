// Shared helpers for the BOQ Copilot screens: status labels and tones, tolerant field access on answer rows,
// evidence boxes and links into the page viewer.
import { pageCropUrl, pageImageUrl, qs, resolveEidosUrl, type BBox } from '$lib/api';
import type { CopilotAnswer, CopilotRun, EvidenceItem, WorkbookDetail } from '$lib/api/copilot';
import type { Tone } from '$lib/components/eidos/util';

// ------------------------------------------------------------------------------------------- workbook status
export const WORKBOOK_STATUS: Record<string, { label: string; tone: Tone; hint: string }> = {
	uploaded: { label: 'Uploaded', tone: 'gray', hint: 'Stored; not profiled yet' },
	profiled: { label: 'Profiled', tone: 'gray', hint: 'Structure read; no schema proposal yet' },
	proposed: { label: 'Proposed', tone: 'amber', hint: 'Schema proposed: waiting for your review' },
	approved: { label: 'Approved', tone: 'blue', hint: 'Schema approved; normalize next' },
	normalized: { label: 'Normalized', tone: 'blue', hint: 'Requirements ready to run' },
	running: { label: 'Running', tone: 'blue', hint: 'Finding answers in the evidence' },
	answered: { label: 'Answered', tone: 'amber', hint: 'Results waiting for your review' },
	reviewed: { label: 'Reviewed', tone: 'green', hint: 'Results reviewed' },
	exported: { label: 'Exported', tone: 'green', hint: 'Filled workbook exported' },
	failed: { label: 'Failed', tone: 'red', hint: 'Something went wrong' }
};

export const workbookStatus = (s: string | null | undefined) =>
	WORKBOOK_STATUS[(s ?? '').toLowerCase()] ?? {
		label: s ? s.replace(/_/g, ' ') : 'Unknown',
		tone: 'gray' as Tone,
		hint: ''
	};

/** Order of the workbook lifecycle, to know which steps are done. */
export const WORKBOOK_ORDER = [
	'uploaded',
	'profiled',
	'proposed',
	'approved',
	'normalized',
	'running',
	'answered',
	'reviewed',
	'exported'
];
export const statusAtLeast = (s: string | null | undefined, min: string) =>
	WORKBOOK_ORDER.indexOf((s ?? '').toLowerCase()) >= WORKBOOK_ORDER.indexOf(min);

// ------------------------------------------------------------------------------------------- answer status
export const ANSWER_STATUS: Record<string, { label: string; tone: Tone; dot: string }> = {
	pending: { label: 'Pending', tone: 'gray', dot: 'bg-base-400' },
	supported: { label: 'Supported', tone: 'green', dot: 'bg-emerald-500' },
	calculated: { label: 'Calculated', tone: 'blue', dot: 'bg-sky-500' },
	needs_review: { label: 'Needs review', tone: 'amber', dot: 'bg-amber-500' },
	conflict: { label: 'Conflict', tone: 'red', dot: 'bg-red-500' },
	not_found: { label: 'Not found', tone: 'gray', dot: 'bg-base-400' },
	approved: { label: 'Approved', tone: 'green', dot: 'bg-emerald-600' },
	rejected: { label: 'Rejected', tone: 'red', dot: 'bg-red-600' }
};
export const answerStatus = (s: string | null | undefined) =>
	ANSWER_STATUS[(s ?? '').toLowerCase()] ?? { label: s ?? '–', tone: 'gray' as Tone, dot: 'bg-base-400' };

export const BASIS_LABEL: Record<string, string> = {
	direct_extraction: 'Direct extraction',
	calculated: 'Calculated',
	aggregated: 'Aggregated',
	not_found: 'Not found'
};

/** The HITL #2 groups (spec §12), in review order. */
export const RESULT_GROUPS: { status: string; label: string }[] = [
	{ status: 'supported', label: 'Supported' },
	{ status: 'calculated', label: 'Calculated' },
	{ status: 'needs_review', label: 'Needs review' },
	{ status: 'conflict', label: 'Conflict' },
	{ status: 'not_found', label: 'Not found' },
	{ status: 'approved', label: 'Approved' },
	{ status: 'rejected', label: 'Rejected' }
];

// ------------------------------------------------------------------------------------------- answer row fields
export const ansSheet = (a: CopilotAnswer) => a.requirement?.sheet_name ?? a.sheet_name ?? '';
export const ansCell = (a: CopilotAnswer) =>
	a.requirement?.target?.cell ?? a.cell ?? a.target?.cell ?? '';
export const ansItemCode = (a: CopilotAnswer) => a.requirement?.item_code ?? a.item_code ?? '';
export const ansDescription = (a: CopilotAnswer) =>
	a.requirement?.description_raw ?? a.description_raw ?? a.description ?? '';
export const ansParents = (a: CopilotAnswer): string[] =>
	a.requirement?.parent_context ?? a.parent_context ?? [];
export const ansDimension = (a: CopilotAnswer) => {
	const d = a.requirement?.dimension ?? a.dimension ?? null;
	return d?.label ? String(d.label) : '';
};
export const ansDimensionKind = (a: CopilotAnswer) => {
	const d = a.requirement?.dimension ?? a.dimension ?? null;
	return d?.kind ? String(d.kind) : '';
};
export const ansReqUnit = (a: CopilotAnswer) =>
	a.requirement?.unit_normalized ??
	a.requirement?.unit_raw ??
	a.unit_normalized ??
	a.unit_raw ??
	a.unit ??
	'';
export const ansRemarks = (a: CopilotAnswer) => a.requirement?.remarks ?? a.remarks ?? '';

/** The effective value: an engineer's correction wins over the computed one. */
export const ansValue = (a: CopilotAnswer) => a.corrected_value ?? a.effective_value ?? a.value ?? null;

export const fmtNum = (v: unknown): string => {
	if (v === null || v === undefined || v === '') return '';
	if (typeof v === 'number')
		return Number.isInteger(v) ? v.toLocaleString() : (+v.toFixed(3)).toLocaleString();
	if (typeof v === 'object') return JSON.stringify(v);
	return String(v);
};

export const fmtConfidence = (c: number | null | undefined) =>
	c === null || c === undefined || !Number.isFinite(c) ? '' : `${Math.round((c <= 1 ? c * 100 : c))}%`;

export const confidenceTone = (c: number | null | undefined) => {
	if (c === null || c === undefined) return 'text-base-400';
	const p = c <= 1 ? c : c / 100;
	return p >= 0.8
		? 'text-emerald-600 dark:text-emerald-400'
		: p >= 0.5
			? 'text-amber-600 dark:text-amber-400'
			: 'text-red-600 dark:text-red-400';
};

// ------------------------------------------------------------------------------------------- validation checks
export type Check = { key: string; label: string; ok: boolean | null; detail: string };

const humanKey = (k: string) =>
	k
		.replace(/_valid$|_ok$/, '')
		.replace(/_/g, ' ')
		.replace(/^\w/, (c) => c.toUpperCase());

/** Structured validation keys shown by AnswerTrace (status, factors, sufficiency, query plan), not as checks. */
export const TRACE_VALIDATION_KEYS = new Set([
	'orchestration',
	'confidence_factors',
	'acceptance',
	'sufficiency',
	'evidence_query_ids',
	'spec_status'
]);

/** validation {unit_valid: true, location: {ok, message}, notes: "..."} -> rows. */
export const validationChecks = (v: Record<string, unknown> | null | undefined): Check[] => {
	if (!v) return [];
	const out: Check[] = [];
	for (const [k, raw] of Object.entries(v)) {
		if (raw === null || raw === undefined || TRACE_VALIDATION_KEYS.has(k)) continue;
		if (typeof raw === 'boolean') out.push({ key: k, label: humanKey(k), ok: raw, detail: '' });
		else if (typeof raw === 'object' && !Array.isArray(raw)) {
			const o = raw as Record<string, unknown>;
			const ok = o.ok ?? o.passed ?? o.valid ?? o.status;
			out.push({
				key: k,
				label: humanKey(k),
				ok:
					typeof ok === 'boolean'
						? ok
						: ok === 'passed' || ok === 'ok'
							? true
							: ok === 'failed'
								? false
								: null,
				detail: String(o.message ?? o.detail ?? o.reason ?? '')
			});
		} else if (Array.isArray(raw)) {
			if (raw.length)
				out.push({ key: k, label: humanKey(k), ok: null, detail: raw.map((x) => (typeof x === 'string' ? x : JSON.stringify(x))).join('; ') });
		} else {
			const s = String(raw);
			out.push({
				key: k,
				label: humanKey(k),
				ok: s === 'passed' || s === 'ok' ? true : s === 'failed' ? false : null,
				detail: s === 'passed' || s === 'ok' || s === 'failed' ? '' : s
			});
		}
	}
	return out;
};

// ------------------------------------------------------------------------------------------- evidence
/** Evidence bbox in any of {x0,y0,x1,y1} / {l,t,r,b} / {left,top,right,bottom} / [x0,y0,x1,y1], normalised 0..1. */
export const evidenceBox = (ev: EvidenceItem): BBox | null => {
	const b = ev.bbox;
	if (!b) return null;
	let v: unknown[];
	if (Array.isArray(b)) v = b.slice(0, 4);
	else {
		const o = b as Record<string, unknown>;
		v =
			'x0' in o
				? [o.x0, o.y0, o.x1, o.y1]
				: 'l' in o
					? [o.l, o.t, o.r, o.b]
					: 'left' in o
						? [o.left, o.top, o.right, o.bottom]
						: [];
	}
	const n = v.map((x) => Number(x));
	if (n.length !== 4 || n.some((x) => !Number.isFinite(x))) return null;
	// same tolerance as the page viewer: percent or per-mille instead of 0..1
	const m = Math.max(...n);
	const scale = m > 100 ? 1000 : m > 1.0001 ? 100 : 1;
	const [x0, y0, x1, y1] = n.map((x) => Math.max(0, Math.min(1, x / scale)));
	if (x1 === x0 || y1 === y0) return null;
	return { x0: Math.min(x0, x1), y0: Math.min(y0, y1), x1: Math.max(x0, x1), y1: Math.max(y0, y1) };
};

export const evidenceThumb = (ev: EvidenceItem): string | null => {
	if (ev.crop_url) return resolveEidosUrl(ev.crop_url);
	const box = evidenceBox(ev);
	if (ev.page_id && box) return pageCropUrl(ev.page_id, box, 520);
	if (ev.image_url) return resolveEidosUrl(ev.image_url);
	if (ev.page_id) return pageImageUrl(ev.page_id, 420);
	return null;
};

/** Page viewer link: page number (or page id), highlighted box, region and a label. */
export const evidenceHref = (ev: EvidenceItem, label?: string | null): string | null => {
	const vid = ev.document_version_id;
	if (!vid || (!ev.page_number && !ev.page_id)) return null;
	const p: Record<string, string | number | null | undefined> = { vid, page: ev.page_number ?? undefined };
	if (!ev.page_number && ev.page_id) p.page_id = ev.page_id;
	const box = evidenceBox(ev);
	if (box) Object.assign(p, box);
	if (ev.region_id) p.region = ev.region_id;
	if (label) p.label = label;
	return `/eidos/page${qs(p)}`;
};

/**
 * Page viewer link of a specification page. The spec rows are read from the evidence versions the spec mapping
 * was made on; the findings carry only a page number, so the first version is the one linked.
 */
/** Link to a spec page: the page's own evidence version when the finding carries it, else the first mapping version. */
export const specPageHref = (
	versionIds: string[] | null | undefined,
	page: number | null | undefined,
	label?: string | null,
	versionId?: string | null
) => {
	const v = versionId || versionIds?.[0];
	return v && page ? evidenceHref({ document_version_id: v, page_number: page }, label) : null;
};

export const RETRIEVAL_LABEL: Record<string, string> = {
	docling_graph: 'Docling graph',
	identifier: 'Identifier',
	structured: 'Structured',
	lexical: 'Lexical',
	text: 'Text vector',
	graph: 'Graph',
	visual: 'Visual (ColQwen)',
	vlm: 'Vision model'
};

// ------------------------------------------------------------------------------------------- runs
export const runFromDetail = (d: WorkbookDetail | null): CopilotRun | null => {
	if (!d) return null;
	return d.active_run ?? d.latest_run ?? d.run ?? (Array.isArray(d.runs) && d.runs.length ? d.runs[0] : null);
};

export const copilotRunPct = (r: CopilotRun | null): number => {
	if (!r) return 0;
	if (r.state === 'completed') return 100;
	const p = r.progress;
	if (typeof p?.pct === 'number') return Math.max(0, Math.min(100, p.pct));
	const total = Number(p?.total ?? 0);
	const done = Number(p?.done ?? 0) + Number(p?.failed ?? 0);
	return total > 0 ? Math.max(0, Math.min(100, (done / total) * 100)) : 0;
};

const RUN_KEY = (wb: string) => `eidos.copilot.run.${wb}`;
export const rememberRun = (wb: string, runId: string) => {
	try {
		localStorage.setItem(RUN_KEY(wb), runId);
	} catch {
		/* ignore */
	}
};
export const rememberedRun = (wb: string): string | null => {
	try {
		return localStorage.getItem(RUN_KEY(wb));
	} catch {
		return null;
	}
};

export const parseIntList = (s: string): number[] =>
	s
		.split(/[\s,;]+/)
		.map((x) => x.trim())
		.filter(Boolean)
		.flatMap((x) => {
			const m = /^(\d+)\s*-\s*(\d+)$/.exec(x);
			if (m) {
				const a = +m[1];
				const b = +m[2];
				if (b >= a && b - a <= 500) return Array.from({ length: b - a + 1 }, (_, i) => a + i);
			}
			const n = parseInt(x, 10);
			return Number.isFinite(n) && n > 0 ? [n] : [];
		});

/** Compact "1-3, 7" display of a row list. */
export const formatIntList = (xs: number[] | null | undefined): string => {
	if (!xs?.length) return '';
	const s = [...new Set(xs)].sort((a, b) => a - b);
	const out: string[] = [];
	let start = s[0];
	let prev = s[0];
	for (let i = 1; i <= s.length; i++) {
		const x = s[i];
		if (x === prev + 1) {
			prev = x;
			continue;
		}
		out.push(start === prev ? `${start}` : `${start}-${prev}`);
		start = x;
		prev = x;
	}
	return out.join(', ');
};

export const btn =
	'inline-flex items-center gap-1.5 rounded-full border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 disabled:opacity-40 disabled:cursor-not-allowed dark:border-base-750 dark:hover:bg-base-800';
export const btnPrimary =
	'inline-flex items-center gap-1.5 rounded-full bg-base-900 px-3.5 py-1.5 text-sm text-white transition hover:opacity-85 disabled:opacity-40 disabled:cursor-not-allowed dark:bg-base-0 dark:text-base-900';
export const card = 'rounded-3xl border border-base-200 p-4 dark:border-base-800';
export const input =
	'rounded-lg border border-base-200 bg-transparent px-2 py-1 text-sm outline-none transition focus:border-base-400 dark:border-base-750 dark:focus:border-base-500';
