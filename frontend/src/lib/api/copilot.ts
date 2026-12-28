// BOQ Copilot API client (docs/COPILOT_CONTRACTS.md; prefix /api/copilot). Types mirror the Pydantic contracts
// in eidos.copilot.contracts. Response envelopes are read tolerantly ({items}/{workbooks}/bare lists) because
// the backend packages (W, Q, R) are built in parallel.
import {
	EidosApiError,
	detailOf,
	getEidosApiBase,
	postMultipart,
	qs,
	request,
	resolveEidosUrl
} from './index';

const enc = encodeURIComponent;
const P = '/api/copilot';

// ------------------------------------------------------------------------------------------- contracts
export type CellRef = { sheet: string; cell: string };
export type ExistingValue = { value?: unknown; formula?: string | null; kind: 'value' | 'formula' | 'error' };

export const COLUMN_ROLES = [
	'serial',
	'description',
	'unit',
	'quantity',
	'dimension',
	'rate',
	'amount',
	'remarks',
	'attribute',
	'revision_quantity',
	'contingency',
	'total',
	'ignore'
] as const;
export type ColumnRoleName = (typeof COLUMN_ROLES)[number];

/** Attribute roles of column semantics (eidos.copilot.contracts.ColumnSemantics). */
export const ATTRIBUTE_ROLES = [
	'identity',
	'specification',
	'consistency',
	'scope',
	'context',
	'target',
	'derived'
] as const;
export type AttributeRoleName = (typeof ATTRIBUTE_ROLES)[number];

/** What a column means and what answering it needs: computed from the sheet's rows, editable at HITL #1. */
export type ColumnSemantics = {
	meaning?: string | null;
	value_type?: 'number' | 'text' | 'code' | 'size' | 'mixed' | null;
	attribute_role?: AttributeRoleName | null;
	derived_from?: string[];
	unit_source?: string | null;
	evidence_required?: boolean;
	calculation_required?: boolean | null;
	applies_to?: string | null;
	validation?: string[];
	distinct_values?: number | null;
	separates_rows?: number | null;
	source?: 'computed' | 'model' | 'engineer';
};

export type ColumnRole = {
	column: string;
	role: ColumnRoleName;
	header?: string | null;
	header_cells?: string[];
	attribute?: string | null;
	dimension_kind?: string | null;
	dimension_label?: string | null;
	target: boolean;
	reason?: string | null;
	semantics?: ColumnSemantics | null;
};

export const TABLE_TYPES = [
	'location_matrix',
	'hierarchical',
	'multi_area',
	'attribute_rich',
	'weight_breakup',
	'comparison',
	'notes',
	'ignore',
	'other'
] as const;
export type TableType = (typeof TABLE_TYPES)[number];

export type SheetSchema = {
	sheet_name: string;
	table_type: TableType;
	header_rows: number[];
	data_start_row: number;
	data_end_row?: number | null;
	repeated_header_rows?: number[];
	columns: ColumnRole[];
	hierarchy?: Record<string, unknown>;
	discipline?: string | null;
	unit_source?: string | null;
	notes?: string[];
	ambiguities?: string[];
	confidence?: number | null;
};

export type WorkbookSchemaProposal = {
	workbook_type?: string;
	discipline?: string | null;
	sheets: SheetSchema[];
	summary?: string;
	model?: string | null;
	prompt_version?: number | null;
};

export type EngineeringRequirement = {
	id: string;
	workbook_id: string;
	sheet_name: string;
	source_row: number;
	source_cells: Record<string, string>;
	discipline?: string | null;
	item_code?: string | null;
	description_raw: string;
	description_normalized?: string | null;
	unit_raw?: string | null;
	unit_normalized?: string | null;
	dimension?: { kind?: string | null; label?: string | null; column?: string | null } & Record<string, unknown>;
	parent_context?: string[];
	attributes?: Record<string, unknown>;
	remarks?: string | null;
	existing?: ExistingValue | null;
	target: { field?: string | null; cell?: string | null; writable?: boolean } & Record<string, unknown>;
	status: string;
};

export type EvidenceItem = {
	id?: string | null;
	ref_kind?: string | null;
	ref_id?: string | null;
	document_version_id?: string | null;
	doc_number?: string | null;
	revision?: string | null;
	page_id?: string | null;
	page_number?: number | null;
	region_id?: string | null;
	bbox?: Record<string, unknown> | number[] | null;
	source_type?: string | null;
	source_text?: string | null;
	graph_node_ids?: string[];
	graph_edge_ids?: string[];
	retrieval_method?: string | null;
	score?: number | null;
	role?: string;
	extracted?: Record<string, unknown>;
	/** Optional extras the API may add. */
	crop_url?: string | null;
	image_url?: string | null;
	filename?: string | null;
	title?: string | null;
};

export const ANSWER_STATUSES = [
	'pending',
	'supported',
	'calculated',
	'needs_review',
	'conflict',
	'not_found',
	'approved',
	'rejected'
] as const;
export type AnswerStatus = (typeof ANSWER_STATUSES)[number];
export type AnswerBasis = 'direct_extraction' | 'calculated' | 'aggregated' | 'not_found';

export type AnswerValue = { value?: unknown; unit?: string | null } & Record<string, unknown>;

/** One answer row. The API joins the requirement in (nested `requirement` or flattened fields). */
export type CopilotAnswer = {
	id: string;
	requirement_id: string;
	value: AnswerValue | null;
	status: AnswerStatus | string;
	basis?: AnswerBasis | string | null;
	evidence?: EvidenceItem[];
	evidence_count?: number | null;
	calculation?: {
		formula?: string | null;
		inputs?: { value?: unknown; unit?: string | null; evidence_index?: number | null; evidence_id?: string | null; label?: string | null }[];
	} & Record<string, unknown> | null;
	validation?: Record<string, unknown>;
	confidence?: number | null;
	reasoning?: string | null;
	corrected_value?: AnswerValue | null;
	/** corrected_value ?? value, as computed by the API. */
	effective_value?: AnswerValue | null;
	/** Review group the API files this answer under. */
	group?: string | null;
	review_note?: string | null;
	reviewed_by?: string | null;
	models?: Record<string, unknown>;
	created_at?: string | null;
	updated_at?: string | null;
	requirement?: EngineeringRequirement | null;
	// flattened requirement fields (when the API does not nest)
	sheet_name?: string | null;
	cell?: string | null;
	item_code?: string | null;
	description?: string | null;
	description_raw?: string | null;
	unit?: string | null;
	unit_raw?: string | null;
	unit_normalized?: string | null;
	dimension?: EngineeringRequirement['dimension'] | null;
	parent_context?: string[] | null;
	remarks?: string | null;
	target?: EngineeringRequirement['target'] | null;
	source_row?: number | null;
};

