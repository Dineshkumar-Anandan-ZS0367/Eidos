// Client for the classified graph API (Agent G, docs/WORKSPACE_CONTRACTS.md "Agent G: classified graph API").
// Owned by the graph screen (F2). The raw responses are normalised here, tolerantly, so the components only see
// one shape even when an optional field is missing or named slightly differently.
import {
	EidosApiError,
	detailOf,
	getEidosApiBase,
	pageCropUrl,
	qs,
	request,
	resolveEidosUrl,
	type BBox
} from './index';

export {
	graphStart,
	graphSearch,
	graphExpand,
	graphNode,
	graphEdge,
	graphFamilies,
	pageViewerHref,
	type KgNode,
	type KgEdge,
	type KgSearchHit,
	type KgEdgeDetail
} from './index';

const enc = encodeURIComponent;

// ------------------------------------------------------------------------------------------- shared shapes
export type ProvenanceMethod = 'docling' | 'rules' | 'vlm' | 'verified' | 'human' | 'derived';

export type Provenance = {
	method: ProvenanceMethod | string | null;
	model?: string | null;
	stage?: string | null;
	run_id?: string | null;
	confidence?: number | null;
	prompt_version?: string | null;
	[k: string]: unknown;
};

export type NodeRef = { kind: string; id: string };

/** A {kind, id, label} item anywhere in the info payload (ancestor, child, relationship target, entity…). */
export type InfoItem = {
	kind: string;
	id: string;
	label: string;
	type?: string | null;
	subtype?: string | null;
	page_id?: string | null;
	page_number?: number | null;
	bbox?: BBox | null;
	count?: number | null;
	[k: string]: unknown;
};

// ------------------------------------------------------------------------------------------- outline
export type OutlineCoverage = {
	complete?: number;
	partial?: number;
	failed?: number;
	missing?: number;
	pct?: number | null;
	state?: string | null;
	[k: string]: unknown;
};

export type TocChild = {
	id: string;
	kind: string; // toc_node (pack/section/document/subsection: see `level`)
	label: string;
	level: string | null;
	doc_number: string | null;
	span: string | null; // printable, e.g. "p. 12–40"
	pages_count: number;
	objects_count: number;
	coverage: OutlineCoverage | null;
	has_children: boolean;
	review_open: number;
};

export type OutlineMeta = {
	pages: number | null;
	documents: number | null;
	coverage: OutlineCoverage | null;
	objects_by_category: Record<string, number>;
	entities: number | null;
	open_reviews: number | null;
	latest_run: { id?: string; state?: string; pct?: number; [k: string]: unknown } | null;
	[k: string]: unknown;
};

export type Outline = {
	id: string;
	kind: string;
	label: string;
	meta: OutlineMeta;
	children: TocChild[];
};

const num = (v: unknown, d = 0): number => {
	const n = typeof v === 'number' ? v : Number(v);
	return Number.isFinite(n) ? n : d;
};
const numOrNull = (v: unknown): number | null =>
	v === null || v === undefined || v === '' || !Number.isFinite(Number(v)) ? null : Number(v);
const str = (v: unknown): string | null =>
	v === null || v === undefined || v === '' ? null : String(v);

/** span may come as "12-40", [12, 40], {start, end} or {first, last}. */
export const formatSpan = (s: unknown): string | null => {
	if (s === null || s === undefined || s === '') return null;
	if (typeof s === 'string') return s;
	if (typeof s === 'number') return `p. ${s}`;
	let a: unknown, b: unknown;
	if (Array.isArray(s)) [a, b] = s;
	else if (typeof s === 'object') {
		const o = s as Record<string, unknown>;
		a = o.start ?? o.first ?? o.from ?? o.page_start;
		b = o.end ?? o.last ?? o.to ?? o.page_end;
	}
	if (a === null || a === undefined) return null;
	return b !== null && b !== undefined && b !== a ? `p. ${a}–${b}` : `p. ${a}`;
};

