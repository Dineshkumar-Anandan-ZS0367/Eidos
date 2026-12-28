// Knowledge-graph canvas logic, ported from Eidos/src/eidos/ui_data/kg.py (more_stub, parse_stub, short_rel,
// tidy_edges, to_elements) and Eidos/ui/views/graph.py (STYLE, TIER_STYLE, KIND_LABEL). Pure functions only.
import type { KgEdge, KgMore, KgNode } from '$lib/api';

export const DEFAULT_LIMIT = 12;
export const MORE = 'more';

/** display group -> (colour, cytoscape shape, size) — graph.py STYLE */
export const STYLE: Record<string, { color: string; shape: string; size: number }> = {
	Pack: { color: '#7c3aed', shape: 'star', size: 40 },
	Section: { color: '#6366f1', shape: 'round-rectangle', size: 32 },
	Document: { color: '#2563eb', shape: 'round-rectangle', size: 30 },
	Subsection: { color: '#0ea5e9', shape: 'round-rectangle', size: 24 },
	Page: { color: '#14b8a6', shape: 'rectangle', size: 24 },
	Sheet: { color: '#0d9488', shape: 'round-pentagon', size: 30 },
	View: { color: '#22c55e', shape: 'round-hexagon', size: 30 },
	Region: { color: '#65a30d', shape: 'round-diamond', size: 22 },
	'Title block': { color: '#eab308', shape: 'round-tag', size: 24 },
	Table: { color: '#f97316', shape: 'round-rectangle', size: 24 },
	Item: { color: '#64748b', shape: 'ellipse', size: 20 },
	Residual: { color: '#ef4444', shape: 'round-triangle', size: 20 },
	Entity: { color: '#db2777', shape: 'diamond', size: 26 },
	Version: { color: '#475569', shape: 'octagon', size: 28 },
	More: { color: '#1f2937', shape: 'ellipse', size: 30 }
};

/** tier -> (colour, line style) — graph.py TIER_STYLE */
export const TIER_STYLE: Record<string, { color: string; line: 'solid' | 'dashed' | 'dotted' }> = {
	EXTRACTED: { color: '#94a3b8', line: 'solid' },
	INFERRED: { color: '#f59e0b', line: 'dashed' },
	AMBIGUOUS: { color: '#ef4444', line: 'dotted' },
	MORE: { color: '#64748b', line: 'dashed' }
};

export const KIND_LABEL: Record<string, string> = {
	entity: 'Tag / entity',
	toc_node: 'Document / section',
	region: 'Drawing view / region',
	object: 'Information item',
	page: 'Page',
	table: 'Table',
	table_group: 'Table group',
	row: 'Table row',
	document_version: 'Document version',
	more: 'More'
};

export const kindLabel = (k: string | null | undefined) => (k ? (KIND_LABEL[k] ?? k) : '');

export const humanize = (s: unknown): string => {
	if (s === null || s === undefined) return '';
	const t = String(s).replace(/_/g, ' ').trim();
	return t ? t.charAt(0).toUpperCase() + t.slice(1) : t;
};

export const shortRel = (rel: string) => rel.replace(/_/g, ' ').toLowerCase();

// ---------------------------------------------------------------------------------------------- "+N more" stubs
export type StubInfo = { parent: string; rel_type: string; dir: 'in' | 'out'; offset: number };

/** A clickable placeholder node for the rest of one relationship group (kg.more_stub). */
export const moreStub = (parentId: string, m: KgMore): { node: KgNode; edge: KgEdge } => {
	const sid = `${MORE}|${parentId}|${m.rel_type}|${m.dir}|${m.offset}`;
	const noun =
		(
			{
				page: 'pages',
				object: 'items',
				region: 'regions',
				toc_node: 'sections',
				entity: 'entities'
			} as Record<string, string>
		)[m.other_kind ?? ''] ?? 'more';
	return {
		node: {
			id: sid,
			kind: MORE,
			group: 'More',
			name: `+${m.remaining} ${noun}`,
			full_name: `${m.remaining} more via ${m.rel_type} (${m.dir})`,
			parent: parentId,
			rel_type: m.rel_type,
			dir: m.dir,
			offset: m.offset
		},
		edge: {
			id: `e|${sid}`,
			source: m.dir === 'out' ? parentId : sid,
			target: m.dir === 'out' ? sid : parentId,
			rel_type: m.rel_type,
			tier: 'MORE',
			status: 'confirmed',
			confidence: null,
			origin: 'stub',
			family: 'more'
		}
	};
};

export const parseStub = (stubId: string): StubInfo | null => {
	const parts = stubId.split('|');
	if (parts.length !== 5 || parts[0] !== MORE) return null;
	const offset = parseInt(parts[4], 10);
	if (Number.isNaN(offset)) return null;
	return { parent: parts[1], rel_type: parts[2], dir: parts[3] as 'in' | 'out', offset };
};