// ------------------------------------------------------------------------------------------- workbooks
export type WorkbookStatus =
	| 'uploaded'
	| 'profiled'
	| 'proposed'
	| 'approved'
	| 'normalized'
	| 'running'
	| 'answered'
	| 'reviewed'
	| 'exported'
	| 'failed';

export type WorkbookSheet = {
	name: string;
	dims?: string | null;
	max_row?: number | null;
	max_col?: number | null;
	merged?: number | null;
	formulas?: number | null;
	[k: string]: unknown;
};

export type CopilotRunState =
	| 'queued'
	| 'running'
	| 'pausing'
	| 'paused'
	| 'killing'
	| 'killed'
	| 'completed'
	| 'failed';

export type CopilotRun = {
	id: string;
	workbook_id: string;
	state: CopilotRunState;
	control_request?: 'pause' | 'kill' | null;
	phase?: string | null;
	options?: { version_ids?: string[]; sheets?: string[]; force?: boolean } & Record<string, unknown>;
	progress?: {
		total?: number | null;
		done?: number | null;
		failed?: number | null;
		by_status?: Record<string, number> | null;
		pct?: number | null;
	} | null;
	error?: string | null;
	created_at?: string | null;
	started_at?: string | null;
	finished_at?: string | null;
	heartbeat_at?: string | null;
	can?: { pause: boolean; resume: boolean; kill: boolean } | null;
	/** GET /runs/{id} may embed the latest events. */
	events?: CopilotRunEvent[] | null;
};

export type CopilotRunEvent = {
	id?: number | string;
	ts?: string | null;
	at?: string | null;
	kind?: string | null;
	event?: string | null;
	message?: string | null;
	data?: Record<string, unknown> | null;
};

export type Workbook = {
	id: string;
	filename: string;
	sha256?: string | null;
	size_bytes?: number | null;
	sheets?: WorkbookSheet[];
	status: WorkbookStatus | string;
	evidence_version_ids?: string[];
	error?: string | null;
	created_at?: string | null;
	updated_at?: string | null;
	project_id?: string | null;
	/** Optional summaries the API may add to list or detail rows. */
	discipline?: string | null;
	requirement_count?: number | null;
	answer_counts?: Record<string, number> | null;
	[k: string]: unknown;
};

/** Detail: the workbook plus whatever the API attaches (deterministic profile, proposal, counts, latest run). */
export type WorkbookDetail = Workbook & {
	profile?: Record<string, unknown> | null;
	proposal?: WorkbookSchemaProposal | null;
	approved?: WorkbookSchemaProposal | Record<string, unknown> | null;
	requirements?: { total?: number; by_sheet?: Record<string, number>; by_status?: Record<string, number> } | null;
	requirement_counts?: Record<string, number> | null;
	answers?: { total?: number; by_status?: Record<string, number> } | null;
	run?: CopilotRun | null;
	latest_run?: CopilotRun | null;
	active_run?: CopilotRun | null;
	runs?: CopilotRun[] | null;
};

export type Paged<T> = { items: T[]; total: number | null };

/** {items,total} | {requirements|answers|results: [...]} | bare list -> {items, total}. */
const paged = <T>(r: unknown, ...keys: string[]): Paged<T> => {
	if (Array.isArray(r)) return { items: r as T[], total: null };
	if (r && typeof r === 'object') {
		const o = r as Record<string, unknown>;
		for (const k of ['items', ...keys, 'results', 'rows']) {
			if (Array.isArray(o[k])) {
				const t = o.total ?? o.count;
				return { items: o[k] as T[], total: typeof t === 'number' ? t : null };
			}
		}
	}
	return { items: [], total: null };
};

export const listWorkbooks = async (): Promise<Workbook[]> =>
	paged<Workbook>(await request<unknown>(`${P}/workbooks`), 'workbooks').items;

export const getWorkbook = (id: string) => request<WorkbookDetail>(`${P}/workbooks/${enc(id)}`);

export const COPILOT_ACCEPT = ['.xlsx', '.xlsm'];

/** Multipart upload (field `files`), with progress. Resolves to the created workbooks. */
export const uploadWorkbooks = (files: File[], onProgress?: (f: number) => void) => {
	const form = new FormData();
	for (const f of files) form.append('files', f, f.name);
	const up = postMultipart<unknown>(`${P}/workbooks`, form, onProgress);
	return {
		abort: up.abort,
		promise: up.promise.then((r) => {
			if (r && typeof r === 'object' && !Array.isArray(r) && 'id' in (r as object)) return [r as Workbook];
			return paged<Workbook>(r, 'workbooks').items;
		})
	};
};

export const profileWorkbook = (id: string) =>
	request<Record<string, unknown>>(`${P}/workbooks/${enc(id)}/profile`, { method: 'POST' });

/** The proposal may come bare or wrapped ({proposal} / {body}). */
const unwrapProposal = (r: unknown): WorkbookSchemaProposal | null => {
	if (!r || typeof r !== 'object') return null;
	const o = r as Record<string, unknown>;
	if (Array.isArray(o.sheets)) return o as unknown as WorkbookSchemaProposal;
	for (const k of ['proposal', 'body', 'schema']) {
		const v = o[k] as Record<string, unknown> | undefined;
		if (v && typeof v === 'object' && Array.isArray(v.sheets)) return v as unknown as WorkbookSchemaProposal;
	}
	return null;
};

export const proposeSchema = async (id: string) =>
	unwrapProposal(await request<unknown>(`${P}/workbooks/${enc(id)}/propose`, { method: 'POST' }));

/** null when there is no proposal yet (404). */
export const getProposal = async (id: string): Promise<WorkbookSchemaProposal | null> => {
	try {
		return unwrapProposal(await request<unknown>(`${P}/workbooks/${enc(id)}/proposal`));
	} catch (e) {
		if (e instanceof EidosApiError && e.status === 404) return null;
		throw e;
	}
};

export const saveProposal = async (id: string, proposal: WorkbookSchemaProposal) =>
	unwrapProposal(
		await request<unknown>(`${P}/workbooks/${enc(id)}/proposal`, {
			method: 'PUT',
			body: JSON.stringify(proposal)
		})
	) ?? proposal;

export const approveSchema = (id: string, proposal: WorkbookSchemaProposal, note: string) =>
	request<Record<string, unknown>>(`${P}/workbooks/${enc(id)}/approve`, {
		method: 'POST',
		body: JSON.stringify({ proposal, note })
	});

/** Normalization result: the requirement list, or a summary ({count, by_sheet}). */
export type NormalizeResult = { total: number | null; by_sheet: Record<string, number> };