const toCoverage = (c: unknown): OutlineCoverage | null => {
	if (c === null || c === undefined) return null;
	if (typeof c === 'number') return { pct: c <= 1 ? c * 100 : c };
	if (typeof c === 'string') return { state: c };
	if (typeof c === 'object') return c as OutlineCoverage;
	return null;
};

/** Percentage of pages with complete coverage, or null when unknown. */
export const coveragePct = (c: OutlineCoverage | null | undefined): number | null => {
	if (!c) return null;
	if (c.pct !== null && c.pct !== undefined && Number.isFinite(Number(c.pct))) {
		const p = Number(c.pct);
		return p <= 1 && p > 0 && !Number.isInteger(p) ? p * 100 : p;
	}
	const done = num(c.complete);
	const total = done + num(c.partial) + num(c.failed) + num(c.missing);
	return total ? (done / total) * 100 : null;
};

// Ref kinds the info endpoint knows for TOC entries; anything else in `kind` is read as the level.
const TOC_KINDS = new Set(['toc_node', 'document_version']);

const toToc = (raw: Record<string, unknown>): TocChild => ({
	id: String(raw.id ?? raw.node_id ?? ''),
	kind: TOC_KINDS.has(String(raw.kind ?? 'toc_node')) ? String(raw.kind ?? 'toc_node') : 'toc_node',
	label: String(raw.label ?? raw.title ?? raw.name ?? raw.id ?? ''),
	level: str(
		raw.level ??
			raw.node_type ??
			raw.type ??
			(TOC_KINDS.has(String(raw.kind ?? 'toc_node')) ? null : raw.kind)
	),
	doc_number: str(raw.doc_number),
	span: formatSpan(raw.span),
	pages_count: num(raw.pages_count ?? raw.pages),
	objects_count: num(raw.objects_count ?? raw.objects),
	coverage: toCoverage(raw.coverage),
	has_children: Boolean(raw.has_children ?? (Array.isArray(raw.children) && raw.children.length)),
	review_open: num(raw.review_open ?? raw.open_reviews)
});

const childrenOf = (r: unknown): Record<string, unknown>[] => {
	if (Array.isArray(r)) return r as Record<string, unknown>[];
	if (r && typeof r === 'object') {
		const o = r as Record<string, unknown>;
		for (const k of ['children', 'items', 'nodes']) if (Array.isArray(o[k])) return o[k] as never;
	}
	return [];
};

export const graphOutline = async (vid: string): Promise<Outline> => {
	const r = await request<Record<string, unknown>>(`/api/graph/${enc(vid)}/outline`);
	const root = ((r?.document as Record<string, unknown>) ?? r ?? {}) as Record<string, unknown>;
	const m = ((root.meta ?? r?.meta ?? {}) as Record<string, unknown>) || {};
	return {
		id: String(root.id ?? vid),
		kind: String(root.kind ?? 'document_version'),
		label: String(root.label ?? root.title ?? root.filename ?? 'Document'),
		meta: {
			...m,
			pages: numOrNull(m.pages),
			documents: numOrNull(m.documents),
			coverage: toCoverage(m.coverage ?? m.coverage_states),
			objects_by_category: (m.objects_by_category ?? m.objects ?? {}) as Record<string, number>,
			entities: numOrNull(m.entities),
			open_reviews: numOrNull(m.open_reviews ?? m.review_open),
			latest_run: (m.latest_run ?? m.run ?? null) as OutlineMeta['latest_run']
		},
		children: childrenOf(root.children ?? r?.children).map(toToc)
	};
};

/** The children of one TOC node (lazy expansion). */
export const graphOutlineChildren = async (vid: string, nodeId: string): Promise<TocChild[]> => {
	const r = await request<unknown>(`/api/graph/${enc(vid)}/outline${qs({ node_id: nodeId })}`);
	return childrenOf(r).map(toToc);
};

