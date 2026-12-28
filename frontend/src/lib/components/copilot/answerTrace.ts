// Labels and colours for the evidence-accuracy views: the spec answer status (ruleset copilot_status), the
// confidence factors, the sufficiency decision and the applicability actions.
//
// The spec status labels / colours live in the backend ruleset `copilot_status`, which no endpoint serves yet
// (the diagnosis carries the label of one cell only). STATUS_DEFAULTS below mirrors eidos.copilot.status
// STATUS_DEFAULTS; when the viewer config ever carries `spec_status_styles` (or a `copilot_status.styles` map)
// those win, so a ruleset change reaches the UI without a frontend change.
import type { ViewerConfig, ViewerStyle } from '$lib/api';
import { humanize } from './viewerUtil';

export const SPEC_STATUS_DEFAULTS: Record<string, Required<Pick<ViewerStyle, 'label' | 'bg' | 'fg' | 'border'>>> = {
	ANSWERED: { label: 'Answered', bg: '#E2EFDA', fg: '#375623', border: '#70AD47' },
	NEEDS_MORE_EVIDENCE: { label: 'Needs more evidence', bg: '#FFF2CC', fg: '#7F6000', border: '#BF9000' },
	CONFLICTING_EVIDENCE: { label: 'Conflicting evidence', bg: '#F8CBAD', fg: '#843C0C', border: '#C55A11' },
	NEEDS_HUMAN_REVIEW: { label: 'Needs human review', bg: '#FFEB9C', fg: '#7F6000', border: '#BF9000' },
	NOT_APPLICABLE: { label: 'Not applicable', bg: '#F2F2F2', fg: '#7F7F7F', border: '#BFBFBF' },
	NOT_FOUND: { label: 'Not found', bg: '#EDEDED', fg: '#595959', border: '#A6A6A6' },
	CALCULATION_ERROR: { label: 'Calculation error', bg: '#FFC7CE', fg: '#9C0006', border: '#C00000' },
	NOT_RUN: { label: 'Not run yet', bg: '#FFFFFF', fg: '#7F7F7F', border: '#7F7F7F' },
	EXISTING_KEPT: { label: 'Existing value kept', bg: '#DDEBF7', fg: '#1F4E78', border: '#5B9BD5' }
};
export const SPEC_STATUS_ORDER = Object.keys(SPEC_STATUS_DEFAULTS);

const obj = (v: unknown): Record<string, unknown> | null =>
	v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null;

/** Styles from the config when it carries them (spec_status_styles | copilot_status.styles + labels). */
const configured = (cfg: ViewerConfig | null): Record<string, ViewerStyle> | null => {
	if (!cfg) return null;
	const direct = obj(cfg['spec_status_styles']);
	if (direct) return direct as Record<string, ViewerStyle>;
	const cs = obj(cfg['copilot_status']);
	const styles = obj(cs?.styles);
	if (!styles) return null;
	const labels = obj(cs?.labels) ?? {};
	const out: Record<string, ViewerStyle> = {};
	for (const [k, v] of Object.entries(styles)) out[k] = { ...(obj(v) ?? {}), label: (labels[k] as string) ?? null };
	return out;
};

/** Style map (config over the defaults), computed once per config: the grid only does map lookups. */
export const specStatusStyles = (cfg: ViewerConfig | null): Record<string, ViewerStyle> => {
	const c = configured(cfg) ?? {};
	const out: Record<string, ViewerStyle> = {};
	for (const k of new Set([...SPEC_STATUS_ORDER, ...Object.keys(c)])) {
		const d = SPEC_STATUS_DEFAULTS[k] ?? { label: humanize(k.toLowerCase()), bg: null, fg: null, border: null };
		const x = c[k] ?? {};
		out[k] = { ...d, ...x, label: x.label || d.label };
	}
	return out;
};

export const specStatusLabel = (styles: Record<string, ViewerStyle>, s: string | null | undefined) =>
	(s ? styles[s]?.label : null) || humanize((s ?? '').toLowerCase());

// ------------------------------------------------------------------------------------------- confidence factors
/** eidos.copilot.validation.confidence_factors; `lower`: lower is better (0 = no ambiguity / no conflict). */
export const CONFIDENCE_FACTORS: { key: string; label: string; hint: string; lower?: boolean }[] = [
	{ key: 'evidence_completeness', label: 'Evidence completeness', hint: 'Calculated value: share of the calculation inputs with usable evidence or a citation. Direct value: 1 when at least one usable source supports it.' },
	{ key: 'evidence_relevance', label: 'Evidence relevance', hint: 'Share of the retrieved evidence items the adjudicator kept as relevant (support / calculation input), rejected ones included in the total.' },
	{ key: 'evidence_agreement', label: 'Evidence agreement', hint: '1 when at least one usable source and no conflict; 0 when the sources conflict.' },
	{ key: 'source_quality', label: 'Source quality', hint: 'Strength of the sources in the confidence formula (strongest source, or the weakest calculation input).' },
	{ key: 'retrieval_coverage', label: 'Retrieval coverage', hint: 'Share of the planned (non-optional) queries that found at least one kept evidence item.' },
	{ key: 'calculation_validation', label: 'Calculation check', hint: 'Arithmetic re-check passed (1) or failed / hard calculation error (0).' },
	{ key: 'unit_validation', label: 'Unit check', hint: 'Unit check passed (1), failed (0), or assumed because the source states no unit (partial).' },
	{ key: 'ambiguity', label: 'Ambiguity', hint: 'Share of applicable checks whose result is unknown; raised when the value is inferred (vision), doubted or computed without a document stating it. Lower is better.', lower: true },
	{ key: 'conflict_severity', label: 'Conflict severity', hint: '0 without conflict; the relative spread of the conflicting values; 1 when they are not comparable. Lower is better.', lower: true }
];