export const normalizeWorkbook = async (id: string): Promise<NormalizeResult> => {
	const r = await request<unknown>(`${P}/workbooks/${enc(id)}/normalize`, { method: 'POST' });
	const pg = paged<EngineeringRequirement>(r, 'requirements');
	if (pg.items.length) {
		const by_sheet: Record<string, number> = {};
		for (const q of pg.items) by_sheet[q.sheet_name] = (by_sheet[q.sheet_name] ?? 0) + 1;
		return { total: pg.items.length, by_sheet };
	}
	const o = (r ?? {}) as Record<string, unknown>;
	const by = (o.by_sheet ?? o.counts ?? {}) as Record<string, number>;
	const tot = o.total ?? o.count;
	return {
		total: typeof tot === 'number' ? tot : Object.values(by).reduce((a, b) => a + (Number(b) || 0), 0),
		by_sheet: by
	};
};

export type RequirementFilter = { sheet?: string; status?: string; offset?: number; limit?: number };
export const listRequirements = async (id: string, f: RequirementFilter = {}) =>
	paged<EngineeringRequirement>(
		await request<unknown>(`${P}/workbooks/${enc(id)}/requirements${qs(f)}`),
		'requirements'
	);

// ------------------------------------------------------------------------------------------- applicability
// eidos.copilot.applicability: rows x target columns -> what the run does with each cell. Only extract /
// calculate / validate_existing become run work; keep / not_applicable / review are skipped by the run.
export const APPLICABILITY_ACTIONS = ['extract', 'calculate', 'validate_existing', 'keep', 'not_applicable', 'review'] as const;
export type ApplicabilityAction = (typeof APPLICABILITY_ACTIONS)[number];
export const APPLICABILITY_WORK_ACTIONS: readonly string[] = ['extract', 'calculate', 'validate_existing'];
/** Rule id of the cells waiting for the agent pass (location matrices). */
export const APPLICABILITY_AMBIGUOUS_RULE = 'ambiguous_location';

export type ApplicabilityCell = {
	requirement_id: string;
	cell?: string | null;
	/** requirement status (pending / answered / not_applicable / skipped_existing ...) */
	status?: string | null;
	/** null: the requirement predates applicability (legacy flow: run as before) */
	action?: ApplicabilityAction | string | null;
	reason?: string | null;
	source?: 'rule' | 'agent' | 'engineer' | string | null;
	rule?: string | null;
	confidence?: number | null;
};
export type ApplicabilityRow = {
	row: number;
	item_code?: string | null;
	description?: string | null;
	parent_context?: string[] | null;
	unit?: string | null;
	remarks?: string | null;
	/** column letter -> cell */
	cells: Record<string, ApplicabilityCell>;
};
export type ApplicabilityColumn = { column: string; label?: string | null; kind?: string | null; header?: string | null };
export type ApplicabilityCounts = {
	/** action (or "none") -> cells */
	by_action: Record<string, number>;
	work: number;
	pending_agent: number;
	total: number;
};
export type ApplicabilitySheet = {
	sheet: string;
	columns: ApplicabilityColumn[];
	rows: ApplicabilityRow[];
	counts: ApplicabilityCounts;
};
export type ApplicabilityMatrix = { workbook_id: string; counts: ApplicabilityCounts; sheets: ApplicabilitySheet[] };

const normCounts = (v: unknown): ApplicabilityCounts => {
	const o = (v && typeof v === 'object' ? v : {}) as Record<string, unknown>;
	return {
		by_action: (o.by_action && typeof o.by_action === 'object' ? o.by_action : {}) as Record<string, number>,
		work: Number(o.work ?? 0) || 0,
		pending_agent: Number(o.pending_agent ?? 0) || 0,
		total: Number(o.total ?? 0) || 0
	};
};

/** The matrix of one sheet (counts are then that sheet's) or of the whole workbook. */
export const getApplicability = async (id: string, sheet?: string): Promise<ApplicabilityMatrix> => {
	const r = (await request<Record<string, unknown>>(`${P}/workbooks/${enc(id)}/applicability${qs({ sheet })}`)) ?? {};
	const sheets = (Array.isArray(r.sheets) ? r.sheets : []) as Record<string, unknown>[];
	return {
		workbook_id: String(r.workbook_id ?? id),
		counts: normCounts(r.counts),
		sheets: sheets.map((s) => ({
			sheet: String(s.sheet ?? ''),
			columns: (Array.isArray(s.columns) ? s.columns : []) as ApplicabilityColumn[],
			rows: ((Array.isArray(s.rows) ? s.rows : []) as ApplicabilityRow[]).map((x) => ({ ...x, cells: x.cells ?? {} })),
			counts: normCounts(s.counts)
		}))
	};
};

export type ApplicabilityRunBody = {
	/** false = re-normalise only (the deterministic rules; no model call) */
	agent?: boolean;
	sheet?: string | null;
	/** source rows (1-based sheet rows) */
	rows?: number[] | null;
	/** model calls of this pass (cache hits are free) */
	max_calls?: number | null;
	provider?: string | null;
};
export type ApplicabilityAgentSummary = {
	rows?: number;
	calls?: number;
	cache_hits?: number;
	skipped_budget?: number;
	failed?: number;
	budget?: number;
	decided?: Record<string, number>;
	disabled?: boolean;
	error?: string;
};
export type ApplicabilityRunResult = {
	requirements?: number;
	deterministic?: ApplicabilityCounts;
	agent?: ApplicabilityAgentSummary;
	counts?: ApplicabilityCounts;
};

/** Re-normalise (rules) + the agent pass. Synchronous on the server: can take minutes on wide sheets. */
export const runApplicability = (id: string, body: ApplicabilityRunBody, signal?: AbortSignal) =>
	request<ApplicabilityRunResult>(`${P}/workbooks/${enc(id)}/applicability/run`, {
		method: 'POST',
		body: JSON.stringify(body),
		signal
	});

export type ApplicabilityOverrideBody = {
	requirement_id: string;
	action: ApplicabilityAction;
	reason?: string | null;
	actor?: string;
};
/** An engineer's decision for one cell (source "engineer"; kept on re-normalisation). */
export const overrideApplicability = (id: string, body: ApplicabilityOverrideBody) =>
	request<ApplicabilityCell & { sheet?: string; previous?: string | null }>(
		`${P}/workbooks/${enc(id)}/applicability/override`,
		{ method: 'POST', body: JSON.stringify(body) }
	);