// ------------------------------------------------------------------------------------------- TOC pages
export type TocPage = {
	page_id: string;
	page_number: number;
	printed_label: string | null;
	family: string | null;
	counts_by_category: Record<string, number>;
	coverage_state: string | null;
	review_open: number;
};

export const graphTocPages = async (
	vid: string,
	nodeId: string,
	offset = 0,
	limit = 50
): Promise<{ pages: TocPage[]; total: number | null }> => {
	// plain fetch (not `request`) because the total comes in the X-Total-Count header
	const url = `${getEidosApiBase()}/api/graph/${enc(vid)}/toc/${enc(nodeId)}/pages${qs({ offset, limit })}`;
	let res: Response;
	try {
		res = await fetch(url, { headers: { Accept: 'application/json' } });
	} catch {
		throw new EidosApiError(0, `Cannot reach the Eidos API at ${getEidosApiBase()}`);
	}
	if (!res.ok) {
		let msg = `${res.status} ${res.statusText}`;
		try {
			msg = detailOf(await res.json(), msg);
		} catch {
			/* not JSON */
		}
		throw new EidosApiError(res.status, msg);
	}
	const r = (await res.json()) as unknown;
	const list = Array.isArray(r) ? r : childrenOf((r as Record<string, unknown>)?.pages ?? r);
	const total =
		numOrNull(res.headers.get('X-Total-Count')) ??
		(!Array.isArray(r) && r && typeof r === 'object' ? numOrNull((r as Record<string, unknown>).total) : null);
	return {
		total,
		pages: (list as Record<string, unknown>[]).map((p) => ({
			page_id: String(p.page_id ?? p.id),
			page_number: num(p.page_number),
			printed_label: str(p.printed_label),
			family: str(p.family),
			counts_by_category: (p.counts_by_category ?? {}) as Record<string, number>,
			coverage_state: str(p.coverage_state ?? p.coverage),
			review_open: num(p.review_open)
		}))
	};
};

// ------------------------------------------------------------------------------------------- page tree
export type TreeKind =
	| 'page'
	| 'category'
	| 'group'
	| 'object'
	| 'region'
	| 'table'
	| 'row'
	| 'cell'
	| 'entity'
	| 'coverage'
	| 'review'
	| string;

export type TreeNode = {
	id: string;
	kind: TreeKind;
	ref: NodeRef | null;
	label: string;
	subtype: string | null;
	count: number | null;
	more: number;
	provenance: Provenance | null;
	bbox: BBox | null;
	page_id: string | null;
	category: string | null;
	children: TreeNode[];
};

export type OutsideTarget = {
	kind: string;
	id: string;
	label: string;
	page_number: number | null;
	page_id?: string | null;
};

export type TreeLink = {
	id: string | null;
	source: string;
	target: string;
	rel_type: string;
	tier: string;
	status: string | null;
	confidence: number | null;
	evidence_count: number | null;
	outside_target: OutsideTarget | null;
	/** the source is not in the tree (a link coming in from another page / node) */
	outside_source: OutsideTarget | null;
	/** the endpoint is in the tree but beyond the group cap: the group node that holds it */
	hidden_source_in: string | null;
	hidden_target_in: string | null;
	/** one endpoint is an ancestor of the other (drawn by the tree already) */
	nested: boolean;
};

export type PageTree = {
	page: TreeNode;
	page_number: number | null;
	printed_label: string | null;
	version_id: string | null;
	links: TreeLink[];
};

const toBBox = (b: unknown): BBox | null => {
	if (!b) return null;
	if (Array.isArray(b) && b.length === 4) {
		const [x0, y0, x1, y1] = b.map(Number);
		return { x0, y0, x1, y1 };
	}
	if (typeof b === 'object') {
		const o = b as Record<string, unknown>;
		if (['x0', 'y0', 'x1', 'y1'].every((k) => Number.isFinite(Number(o[k]))))
			return { x0: +o.x0!, y0: +o.y0!, x1: +o.x1!, y1: +o.y1! };
	}
	return null;
};