// ---------------------------------------------------------------------------------------------- tidy links
// containment links: child -> parent (src is the child) and parent -> child (src is the parent)
export const CHILD_TO_PARENT = new Set([
	'REGION_OF_PAGE',
	'CHILD_REGION_OF',
	'ON_PAGE',
	'IN_REGION',
	'PART_OF_OBJECT',
	'IN_SECTION',
	'BELONGS_TO_SECTION',
	'CHILD_SECTION_OF',
	'CHILD_VIEW_OF',
	'ROW_OF_TABLE',
	'CELL_OF_ROW',
	'TABLE_OF_OBJECT',
	'FRAGMENT_OF_TABLE',
	'PAGE_OF_DOCUMENT'
]);
export const PARENT_TO_CHILD = new Set(['HAS_VIEW', 'HAS_LIST_ITEM']);

const rank = (e: KgEdge): [number, number] => [
	e.origin === 'stored' ? 1 : 0,
	CHILD_TO_PARENT.has(e.rel_type) ? 0 : 1
];
const gt = (a: [number, number], b: [number, number]) =>
	a[0] !== b[0] ? a[0] > b[0] : a[1] > b[1];

/**
 * Readable canvas (kg.tidy_edges): (1) one link per node pair — a stored (evidence-backed) link wins over a
 * structural one, so HAS_VIEW hides the mirror CHILD_REGION_OF; (2) a containment shortcut is hidden when the
 * canvas already shows the two-step path (view -> sheet -> page hides view -> page). Nothing is deleted, only
 * not drawn.
 */
export const tidyEdges = (edges: KgEdge[]): KgEdge[] => {
	const byPair = new Map<string, KgEdge>();
	for (const e of edges) {
		const k = e.source < e.target ? `${e.source}\u0000${e.target}` : `${e.target}\u0000${e.source}`;
		const cur = byPair.get(k);
		if (cur === undefined || gt(rank(e), rank(cur))) byPair.set(k, e);
	}
	const kept = [...byPair.values()];
	const parentPairs = new Map<string, [string, string]>();
	for (const e of kept) {
		if (CHILD_TO_PARENT.has(e.rel_type))
			parentPairs.set(`${e.source}\u0000${e.target}`, [e.source, e.target]);
		else if (PARENT_TO_CHILD.has(e.rel_type))
			parentPairs.set(`${e.target}\u0000${e.source}`, [e.target, e.source]);
	}
	const childrenOf = new Map<string, Set<string>>(); // child -> its parents
	for (const [c, p] of parentPairs.values()) {
		if (!childrenOf.has(c)) childrenOf.set(c, new Set());
		childrenOf.get(c)!.add(p);
	}
	const shortcut = (c: string, p: string): boolean => {
		for (const w of childrenOf.get(c) ?? []) {
			if (w !== c && w !== p && childrenOf.get(w)?.has(p)) return true;
		}
		return false;
	};
	const out: KgEdge[] = [];
	for (const e of kept) {
		if (CHILD_TO_PARENT.has(e.rel_type) && shortcut(e.source, e.target)) continue;
		if (PARENT_TO_CHILD.has(e.rel_type) && shortcut(e.target, e.source)) continue;
		out.push(e);
	}
	return out;
};

// ---------------------------------------------------------------------------------------------- elements
export type NodeData = {
	id: string;
	group: string;
	name: string;
	kind: string;
	full: string;
	detail: string | null;
	page: number | null;
};
export type EdgeData = {
	id: string;
	source: string;
	target: string;
	tier: string;
	name: string;
	rel_type: string;
	status: string | null;
};
export type Elements = { nodes: { data: NodeData }[]; edges: { data: EdgeData }[] };

const TIERS = new Set(['EXTRACTED', 'INFERRED', 'AMBIGUOUS', 'MORE']);

/** Canvas state -> cytoscape elements (kg.to_elements). Edges whose endpoints are not on the canvas are dropped. */
export const toElements = (
	nodes: Record<string, KgNode>,
	edges: Record<string, KgEdge>,
	tidy = true
): Elements => {
	const ns = Object.values(nodes).map((n) => ({
		data: {
			id: n.id,
			group: n.group,
			name: n.name,
			kind: n.kind,
			full: (n.full_name as string) || n.name,
			detail: (n.detail as string | null) ?? null,
			page: (n.page_number as number | null) ?? null
		}
	}));
	let live = Object.values(edges).filter((e) => e.source in nodes && e.target in nodes);
	if (tidy) live = tidyEdges(live);
	const es = live.map((e) => {
		const tier = e.tier || 'EXTRACTED';
		return {
			data: {
				id: e.id,
				source: e.source,
				target: e.target,
				tier: TIERS.has(tier) ? tier : 'EXTRACTED',
				name: shortRel(e.rel_type),
				rel_type: e.rel_type,
				status: e.status ?? null
			}
		};
	});
	return { nodes: ns, edges: es };
};