// ------------------------------------------------------------------------------------------- answer (spec) status
// eidos.copilot.status (ruleset copilot_status): the spec answer status derived from the internal status. The
// viewer cells carry {address: STATUS}, the sheet list `by_spec_status`, the diagnosis the full view.
export const ANSWER_SPEC_STATUSES = [
	'ANSWERED',
	'NEEDS_MORE_EVIDENCE',
	'CONFLICTING_EVIDENCE',
	'NEEDS_HUMAN_REVIEW',
	'NOT_APPLICABLE',
	'NOT_FOUND',
	'CALCULATION_ERROR',
	'NOT_RUN',
	'EXISTING_KEPT'
] as const;
export type AnswerSpecStatus = (typeof ANSWER_SPEC_STATUSES)[number];

/** The 9 measurable confidence factors (0..1; null = not applicable). */
export type ConfidenceFactors = Record<string, number | null>;
export type AcceptanceInfo = {
	domain?: string | null;
	min_confidence?: number | null;
	min_factors?: Record<string, number>;
	source?: string | null;
};
export type QueryTrace = {
	id: string;
	intent?: string | null;
	text?: string | null;
	retrieval?: string[] | null;
	round?: number | null;
	/** items found */
	n?: number | null;
	/** the first pages found: doc number + page (pack page when known) */
	top?: { doc?: string | null; page?: number | null; kind?: string | null }[] | null;
	key?: string | null;
	cached?: boolean | null;
	skipped?: string | null;
	error?: string | null;
	via_documents?: string[] | null;
};
export type OrchestrationTrace = {
	queries?: QueryTrace[];
	rounds?: number | null;
	evidence?: number | null;
	budget?: Record<string, number | null> | null;
};
export type SufficiencyInfo = {
	decision?: string | null;
	reason?: string | null;
	missing?: string[];
	follow_up?: { id?: string; intent?: string; text?: string; retrieval?: string[] }[];
	round?: number | null;
};

// ------------------------------------------------------------------------------------------- runs
export type StartRunBody = { version_ids?: string[]; sheets?: string[]; force?: boolean };

export const startCopilotRun = (id: string, body: StartRunBody) =>
	request<CopilotRun>(`${P}/workbooks/${enc(id)}/runs`, { method: 'POST', body: JSON.stringify(body) });
export const getCopilotRun = (runId: string) => request<CopilotRun>(`${P}/runs/${enc(runId)}`);
export const pauseCopilotRun = (runId: string) =>
	request<CopilotRun>(`${P}/runs/${enc(runId)}/pause`, { method: 'POST' });
export const resumeCopilotRun = (runId: string) =>
	request<CopilotRun>(`${P}/runs/${enc(runId)}/resume`, { method: 'POST' });
export const killCopilotRun = (runId: string) =>
	request<CopilotRun>(`${P}/runs/${enc(runId)}/kill`, { method: 'POST' });
export const listCopilotRunEvents = async (runId: string) =>
	paged<CopilotRunEvent>(await request<unknown>(`${P}/runs/${enc(runId)}/events`), 'events').items;

// ------------------------------------------------------------------------------------------- answers
export type AnswerFilter = { status?: string; sheet?: string; offset?: number; limit?: number };
export const listAnswers = async (id: string, f: AnswerFilter = {}) =>
	paged<CopilotAnswer>(await request<unknown>(`${P}/workbooks/${enc(id)}/answers${qs(f)}`), 'answers');

/**
 * Answer counts per status. Uses the totals of filtered pages when the API returns them; otherwise counts one
 * unfiltered listing client side (the list endpoint may return a bare array without a total).
 */
export const answerCounts = async (id: string, sheet?: string): Promise<Record<string, number>> => {
	const probe = await listAnswers(id, { sheet, limit: 1 });
	if (probe.total !== null) {
		const res = await Promise.all(
			ANSWER_STATUSES.map((st) => listAnswers(id, { status: st, sheet, limit: 1 }).then((r) => [st, r.total ?? 0] as const))
		);
		return Object.fromEntries(res);
	}
	const all = await listAnswers(id, { sheet, limit: 20000 });
	const out: Record<string, number> = Object.fromEntries(ANSWER_STATUSES.map((st) => [st, 0]));
	for (const a of all.items) out[a.status] = (out[a.status] ?? 0) + 1;
	return out;
};

/** Answer + evidence (+ requirement). Accepts {answer, evidence, requirement} or a flat answer. */
export const getAnswer = async (answerId: string): Promise<CopilotAnswer> => {
	const r = await request<Record<string, unknown>>(`${P}/answers/${enc(answerId)}`);
	const a = ((r?.answer as object) ?? r) as CopilotAnswer;
	return {
		...a,
		evidence: (r?.evidence as EvidenceItem[]) ?? a.evidence ?? [],
		requirement: (r?.requirement as EngineeringRequirement) ?? a.requirement ?? null
	};
};

export const approveAnswer = (answerId: string) =>
	request<CopilotAnswer>(`${P}/answers/${enc(answerId)}/approve`, { method: 'POST' });
export const correctAnswer = (answerId: string, body: { value: unknown; unit: string | null; note: string }) =>
	request<CopilotAnswer>(`${P}/answers/${enc(answerId)}/correct`, {
		method: 'POST',
		body: JSON.stringify(body)
	});
export const rejectAnswer = (answerId: string, note: string) =>
	request<CopilotAnswer>(`${P}/answers/${enc(answerId)}/reject`, {
		method: 'POST',
		body: JSON.stringify({ note })
	});
export const approveAnswersBulk = (id: string, status: string) =>
	request<{ approved?: number; count?: number } | null>(`${P}/workbooks/${enc(id)}/answers/approve-bulk`, {
		method: 'POST',
		body: JSON.stringify({ status })
	});

// ------------------------------------------------------------------------------------------- export
const filenameFrom = (cd: string | null, fallback: string) => {
	if (!cd) return fallback;
	const star = /filename\*=(?:UTF-8'')?([^;]+)/i.exec(cd);
	if (star) {
		try {
			return decodeURIComponent(star[1].trim().replace(/^"|"$/g, ''));
		} catch {
			/* fall through */
		}
	}
	const m = /filename="?([^";]+)"?/i.exec(cd);
	return m ? m[1] : fallback;
};

const saveBlob = (blob: Blob, name: string, openInTab = false) => {
	const url = URL.createObjectURL(blob);
	if (openInTab) {
		window.open(url, '_blank', 'noopener');
	} else {
		const a = document.createElement('a');
		a.href = url;
		a.download = name;
		document.body.appendChild(a);
		a.click();
		a.remove();
	}
	setTimeout(() => URL.revokeObjectURL(url), 60_000);
};

/**
 * Fetch a file and hand it to the browser. A JSON reply with a url/download_url is followed instead;
 * HTML is opened in a new tab. Returns the saved file name.
 */