const toRef = (r: unknown): NodeRef | null => {
	if (!r || typeof r !== 'object') return null;
	const o = r as Record<string, unknown>;
	if (o.kind === undefined || o.id === undefined || o.id === null) return null;
	return { kind: String(o.kind), id: String(o.id) };
};

const toTree = (raw: Record<string, unknown>, pageId: string | null): TreeNode => {
	const prov = raw.provenance && typeof raw.provenance === 'object' ? raw.provenance : null;
	const more = raw.more;
	return {
		id: String(raw.id),
		kind: String(raw.kind ?? 'object'),
		ref: toRef(raw.ref),
		label: String(raw.label ?? raw.name ?? raw.id ?? ''),
		subtype: str(raw.subtype),
		count: numOrNull(raw.count),
		more: typeof more === 'number' ? more : num((more as Record<string, unknown>)?.count ?? more),
		provenance: prov as Provenance | null,
		bbox: toBBox(raw.bbox),
		page_id: str(raw.page_id) ?? pageId,
		category: str(raw.category),
		children: childrenOf(raw.children ?? []).map((c) => toTree(c, str(raw.page_id) ?? pageId))
	};
};

export const graphPageTree = async (pageId: string, limitPerGroup = 50): Promise<PageTree> => {
	const r = await request<Record<string, unknown>>(
		`/api/graph/page/${enc(pageId)}/tree${qs({ limit_per_group: limitPerGroup })}`
	);
	let rootRaw = (r.page ?? r.root ?? r.tree ?? r) as Record<string, unknown>;
	// tolerate {page: {...meta}, categories: [...]} as well as {page: {..., children: [...]}}
	if (!Array.isArray(rootRaw.children) && Array.isArray(r.categories))
		rootRaw = { ...rootRaw, children: r.categories };
	if (rootRaw.id === undefined) rootRaw = { ...rootRaw, id: `page:${pageId}` };
	if (rootRaw.kind === undefined) rootRaw = { ...rootRaw, kind: 'page' };
	if (!rootRaw.ref) rootRaw = { ...rootRaw, ref: { kind: 'page', id: pageId } };
	const page = toTree(rootRaw, pageId);
	const meta = (r.meta ?? {}) as Record<string, unknown>;
	const links = (Array.isArray(r.links) ? r.links : []) as Record<string, unknown>[];
	return {
		page,
		page_number: numOrNull(rootRaw.page_number ?? r.page_number ?? meta.page_number),
		printed_label: str(rootRaw.printed_label ?? r.printed_label ?? meta.printed_label),
		version_id: str(rootRaw.version_id ?? r.version_id ?? meta.version_id),
		links: links.map((l) => {
			const o = l.outside_target as Record<string, unknown> | null | undefined;
			const os = l.outside_source as Record<string, unknown> | null | undefined;
			return {
				id: str(l.id ?? l.edge_id),
				source: String(l.source),
				target: String(l.target ?? ''),
				rel_type: String(l.rel_type ?? ''),
				tier: String(l.tier ?? 'EXTRACTED').toUpperCase(),
				status: str(l.status),
				confidence: numOrNull(l.confidence),
				evidence_count: numOrNull(l.evidence_count),
				outside_target: o
					? {
							kind: String(o.kind),
							id: String(o.id),
							label: String(o.label ?? o.id),
							page_number: numOrNull(o.page_number),
							page_id: str(o.page_id)
						}
					: null,
				outside_source: os
					? {
							kind: String(os.kind),
							id: String(os.id),
							label: String(os.label ?? os.id),
							page_number: numOrNull(os.page_number),
							page_id: str(os.page_id)
						}
					: null,
				hidden_source_in: str(l.hidden_source_in),
				hidden_target_in: str(l.hidden_target_in),
				nested: Boolean(l.nested)
			};
		})
	};
};