export const factorLabel = (k: string) => CONFIDENCE_FACTORS.find((f) => f.key === k)?.label ?? humanize(k);

/** Bar colour of a factor value (0..1), "goodness" taking lower-is-better factors into account. */
export const factorTone = (v: number, lower = false) => {
	const g = lower ? 1 - v : v;
	return g >= 0.8 ? 'bg-emerald-500' : g >= 0.5 ? 'bg-amber-500' : 'bg-red-500';
};

// ------------------------------------------------------------------------------------------- sufficiency
export const SUFFICIENCY: Record<string, { label: string; cls: string; hint: string }> = {
	sufficient: { label: 'Sufficient', cls: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300', hint: 'The cited evidence states the value.' },
	missing: { label: 'Evidence missing', cls: 'bg-amber-500/15 text-amber-800 dark:text-amber-200', hint: 'Parts of the answer are not stated by the evidence: follow-up queries were asked when the budget allowed.' },
	conflicting: { label: 'Conflicting', cls: 'bg-red-500/15 text-red-700 dark:text-red-300', hint: 'The sources disagree; kept for resolution, no silent pick.' },
	out_of_scope: { label: 'Out of scope', cls: 'bg-base-200 text-base-700 dark:bg-base-750 dark:text-base-200', hint: 'The values found describe something else.' }
};
export const sufficiencyMeta = (d: string | null | undefined) =>
	SUFFICIENCY[d ?? ''] ?? { label: humanize(d), cls: 'bg-base-100 text-base-700 dark:bg-base-800 dark:text-base-200', hint: '' };

export const INTENT_LABEL: Record<string, string> = {
	identification: 'Identification',
	attributes: 'Attributes',
	scope: 'Scope',
	quantity: 'Quantity',
	validation: 'Validation',
	follow_up: 'Follow-up'
};

// ------------------------------------------------------------------------------------------- applicability
export type ActionMeta = { label: string; code: string; cls: string; dot: string; hint: string; work: boolean };
export const ACTION_META: Record<string, ActionMeta> = {
	extract: {
		label: 'Extract',
		code: 'E',
		cls: 'bg-sky-500/20 text-sky-800 ring-sky-500/50 dark:text-sky-200',
		dot: 'bg-sky-500',
		hint: 'Run work: read the value from the evidence documents',
		work: true
	},
	calculate: {
		label: 'Calculate',
		code: 'C',
		cls: 'bg-violet-500/20 text-violet-800 ring-violet-500/50 dark:text-violet-200',
		dot: 'bg-violet-500',
		hint: 'Run work: compute the quantity from dimensions found in the evidence',
		work: true
	},
	validate_existing: {
		label: 'Validate existing',
		code: 'V',
		cls: 'bg-teal-500/20 text-teal-800 ring-teal-500/50 dark:text-teal-200',
		dot: 'bg-teal-500',
		hint: 'Run work: check the value already in the cell against the evidence',
		work: true
	},
	keep: {
		label: 'Keep',
		code: 'K',
		cls: 'bg-base-200 text-base-700 ring-base-400/50 dark:bg-base-750 dark:text-base-200',
		dot: 'bg-base-500',
		hint: 'Not run: keep the existing value / formula (or a derived column)',
		work: false
	},
	not_applicable: {
		label: 'Not applicable',
		code: '–',
		cls: 'bg-transparent text-base-400 ring-base-300 dark:ring-base-700',
		dot: 'bg-base-300 dark:bg-base-600',
		hint: 'Not run: the item cannot exist here or the row is out of scope',
		work: false
	},
	review: {
		label: 'Review',
		code: '?',
		cls: 'bg-amber-500/25 text-amber-900 ring-amber-500/60 dark:text-amber-100',
		dot: 'bg-amber-500',
		hint: 'Not run until an engineer decides',
		work: false
	},
	none: {
		label: 'No decision',
		code: '·',
		cls: 'bg-transparent text-base-400 ring-base-200 dark:ring-base-750',
		dot: 'bg-base-200 dark:bg-base-700',
		hint: 'The requirement predates applicability: it runs as before',
		work: true
	}
};
export const actionMeta = (a: string | null | undefined): ActionMeta =>
	ACTION_META[a ?? 'none'] ?? { ...ACTION_META.none, label: humanize(a), code: (a ?? '?').charAt(0).toUpperCase() };

export const SOURCE_LABEL: Record<string, string> = { rule: 'Rule', agent: 'Agent', engineer: 'Engineer' };