const download = async (
	path: string,
	init: RequestInit,
	fallbackName: string,
	onHeaders?: (h: Headers) => void
): Promise<string> => {
	const base = getEidosApiBase();
	let res: Response;
	try {
		res = await fetch(`${base}${path}`, {
			...init,
			headers: init.body ? { 'Content-Type': 'application/json' } : undefined
		});
	} catch {
		throw new EidosApiError(0, `Cannot reach the Eidos API at ${base}`);
	}
	const ct = res.headers.get('content-type') ?? '';
	if (!res.ok) {
		let msg = `${res.status} ${res.statusText}`;
		try {
			msg = detailOf(await res.json(), msg);
		} catch {
			/* not JSON */
		}
		throw new EidosApiError(res.status, msg);
	}
	onHeaders?.(res.headers);
	if (ct.includes('application/json')) {
		const j = (await res.json()) as Record<string, unknown>;
		const u = resolveEidosUrl((j.download_url ?? j.url ?? j.href) as string | undefined);
		if (u) {
			window.open(u, '_blank', 'noopener');
			return String(j.filename ?? fallbackName);
		}
		saveBlob(new Blob([JSON.stringify(j, null, 2)], { type: 'application/json' }), `${fallbackName}.json`);
		return `${fallbackName}.json`;
	}
	const name = filenameFrom(res.headers.get('content-disposition'), fallbackName);
	saveBlob(await res.blob(), name, ct.includes('text/html'));
	return name;
};

/** Export options. specCheck: add the "Spec check" sheet (null/undefined = server default: when a check exists). */
export type ExportOptions = { specCheck?: boolean | null };
/** What the server reported about the export (response headers). */
export type ExportInfo = { name: string; specCheckSheet: string | null };

export const exportWorkbook = async (
	id: string,
	approvedOnly: boolean,
	fallbackName: string,
	opts: ExportOptions = {}
): Promise<ExportInfo> => {
	let spec: string | null = null;
	const name = await download(
		`${P}/workbooks/${enc(id)}/export${qs({ spec_check: opts.specCheck ?? undefined })}`,
		{ method: 'POST', body: JSON.stringify({ approved_only: approvedOnly }) },
		fallbackName,
		(h) => (spec = h.get('X-Copilot-Spec-Check'))
	);
	return { name, specCheckSheet: spec || null };
};

export const downloadEvidenceReport = (id: string, fallbackName: string) =>
	download(`${P}/workbooks/${enc(id)}/report`, { method: 'GET' }, fallbackName);

// ------------------------------------------------------------------------------------------- spec check
// A workbook (e.g. a piping MTO) checked row by row against a specification table of the evidence pack. The
// agent proposes the mapping, the engineer approves it (HITL), then the check is deterministic. Labels and colours
// of the row statuses come from `display` (ruleset copilot_spec_check); nothing here encodes them.

export const SPEC_STATUSES = ['ok', 'mismatch', 'not_in_spec', 'not_checkable'] as const;
export type SpecStatus = (typeof SPEC_STATUSES)[number];

export type SpecMappingSpec = {
	signature?: number | null;
	document?: string | null;
	item_field?: string | null;
	low_field?: string | null;
	high_field?: string | null;
	schedule_field?: string | null;
	material_field?: string | null;
	description_field?: string | null;
	standard_field?: string | null;
	code_field?: string | null;
	class_pattern?: string | null;
	pipe_items?: string[];
	headers?: string[];
};

export type SpecMapping = {
	spec: SpecMappingSpec;
	/** Workbook attribute names used for each check. */
	attributes: {
		class?: string | null;
		size?: string | null;
		material?: string | null;
		rating_schedule?: string | null;
		end_face?: string | null;
		standard?: string | null;
	};
	/** Workbook item -> spec item types. */
	item_map: Record<string, string[]>;
	item_reasons: Record<string, string>;
	/** Items whose "size" is not the spec size (e.g. bolt diameter): no size-range check. */
	no_size_check: string[];
	notes: string[];
};

export type SpecWorkbookItems = Record<string, { rows: number; classes: string[] }>;

export type SpecMappingState = {
	status: 'proposed' | 'approved' | string;
	profile_id: string;
	version: number;
	mapping: SpecMapping | null;
	errors: string[];
	model?: string | null;
	repaired?: boolean | null;
	version_ids: string[];
	workbook_items: SpecWorkbookItems;
};

export type SpecDisplay = { label?: string | null; color?: string | null; fill?: string | null };

export type SpecSummary = {
	rows: number;
	status: Record<string, number>;
	mismatch_checks: Record<string, number>;
	spec_rows: number;
	spec_classes: string[];
	checked_at?: string | null;
	ruleset_version?: string | number | null;
	[k: string]: unknown;
};

export type SpecCheckState = {
	mapping: SpecMappingState | null;
	approved: boolean;
	result: { summary: SpecSummary; profile_id: string; version_ids: string[] } | null;
	display: Record<string, SpecDisplay>;
};

export type SpecCheckItem = { check: string; workbook: unknown; spec: unknown; ok: boolean };

export type SpecFinding = {
	sheet: string;
	row: number;
	item: string | null;
	class: string | null;
	size: unknown;
	status: SpecStatus | string;
	checks: SpecCheckItem[];
	spec: {
		page: number | null;
		table_row_id?: string | null;
		class?: string | null;
		row: Record<string, unknown>;
		page_id?: string | null;
		document_version_id?: string | null;
	} | null;
	alternatives: number;
	notes: string[];
	reason?: string | null;
	finding: string;
};

/** One row marker of the workbook viewer (GET …/cells -> spec_rows). */
export type SpecRowOverlay = {
	row: number;
	status: SpecStatus | string;
	label: string;
	color: string | null;
	finding: string;
	checks_passed: string[];
	spec_page: number | null;
	/** evidence version of the spec page (null on results stored before 2026-12-04) */
	spec_version_id: string | null;
	notes: string[];
};

export type SpecProposal = {
	mapping: SpecMapping | null;
	errors: string[];
	repaired?: boolean | null;
	model?: string | null;
	version_ids: string[];
	workbook_items: SpecWorkbookItems;
};

const normSpecMapping = (v: unknown): SpecMapping | null => {
	if (!v || typeof v !== 'object') return null;
	const o = asObj(v);
	return {
		...(o as unknown as SpecMapping),
		spec: asObj(o.spec) as SpecMappingSpec,
		attributes: asObj(o.attributes) as SpecMapping['attributes'],
		item_map: Object.fromEntries(Object.entries(asObj(o.item_map)).map(([k, x]) => [k, asArr<string>(x).map(String)])),
		item_reasons: asObj(o.item_reasons) as Record<string, string>,
		no_size_check: asArr<string>(o.no_size_check).map(String),
		notes: asArr<string>(o.notes).map(String)
	};
};