// ------------------------------------------------------------------------------------------- node info
export type InfoHeader = {
	kind: string;
	id: string;
	label: string;
	type: string | null;
	observed_type: string | null;
	normalized_type: string | null;
	status: string | null;
	confidence: number | null;
	provenance: Provenance | null;
	page_id: string | null;
	page_number: number | null;
	printed_label: string | null;
	bbox: BBox | null;
	crop_url: string | null;
	version_id: string | null;
};

export type InfoChildGroup = { group: string; count: number; items: InfoItem[] };

export type InfoRelation = {
	edge_id: string | null;
	tier: string;
	status: string | null;
	confidence: number | null;
	evidence_count: number;
	target: InfoItem;
};

export type InfoRelGroup = {
	rel_type: string;
	direction: 'in' | 'out';
	/** all links of this type and direction (items may be capped) */
	total: number;
	items: InfoRelation[];
};

export type InfoEvidence = {
	id: string | null;
	type: string | null;
	text: string | null;
	page_id: string | null;
	page_number: number | null;
	bbox: BBox | null;
	crop_url: string | null;
	rel_type: string | null;
};

export type InfoTable = { title: string | null; header: string[]; rows: string[][]; total_rows: number | null };

export type InfoReview = { id: string; title: string; status: string | null; severity: string | null };

export type NodeInfo = {
	header: InfoHeader;
	text: string | null;
	fields: [string, unknown][];
	ancestors: InfoItem[];
	children: InfoChildGroup[];
	relationships: InfoRelGroup[];
	evidence: InfoEvidence[];
	entities: InfoItem[];
	table: InfoTable | null;
	/** one row per coverage stage ({stage, state, metrics, gaps…}) */
	coverage: Record<string, unknown>[];
	review: InfoReview[];
};

const toItem = (raw: unknown, defaultKind: string | null = null): InfoItem | null => {
	if (!raw || typeof raw !== 'object') return null;
	const o = raw as Record<string, unknown>;
	const ref = toRef(o.ref);
	const kind = ref?.kind ?? str(o.kind) ?? defaultKind;
	const id = ref?.id ?? str(o.id);
	if (!kind || !id) return null;
	return {
		...o,
		kind,
		id,
		label: String(o.label ?? o.name ?? o.title ?? id),
		type: str(o.type ?? o.node_type ?? o.object_type ?? o.region_type ?? o.entity_type),
		subtype: str(o.subtype),
		page_id: str(o.page_id),
		page_number: numOrNull(o.page_number),
		bbox: toBBox(o.bbox),
		count: numOrNull(o.count)
	};
};

const items = (v: unknown, defaultKind: string | null = null): InfoItem[] =>
	(Array.isArray(v) ? v : []).map((x) => toItem(x, defaultKind)).filter((x): x is InfoItem => !!x);

/** dict-of-lists or list-of-groups → [{group, count, items}] */
const toChildGroups = (v: unknown): InfoChildGroup[] => {
	if (!v) return [];
	if (Array.isArray(v)) {
		if (v.length && v.every((g) => g && typeof g === 'object' && ('items' in g || 'children' in g)))
			return v.map((g) => {
				const o = g as Record<string, unknown>;
				const its = items(o.items ?? o.children);
				return {
					group: String(o.group ?? o.label ?? o.type ?? 'Items'),
					count: num(o.count ?? o.total, its.length),
					items: its
				};
			});
		const its = items(v);
		const by = new Map<string, InfoItem[]>();
		for (const it of its) {
			const k = it.type ?? it.kind;
			if (!by.has(k)) by.set(k, []);
			by.get(k)!.push(it);
		}
		return [...by.entries()].map(([group, its2]) => ({ group, count: its2.length, items: its2 }));
	}
	if (typeof v === 'object')
		return Object.entries(v as Record<string, unknown>).map(([group, g]) => {
			if (Array.isArray(g)) {
				const its = items(g);
				return { group, count: its.length, items: its };
			}
			const o = (g ?? {}) as Record<string, unknown>;
			const its = items(o.items ?? o.children);
			return { group, count: num(o.count ?? o.total, its.length), items: its };
		});
	return [];
};