const specPath = (id: string) => `${P}/workbooks/${enc(id)}/spec-check`;

export const getSpecCheck = async (id: string): Promise<SpecCheckState> => {
	const o = asObj(await request<unknown>(specPath(id)));
	const m = o.mapping ? asObj(o.mapping) : null;
	const res = o.result ? asObj(o.result) : null;
	return {
		mapping: m
			? {
					...(m as unknown as SpecMappingState),
					mapping: normSpecMapping(m.mapping),
					errors: asArr<string>(m.errors).map(String),
					version_ids: asArr<string>(m.version_ids).map(String),
					workbook_items: asObj(m.workbook_items) as SpecWorkbookItems
				}
			: null,
		approved: o.approved === true,
		result: res
			? {
					summary: {
						...(asObj(res.summary) as unknown as SpecSummary),
						status: asObj(asObj(res.summary).status) as Record<string, number>,
						mismatch_checks: asObj(asObj(res.summary).mismatch_checks) as Record<string, number>,
						spec_classes: asArr<string>(asObj(res.summary).spec_classes).map(String)
					},
					profile_id: String(res.profile_id ?? ''),
					version_ids: asArr<string>(res.version_ids).map(String)
				}
			: null,
		display: asObj(o.display) as Record<string, SpecDisplay>
	};
};

export const listSpecFindings = async (id: string, f: { sheet?: string; status?: string } = {}): Promise<SpecFinding[]> =>
	asArr<SpecFinding>(await request<unknown>(`${specPath(id)}/findings${qs(f)}`)).map((x) => ({
		...x,
		checks: asArr(x.checks),
		notes: asArr<string>(x.notes).map(String),
		finding: String(x.finding ?? '')
	}));

/** The agent proposes the mapping (one model call, about a minute). 409 (detail) e.g. when no spec table is found. */
export const proposeSpecMapping = async (
	id: string,
	body: { version_ids?: string[]; reasoning_provider?: string } = {}
): Promise<SpecProposal> => {
	const o = asObj(await request<unknown>(`${specPath(id)}/propose`, { method: 'POST', body: JSON.stringify(body) }));
	return {
		mapping: normSpecMapping(o.mapping),
		errors: asArr<string>(o.errors).map(String),
		repaired: (o.repaired as boolean | null | undefined) ?? null,
		model: (o.model as string | null | undefined) ?? null,
		version_ids: asArr<string>(o.version_ids).map(String),
		workbook_items: asObj(o.workbook_items) as SpecWorkbookItems
	};
};

/** HITL: the engineer approves the reviewed proposal (`profile_id`: 409 when a newer proposal exists) or the given,
 * edited mapping. */
export const approveSpecMapping = (id: string, body: { mapping?: SpecMapping; note?: string; profile_id?: string } = {}) =>
	request<{ profile_id: string }>(`${specPath(id)}/approve`, { method: 'POST', body: JSON.stringify(body) });

/** Deterministic check of every row (seconds). 409 when the mapping is not approved. */
export const runSpecCheck = async (id: string): Promise<SpecSummary> => {
	const o = asObj(await request<unknown>(`${specPath(id)}/run`, { method: 'POST' }));
	return {
		...(o as unknown as SpecSummary),
		status: asObj(o.status) as Record<string, number>,
		mismatch_checks: asObj(o.mismatch_checks) as Record<string, number>,
		spec_classes: asArr<string>(o.spec_classes).map(String)
	};
};

// ------------------------------------------------------------------------------------------- helpers
/** 404 / 405 / 501 from a copilot endpoint: the backend part is not wired yet. */
export const copilotUnavailable = (e: unknown) =>
	e instanceof EidosApiError && [404, 405, 501].includes(e.status);

export const copilotHref = (id?: string, tab?: string) =>
	id ? `/copilot/${enc(id)}${tab ? qs({ tab }) : ''}` : '/copilot';

// ------------------------------------------------------------------------------------------- workbook viewer
// docs/COPILOT_VIEWER_CONTRACTS.md: the viewer config (ruleset `copilot_viewer`), the sheet grid windows with the
// Copilot overlay, the per-cell diagnosis, review decisions and the reviewed-state export. Every colour and label
// the viewer draws comes from ViewerConfig; nothing here encodes a status colour.

export type ViewerStyle = { label?: string | null; bg?: string | null; fg?: string | null; border?: string | null } & Record<
	string,
	unknown
>;
export type ViewerFillMethod = { label?: string | null; description?: string | null; marker?: string | null } & Record<
	string,
	unknown
>;

export type ViewerConfig = {
	/** group -> statuses (e.g. needs_review: [needs_review, conflict]). Read tolerantly (map or list). */
	status_groups: Record<string, string[]>;
	status_styles: Record<string, ViewerStyle>;
	fill_methods: Record<string, ViewerFillMethod>;
	review_decisions: Record<string, string[]>;
	dependent_style: ViewerStyle | null;
	traceability_default: boolean;
	page_size: number;
	[k: string]: unknown;
};

export type ViewerSheet = {
	name: string;
	index: number;
	max_row: number;
	max_col: number;
	hidden: boolean;
	filled_cells: number;
	needs_review: number;
	by_status: Record<string, number>;
	/** Copilot cells per spec answer status (ANSWERED, NOT_FOUND ...). */
	by_spec_status: Record<string, number>;
};

export type CellBorder = string | { style?: string | null; color?: string | null; width?: number | null } | null;
export type CellStyle = {
	b?: boolean;
	i?: boolean;
	u?: boolean | string;
	fg?: string | null;
	bg?: string | null;
	ha?: string | null;
	va?: string | null;
	wrap?: boolean;
	indent?: number | null;
	bd?: { t?: CellBorder; r?: CellBorder; b?: CellBorder; l?: CellBorder } | null;
};
export type ViewerCell = {
	r: number;
	c: number;
	a: string;
	t?: string | null;
	v?: unknown;
	f?: string | null;
	k?: 's' | 'n' | 'b' | 'e' | 'f' | string;
	st?: CellStyle | null;
};
export type ViewerOverlay = {
	a: string;
	status: string;
	fill_method?: string | null;
	value?: { value?: unknown; unit?: string | null } | null;
	original_ai_value?: unknown;
	edited?: boolean;
	needs_recheck?: boolean;
	provenance_id?: string | null;
	version?: number | null;
};
export type ViewerMerge = { ref: string; r0: number; c0: number; r1: number; c1: number };
export type CellWindow = {
	sheet: string;
	max_row: number;
	max_col: number;
	freeze?: string | null;
	columns: { col: number; letter?: string; width_px?: number | null; hidden?: boolean }[];
	rows: { row: number; height_px?: number | null; hidden?: boolean }[];
	merges: ViewerMerge[];
	cells: ViewerCell[];
	overlay: ViewerOverlay[];
	/** Formula cells without Copilot provenance whose precedents were edited (e.g. a SUM total) */
	recheck?: string[];
	/** Spec check markers of the rows in the window (only when a check exists). */
	spec_rows?: SpecRowOverlay[];
	/** Spec answer status of each overlaid cell: {address: STATUS}. */
	spec_status?: Record<string, string>;
	/** The window the server actually returned (it clamps large requests). */
	window?: { r0: number; r1: number; c0: number; c1: number; truncated?: boolean } | null;
};