const toRelation = (raw: Record<string, unknown>, fallbackTier: string): InfoRelation | null => {
	const t = toItem(raw.target ?? raw.other ?? raw.node ?? raw);
	if (!t) return null;
	if (raw.target_label && !(raw.target as Record<string, unknown>)?.label)
		t.label = String(raw.target_label);
	return {
		edge_id: str(raw.edge_id ?? (raw.target ? raw.id : null)),
		tier: String(raw.tier ?? fallbackTier ?? 'EXTRACTED').toUpperCase(),
		status: str(raw.status),
		confidence: numOrNull(raw.confidence),
		evidence_count: num(raw.evidence_count ?? raw.evidence),
		target: t
	};
};

const toRelGroups = (v: unknown): InfoRelGroup[] => {
	const out: InfoRelGroup[] = [];
	const push = (rel: string, dir: unknown, list: unknown, total?: unknown, tier = 'EXTRACTED') => {
		const its = (Array.isArray(list) ? list : [])
			.map((x) => toRelation(x as Record<string, unknown>, tier))
			.filter((x): x is InfoRelation => !!x);
		const d = String(dir ?? 'out').toLowerCase().startsWith('in') ? 'in' : 'out';
		const cur = out.find((g) => g.rel_type === rel && g.direction === d);
		if (cur) {
			cur.items.push(...its);
			cur.total = Math.max(cur.total, cur.items.length);
		} else out.push({ rel_type: rel, direction: d, total: num(total, its.length), items: its });
	};
	if (Array.isArray(v)) {
		for (const g of v as Record<string, unknown>[]) {
			if (Array.isArray(g.items ?? g.edges ?? g.targets))
				push(String(g.rel_type), g.direction ?? g.dir, g.items ?? g.edges ?? g.targets, g.total);
			else push(String(g.rel_type), g.direction ?? g.dir, [g]); // a flat list of edges
		}
	} else if (v && typeof v === 'object') {
		for (const [rel, g] of Object.entries(v as Record<string, unknown>)) {
			if (Array.isArray(g)) push(rel, 'out', g);
			else if (g && typeof g === 'object')
				for (const [dir, list] of Object.entries(g as Record<string, unknown>)) push(rel, dir, list);
		}
	}
	return out;
};

const toEvidence = (raw: Record<string, unknown>): InfoEvidence => ({
	id: str(raw.id ?? raw.evidence_id),
	type: str(raw.type ?? raw.evidence_type),
	text: str(raw.text ?? raw.source_text),
	page_id: str(raw.page_id),
	page_number: numOrNull(raw.page_number),
	bbox: toBBox(raw.bbox ?? raw.bbox_normalized),
	crop_url: str(raw.crop_url ?? raw.image_url),
	rel_type: str(raw.rel_type)
});

const toTable = (v: unknown): InfoTable | null => {
	if (!v || typeof v !== 'object') return null;
	const o = v as Record<string, unknown>;
	const cell = (c: unknown) =>
		c && typeof c === 'object'
			? String((c as Record<string, unknown>).text ?? (c as Record<string, unknown>).value ?? '')
			: String(c ?? '');
	const header = (Array.isArray(o.header) ? o.header : Array.isArray(o.columns) ? o.columns : []).map(
		cell
	);
	const rows = (Array.isArray(o.rows) ? o.rows : []).map((r) => {
		if (Array.isArray(r)) return r.map(cell);
		const ro = (r ?? {}) as Record<string, unknown>;
		if (Array.isArray(ro.values)) return ro.values.map(cell);
		if (Array.isArray(ro.cells)) return ro.cells.map(cell);
		return header.length ? header.map((h) => cell(ro[h])) : Object.values(ro).map(cell);
	});
	if (!header.length && !rows.length) return null;
	return {
		title: str(o.title),
		header,
		rows,
		total_rows: numOrNull(o.total_rows ?? o.rows_total ?? o.n_rows)
	};
};