export type DiagEvidence = {
	evidence_id?: string | null;
	role?: string | null;
	document?: { filename?: string | null; title?: string | null; doc_number?: string | null; version_id?: string | null } | null;
	revision?: string | null;
	page_number?: number | null;
	printed_label?: string | null;
	region_id?: string | null;
	bbox?: Record<string, unknown> | number[] | null;
	source_type?: string | null;
	excerpt?: string | null;
	retrieval_method?: string | null;
	score?: number | null;
	page_url?: string | null;
	crop_url?: string | null;
	extracted?: Record<string, unknown> | null;
	rejection_reasons?: string[] | string | null;
	/** Spreadsheet sources: the locator may carry sheet/row (flattened or nested). */
	locator?: { sheet?: string | null; row?: number | null; page_number?: number | null; printed_label?: string | null } & Record<string, unknown>;
	sheet?: string | null;
	row?: number | null;
};

export type DiagCalcInput = {
	name?: string | null;
	value?: unknown;
	unit?: string | null;
	converted_value?: unknown;
	evidence_id?: string | null;
};

export type DiagHistory = {
	version?: number | null;
	at?: string | null;
	actor?: string | null;
	action?: string | null;
	value?: unknown;
	status?: string | null;
	comment?: string | null;
};

export type DiagDependent = { sheet: string; cell: string; formula?: string | null; needs_recheck?: boolean };

export type DiagCellInfo = {
	sheet?: string;
	address?: string;
	field_name?: string | null;
	header?: string | null;
	row_label?: string | null;
	description?: string | null;
	item_code?: string | null;
	parent_context?: string[] | string | null;
	dimension?: unknown;
	unit_expected?: string | null;
	original_cell_value?: unknown;
	original_formula?: string | null;
};

export type CellDiagnosis = {
	cell: DiagCellInfo;
	value: { value?: unknown; unit?: string | null } | null;
	original_ai_value?: unknown;
	fill_method?: string | null;
	fill_method_label?: string | null;
	status: string;
	status_label?: string | null;
	edited?: boolean;
	confidence?: number | null;
	reasoning?: string | null;
	evidence: DiagEvidence[];
	rejected_evidence: DiagEvidence[];
	no_usable_evidence?: boolean;
	calculation?: {
		expression?: string | null;
		operation?: string | null;
		inputs?: DiagCalcInput[];
		result?: unknown;
	} | null;
	validation?: { checks?: Record<string, string | null>; issues?: unknown[] } | null;
	model?: { provider?: string | null; model_name?: string | null; run_id?: string | null } | null;
	review?: { decision?: string | null; reviewer?: string | null; comment?: string | null; at?: string | null } | null;
	allowed_decisions: string[];
	history: DiagHistory[];
	dependents: DiagDependent[];
	precedents_changed?: boolean;
	provenance_id?: string | null;
	version?: number | null;
	answer_id?: string | null;
	requirement_id?: string | null;
	// spec answer status view (eidos.copilot.status.describe; additive keys)
	spec_status?: AnswerSpecStatus | string | null;
	spec_status_label?: string | null;
	confidence_factors?: ConfidenceFactors | null;
	acceptance?: AcceptanceInfo | null;
	calculation_errors?: string[] | null;
	sufficiency?: SufficiencyInfo | null;
	applicability?: { action?: string | null; reason?: string | null; source?: string | null; rule?: string | null } | null;
};

/** A diagnosis, or the 404 shape: the cell is not filled by Copilot (with its original value when known). */
export type DiagnosisResult =
	| { kind: 'filled'; diagnosis: CellDiagnosis }
	| { kind: 'not_filled'; cell: DiagCellInfo | null; original_cell_value: unknown };

export type ReviewDecision = 'approve' | 'edit' | 'flag' | 'reject';
export type ReviewBody = { decision: ReviewDecision | string; value?: unknown; unit?: string | null; comment?: string | null };

const asArr = <T>(v: unknown): T[] => (Array.isArray(v) ? (v as T[]) : []);
const asObj = (v: unknown): Record<string, unknown> =>
	v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};

/** status_groups as {group: [statuses]} or [{name|key|id, statuses}] -> map. */
const normGroups = (v: unknown): Record<string, string[]> => {
	if (Array.isArray(v)) {
		const out: Record<string, string[]> = {};
		for (const g of v) {
			const o = asObj(g);
			const k = String(o.name ?? o.key ?? o.id ?? '');
			if (k) out[k] = asArr<string>(o.statuses ?? o.members ?? o.values).map(String);
		}
		return out;
	}
	const out: Record<string, string[]> = {};
	for (const [k, x] of Object.entries(asObj(v))) {
		out[k] = Array.isArray(x) ? x.map(String) : asArr<string>(asObj(x).statuses).map(String);
	}
	return out;
};

export const getViewerConfig = async (): Promise<ViewerConfig> => {
	const r = await request<unknown>(`${P}/viewer/config`);
	const o = asObj(asObj(r).config ?? asObj(r).body ?? r);
	const ps = Number(o.page_size);
	return {
		...o,
		status_groups: normGroups(o.status_groups),
		status_styles: asObj(o.status_styles) as Record<string, ViewerStyle>,
		fill_methods: asObj(o.fill_methods) as Record<string, ViewerFillMethod>,
		review_decisions: Object.fromEntries(
			Object.entries(asObj(o.review_decisions)).map(([k, x]) => [k, asArr<string>(x).map(String)])
		),
		dependent_style: o.dependent_style ? (asObj(o.dependent_style) as ViewerStyle) : null,
		traceability_default: o.traceability_default === true,
		page_size: Number.isFinite(ps) && ps > 0 ? Math.floor(ps) : 200
	};
};