const SKIP_FIELDS = new Set(['image_uri', 'crop_url', 'bbox', 'text']);

export const graphNodeInfo = async (kind: string, id: string): Promise<NodeInfo> => {
	const r = await request<Record<string, unknown>>(
		`/api/graph/node/${enc(kind)}/${enc(id)}/info`
	);
	const h = (r.header ?? r.node ?? r) as Record<string, unknown>;
	const prov = (h.provenance ?? r.provenance ?? null) as Provenance | null;
	const pageRef = (h.page && typeof h.page === 'object' ? h.page : null) as Record<string, unknown> | null;
	const asObj = (x: unknown) =>
		x && typeof x === 'object' && !Array.isArray(x) ? (x as Record<string, unknown>) : null;
	const structured = asObj(r.content ?? r.structured);
	const extra = asObj(r.fields ?? h.fields);
	const content = structured || extra ? { ...(structured ?? {}), ...(extra ?? {}) } : null;
	const text = str(r.text ?? (content as Record<string, unknown> | null)?.text ?? h.text);
	const fields = content && typeof content === 'object' && !Array.isArray(content)
		? Object.entries(content).filter(
				([k, v]) => !SKIP_FIELDS.has(k) && v !== null && v !== undefined && v !== ''
			)
		: [];
	const review = (Array.isArray(r.review) ? r.review : Array.isArray(r.reviews) ? r.reviews : []).map(
		(x) => {
			const o = x as Record<string, unknown>;
			return {
				id: String(o.id ?? ''),
				title: String(o.title ?? o.summary ?? o.reason ?? o.message ?? o.issue_type ?? 'Review item'),
				status: str(o.status ?? o.state ?? o.issue_type),
				severity: str(o.severity ?? o.priority)
			};
		}
	);
	return {
		header: {
			kind: String(h.kind ?? kind),
			id: String(h.id ?? id),
			label: String(h.label ?? h.name ?? id),
			type: str(h.type ?? h.node_type),
			observed_type: str(h.observed_type),
			normalized_type: str(h.normalized_type ?? h.normalised_type),
			status: str(h.status),
			confidence: numOrNull(h.confidence ?? prov?.confidence),
			provenance: prov,
			page_id: str(h.page_id ?? pageRef?.id),
			page_number: numOrNull(h.page_number ?? pageRef?.page_number),
			printed_label: str(h.printed_label ?? pageRef?.printed_label),
			bbox: toBBox(h.bbox),
			crop_url: str(h.crop_url),
			version_id: str(h.version_id ?? r.version_id)
		},
		text,
		fields,
		ancestors: items(r.ancestors),
		children: toChildGroups(r.children),
		relationships: toRelGroups(r.relationships),
		evidence: (Array.isArray(r.evidence) ? r.evidence : []).map((e) =>
			toEvidence(e as Record<string, unknown>)
		),
		entities: items(r.entities, 'entity'),
		table: toTable(r.table),
		coverage: (Array.isArray(r.coverage)
			? r.coverage
			: r.coverage && typeof r.coverage === 'object'
				? [r.coverage]
				: []
		).filter((x) => x && typeof x === 'object') as Record<string, unknown>[],
		review
	};
};

/** The best image for a node header or an evidence row. */
export const infoImage = (o: {
	crop_url: string | null;
	page_id: string | null;
	bbox: BBox | null;
}): string | null => {
	if (o.crop_url) return resolveEidosUrl(o.crop_url);
	if (o.page_id && o.bbox) return pageCropUrl(o.page_id, o.bbox, 700);
	return null;
};

/** In-app link to the graph screen. */
export const classifiedGraphHref = (
	vid: string,
	p: { mode?: string; page?: string; kind?: string; id?: string } = {}
) => `/eidos/graph${qs({ vid, ...p })}`;