export const listViewerSheets = async (id: string): Promise<ViewerSheet[]> => {
	const r = await request<unknown>(`${P}/workbooks/${enc(id)}/sheets`);
	return paged<Record<string, unknown>>(r, 'sheets').items.map((s, i) => ({
		name: String(s.name ?? ''),
		index: Number(s.index ?? i),
		max_row: Math.max(1, Number(s.max_row ?? 1) || 1),
		max_col: Math.max(1, Number(s.max_col ?? 1) || 1),
		hidden: !!s.hidden && s.hidden !== 'visible',
		filled_cells: Number(s.filled_cells ?? 0) || 0,
		needs_review: Number(s.needs_review ?? 0) || 0,
		by_status: asObj(s.by_status) as Record<string, number>,
		by_spec_status: asObj(s.by_spec_status) as Record<string, number>
	}));
};

/** One rows x columns window (1-based, inclusive). The server clamps it to the sheet. */
export const getCellWindow = async (
	id: string,
	sheet: string,
	w: { r0: number; r1: number; c0: number; c1: number },
	signal?: AbortSignal
): Promise<CellWindow> => {
	const r = asObj(
		await request<unknown>(`${P}/workbooks/${enc(id)}/sheets/${enc(sheet)}/cells${qs(w)}`, { signal })
	);
	return {
		sheet: String(r.sheet ?? sheet),
		max_row: Number(r.max_row ?? 0) || 0,
		max_col: Number(r.max_col ?? 0) || 0,
		freeze: (r.freeze as string | null | undefined) ?? null,
		columns: asArr(r.columns),
		rows: asArr(r.rows),
		merges: asArr(r.merges),
		cells: asArr(r.cells),
		overlay: asArr(r.overlay),
		recheck: asArr(r.recheck).map(String),
		spec_rows: asArr<Record<string, unknown>>(r.spec_rows)
			.map((x) => ({
				row: Number(x.row),
				status: String(x.status ?? ''),
				label: String(x.label ?? x.status ?? ''),
				color: (x.color as string | null | undefined) ?? null,
				finding: String(x.finding ?? ''),
				checks_passed: asArr<string>(x.checks_passed).map(String),
				spec_page: typeof x.spec_page === 'number' ? x.spec_page : null,
				spec_version_id: typeof x.spec_version_id === 'string' ? x.spec_version_id : null,
				notes: asArr<string>(x.notes).map(String)
			}))
			.filter((x) => x.row > 0),
		spec_status: asObj(r.spec_status) as Record<string, string>,
		window: r.window ? (asObj(r.window) as unknown as CellWindow['window']) : null
	};
};

const normDiagnosis = (r: unknown): CellDiagnosis => {
	const o = asObj(asObj(r).diagnosis ?? r);
	return {
		...(o as unknown as CellDiagnosis),
		cell: asObj(o.cell) as DiagCellInfo,
		value: (o.value as CellDiagnosis['value']) ?? null,
		status: String(o.status ?? ''),
		evidence: asArr(o.evidence),
		rejected_evidence: asArr(o.rejected_evidence),
		allowed_decisions: asArr<string>(o.allowed_decisions).map(String),
		history: asArr(o.history),
		dependents: asArr(o.dependents)
	};
};

const cellPath = (id: string, sheet: string, address: string) =>
	`${P}/workbooks/${enc(id)}/cells/${enc(sheet)}/${enc(address)}`;

/**
 * The diagnosis of one cell. A 404 means the cell has no provenance ("not filled by Copilot"); its body carries
 * {cell, original_cell_value} (bare or under FastAPI's `detail`). Other errors throw EidosApiError.
 */
export const getCellDiagnosis = async (
	id: string,
	sheet: string,
	address: string,
	signal?: AbortSignal
): Promise<DiagnosisResult> => {
	const base = getEidosApiBase();
	let res: Response;
	try {
		res = await fetch(`${base}${cellPath(id, sheet, address)}/diagnosis`, { headers: { Accept: 'application/json' }, signal });
	} catch (e) {
		if (signal?.aborted) throw e;
		throw new EidosApiError(0, `Cannot reach the Eidos API at ${base}`);
	}
	let body: unknown = null;
	try {
		const text = await res.text();
		body = text ? JSON.parse(text) : null;
	} catch {
		body = null;
	}
	if (res.status === 404) {
		const o = asObj(body);
		const d = asObj(o.detail);
		const src = 'cell' in d || 'original_cell_value' in d ? d : o;
		const cell = src.cell ? (asObj(src.cell) as DiagCellInfo) : null;
		return {
			kind: 'not_filled',
			cell,
			original_cell_value: src.original_cell_value ?? cell?.original_cell_value ?? null
		};
	}
	if (!res.ok) throw new EidosApiError(res.status, detailOf(body, `${res.status} ${res.statusText}`));
	return { kind: 'filled', diagnosis: normDiagnosis(body) };
};

/** Record a review decision; returns the new diagnosis. 409 = the decision is not allowed for the status. */
export const reviewCell = async (id: string, sheet: string, address: string, body: ReviewBody) =>
	normDiagnosis(
		await request<unknown>(`${cellPath(id, sheet, address)}/review`, { method: 'POST', body: JSON.stringify(body) })
	);

/** GET export of the reviewed state (edits win), optionally with the Traceability sheet. */
export const downloadReviewedWorkbook = (
	id: string,
	opts: { approvedOnly: boolean; traceability: boolean; specCheck?: boolean | null },
	fallbackName: string
) =>
	download(
		`${P}/workbooks/${enc(id)}/export${qs({ approved_only: opts.approvedOnly, traceability: opts.traceability, spec_check: opts.specCheck ?? undefined })}`,
		{ method: 'GET' },
		fallbackName
	);


// ---------------------------------------------------------------------------------------- census definition lock
/** A row's census (tag count) definition: which instrument classes / letters / codes / printed words it counts. */
export type CensusDefinition = {
	countable?: boolean;
	devices?: string[];
	variables?: string[];
	codes?: string[];
	differential?: boolean | null;
	context_all?: string[];
	context_any?: string[];
	context_none?: string[];
	reason?: string;
	locked?: boolean;
	grounding?: string[];
};
export type CensusLock = { spec: CensusDefinition; at?: string | null; by?: string | null; note?: string | null };
export type CensusSpecState = { requirement_id: string; lock: CensusLock | null; current: CensusDefinition | null };

/** GET the engineer's lock (if any) and the definition the census uses now. */
export const getCensusSpec = (requirementId: string) =>
	request<CensusSpecState>(`${P}/requirements/${enc(requirementId)}/census-spec`);

/** PUT a locked definition (spec) or remove the lock (spec null); used from the row's next answer on. */
export const putCensusSpec = (requirementId: string, spec: CensusDefinition | null, note?: string) =>
	request<{ requirement_id: string; lock: CensusLock | null }>(`${P}/requirements/${enc(requirementId)}/census-spec`, {
		method: 'PUT',
		body: JSON.stringify({ spec, note: note || null })
	});
