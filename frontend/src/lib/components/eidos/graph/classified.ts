// Classified knowledge graph: colours, categories and the two element builders (document map, page focus).
// Pure TypeScript; the component (ClassifiedGraph.svelte) owns the state objects and mutates them in place.
import type {
	NodeRef,
	Outline,
	OutlineCoverage,
	OutsideTarget,
	PageTree,
	Provenance,
	TocChild,
	TocPage,
	TreeLink,
	TreeNode
} from '$lib/api/graph';
import { coveragePct } from '$lib/api/graph';

// ---------------------------------------------------------------------------------------------- categories
export type CatKey = 'text' | 'table' | 'drawing' | 'metadata' | 'entities' | 'residual';

export const CATS: Record<CatKey, { label: string; color: string }> = {
	text: { label: 'Text objects', color: '#3b82f6' },
	table: { label: 'Table objects', color: '#f97316' },
	drawing: { label: 'Drawing objects', color: '#22c55e' },
	metadata: { label: 'Document metadata objects', color: '#f59e0b' },
	entities: { label: 'Engineering entities', color: '#ec4899' },
	residual: { label: 'Residual & coverage', color: '#ef4444' }
};
export const CAT_ORDER: CatKey[] = ['text', 'table', 'drawing', 'metadata', 'entities', 'residual'];

/** "Text objects", "text", "cat:table", "Document metadata objects"… → category key. */
export const catKey = (...hints: (string | null | undefined)[]): CatKey | null => {
	for (const h of hints) {
		const s = (h ?? '').toLowerCase();
		if (!s) continue;
		if (/residual|coverage|uncovered/.test(s)) return 'residual';
		if (/entit/.test(s)) return 'entities';
		if (/meta|title.?block/.test(s)) return 'metadata';
		if (/table/.test(s)) return 'table';
		if (/drawing|diagram|view/.test(s)) return 'drawing';
		if (/text/.test(s)) return 'text';
	}
	return null;
};

export const catColor = (k: CatKey | null | undefined) => (k ? CATS[k].color : '#64748b');

/** Map-mode levels (classification-graph.png). */
export const LEVELS: Record<string, { label: string; color: string }> = {
	document: { label: 'Document', color: '#7c3aed' },
	pack: { label: 'Pack', color: '#7c3aed' },
	section: { label: 'Section', color: '#6366f1' },
	doc: { label: 'Document', color: '#0891b2' },
	subsection: { label: 'Subsection', color: '#818cf8' },
	page: { label: 'Page', color: '#14b8a6' }
};

export const levelKey = (level: string | null | undefined, depth: number): string => {
	const s = (level ?? '').toLowerCase();
	if (/pack|root/.test(s)) return 'pack';
	if (/sub/.test(s)) return 'subsection';
	if (/section|chapter|part/.test(s)) return 'section';
	if (/doc|drawing|sheet/.test(s)) return 'doc';
	return depth <= 1 ? 'section' : depth === 2 ? 'doc' : 'subsection';
};

// ---------------------------------------------------------------------------------------------- tiers, provenance
export const TIERS: Record<string, { color: string; line: 'solid' | 'dashed' | 'dotted'; label: string }> = {
	EXTRACTED: { color: '#64748b', line: 'solid', label: 'Extracted (read from the document)' },
	INFERRED: { color: '#f59e0b', line: 'dashed', label: 'Inferred' },
	AMBIGUOUS: { color: '#ef4444', line: 'dotted', label: 'Ambiguous (needs review)' }
};
export const tierOf = (t: string | null | undefined) => TIERS[(t ?? '').toUpperCase()] ?? TIERS.EXTRACTED;

export const PROV: Record<string, { label: string; color: string }> = {
	docling: { label: 'Docling', color: '#0ea5e9' },
	rules: { label: 'Rules', color: '#64748b' },
	vlm: { label: 'AI vision', color: '#8b5cf6' },
	verified: { label: 'Verified', color: '#10b981' },
	human: { label: 'Human', color: '#14b8a6' },
	derived: { label: 'Derived', color: '#94a3b8' }
};
export const provOf = (p: Provenance | null | undefined) =>
	p?.method ? (PROV[String(p.method).toLowerCase()] ?? { label: String(p.method), color: '#94a3b8' }) : null;

export const pct = (c: number | null | undefined) =>
	c === null || c === undefined || !Number.isFinite(Number(c))
		? ''
		: `${Math.round(Number(c) <= 1 ? Number(c) * 100 : Number(c))}%`;

export const COVERAGE_COLOR: Record<string, string> = {
	complete: '#10b981',
	partial: '#f59e0b',
	failed: '#ef4444',
	missing: '#94a3b8'
};
export const coverageColor = (state: string | null | undefined) =>
	COVERAGE_COLOR[(state ?? '').toLowerCase()] ?? '#94a3b8';

const short = (s: string, n = 46) => {
	const t = s.replace(/\s+/g, ' ').trim();
	return t.length > n ? `${t.slice(0, n - 1)}…` : t;
};

const plural = (n: number, one: string, many = `${one}s`) =>
	`${n.toLocaleString()} ${n === 1 ? one : many}`;

// ---------------------------------------------------------------------------------------------- canvas elements
export type CNode = {
	id: string;
	label: string;
	/** full text for the tooltip */
	full: string;
	/** comma-separated classes: root | toc | page | category | group | item | more | outside | collapsed … */
	cls: string;
	color: string;
	/** fill colour (set by the canvas from the theme for items) */
	fill?: string;
	/** coloured border override (coverage state on map pages) */
	ring?: string;
};
export type CEdge = {
	id: string;
	source: string;
	target: string;
	cls: string;
	/** true: part of the dagre layout (tree edges, outside stubs) */
	layout: boolean;
	color?: string;
	label?: string;
};
export type CElements = { nodes: CNode[]; edges: CEdge[] };

// ====================================================================================== document map
export type MapNode = {
	id: string;
	kind: 'document' | 'toc' | 'page' | 'more';
	ref: NodeRef | null;
	parent: string | null;
	depth: number;
	toc?: TocChild;
	page?: TocPage;
	/** null = not loaded yet */
	children: string[] | null;
	pagesLoaded: number;
	pagesTotal: number | null;
};

export type MapState = {
	vid: string;
	outline: Outline;
	nodes: Record<string, MapNode>;
	expanded: Set<string>;
	/** visible-children cap per node (client side) */
	cap: Map<string, number>;
};

export const MAP_ROOT = 'doc';
export const MAP_CAP = 30;
export const PAGES_PER_LOAD = 50;

export const tocId = (id: string) => `toc|${id}`;
export const pageNodeId = (parent: string, pageId: string) => `pg|${parent}|${pageId}`;
export const moreId = (parent: string) => `more|${parent}`;

export const newMap = (vid: string, outline: Outline): MapState => {
	const m: MapState = {
		vid,
		outline,
		nodes: {
			[MAP_ROOT]: {
				id: MAP_ROOT,
				kind: 'document',
				ref: { kind: outline.kind || 'document_version', id: outline.id || vid },
				parent: null,
				depth: 0,
				children: [],
				pagesLoaded: 0,
				pagesTotal: outline.meta.pages
			}
		},
		expanded: new Set([MAP_ROOT]),
		cap: new Map()
	};
	addTocChildren(m, MAP_ROOT, outline.children);
	return m;
};

export const addTocChildren = (m: MapState, parent: string, list: TocChild[]) => {
	const p = m.nodes[parent];
	const ids = p.children ?? [];
	for (const t of list) {
		const id = tocId(t.id);
		if (!m.nodes[id])
			m.nodes[id] = {
				id,
				kind: 'toc',
				ref: { kind: t.kind || 'toc_node', id: t.id },
				parent,
				depth: p.depth + 1,
				toc: t,
				children: null,
				pagesLoaded: 0,
				pagesTotal: t.pages_count || null
			};
		if (!ids.includes(id)) ids.push(id);
	}
	p.children = ids;
};

export const addPages = (m: MapState, parent: string, pages: TocPage[], total: number | null) => {
	const p = m.nodes[parent];
	const ids = p.children ?? [];
	for (const pg of pages) {
		const id = pageNodeId(parent, pg.page_id);
		if (!m.nodes[id])
			m.nodes[id] = {
				id,
				kind: 'page',
				ref: { kind: 'page', id: pg.page_id },
				parent,
				depth: p.depth + 1,
				page: pg,
				children: [],
				pagesLoaded: 0,
				pagesTotal: null
			};
		if (!ids.includes(id)) ids.push(id);
	}
	p.children = ids;
	p.pagesLoaded += pages.length;
	if (total !== null) p.pagesTotal = total;
	if (pages.length < PAGES_PER_LOAD && p.pagesTotal !== null && p.pagesLoaded < p.pagesTotal)
		p.pagesTotal = p.pagesLoaded; // the server had fewer than announced
};

const countsLine = (c: Record<string, number>): string => {
	const parts: string[] = [];
	const abbr: Record<CatKey, string> = {
		text: 'txt',
		table: 'tbl',
		drawing: 'dwg',
		metadata: 'meta',
		entities: 'ent',
		residual: 'res'
	};
	const by: Partial<Record<CatKey, number>> = {};
	for (const [k, v] of Object.entries(c ?? {})) {
		const ck = catKey(k);
		if (ck && v) by[ck] = (by[ck] ?? 0) + Number(v);
	}
	for (const k of CAT_ORDER) if (by[k]) parts.push(`${by[k]} ${abbr[k]}`);
	return parts.join(' · ');
};

const covLine = (c: OutlineCoverage | null) => {
	const p = coveragePct(c);
	return p === null ? (c?.state ? String(c.state) : '') : `${Math.round(p)}% covered`;
};

export const mapNodeLabel = (m: MapState, n: MapNode): { label: string; full: string } => {
	if (n.kind === 'document') {
		const meta = m.outline.meta;
		const bits = [
			meta.pages !== null ? plural(meta.pages, 'page') : '',
			meta.documents !== null ? plural(meta.documents, 'document') : '',
			covLine(meta.coverage)
		].filter(Boolean);
		return { label: `${short(m.outline.label, 60)}\n${bits.join(' · ')}`, full: m.outline.label };
	}
	if (n.kind === 'toc' && n.toc) {
		const t = n.toc;
		const name = `${t.doc_number ? `${t.doc_number}  ` : ''}${t.label}`;
		const bits = [
			t.pages_count ? plural(t.pages_count, 'page') : t.span ?? '',
			t.objects_count ? `${t.objects_count.toLocaleString()} obj` : '',
			covLine(t.coverage),
			t.review_open ? `⚑ ${t.review_open}` : ''
		].filter(Boolean);
		const open = m.expanded.has(n.id) ? '▾ ' : t.has_children || t.pages_count ? '▸ ' : '';
		return { label: `${open}${short(name, 52)}\n${bits.join(' · ')}`, full: name };
	}
	if (n.kind === 'page' && n.page) {
		const p = n.page;
		const name = `Page ${p.page_number}${p.printed_label ? ` (${p.printed_label})` : ''}`;
		const sub = [countsLine(p.counts_by_category), p.review_open ? `⚑ ${p.review_open}` : '']
			.filter(Boolean)
			.join(' · ');
		return {
			label: sub ? `${name}\n${sub}` : name,
			full: `${name}${p.family ? ` · ${p.family}` : ''}${p.coverage_state ? ` · coverage ${p.coverage_state}` : ''}`
		};
	}
	return { label: n.id, full: n.id };
};

/** Remaining children not shown: client cap + pages the server still has. */
export const mapRemaining = (m: MapState, n: MapNode): { client: number; server: number } => {
	const kids = n.children ?? [];
	const cap = m.cap.get(n.id) ?? MAP_CAP;
	const client = Math.max(0, kids.length - cap);
	const server =
		(n.kind === 'toc' || n.kind === 'document') && n.pagesLoaded > 0 && n.pagesTotal !== null
			? Math.max(0, n.pagesTotal - n.pagesLoaded)
			: 0;
	return { client, server };
};

export const buildMap = (m: MapState): CElements => {
	const nodes: CNode[] = [];
	const edges: CEdge[] = [];
	const walk = (id: string) => {
		const n = m.nodes[id];
		if (!n) return;
		const { label, full } = mapNodeLabel(m, n);
		let cls = n.kind === 'document' ? 'root' : n.kind;
		let color = LEVELS.page.color;
		let ring: string | undefined;
		if (n.kind === 'document') color = LEVELS.document.color;
		else if (n.kind === 'toc') {
			const lk = levelKey(n.toc?.level, n.depth);
			color = LEVELS[lk].color;
			cls += ` lvl-${lk}`;
			const cp = coveragePct(n.toc?.coverage ?? null);
			if (cp !== null) ring = cp >= 95 ? COVERAGE_COLOR.complete : cp >= 60 ? COVERAGE_COLOR.partial : COVERAGE_COLOR.failed;
		} else if (n.kind === 'page') {
			ring = n.page?.coverage_state ? coverageColor(n.page.coverage_state) : undefined;
			if (n.page?.review_open) cls += ' review';
		}
		const hasKids = n.kind === 'toc' && (n.toc?.has_children || (n.toc?.pages_count ?? 0) > 0);
		if (hasKids && !m.expanded.has(id)) cls += ' collapsed';
		nodes.push({ id, label, full, cls, color, ring });
		if (!m.expanded.has(id) || !n.children) return;
		const cap = m.cap.get(id) ?? MAP_CAP;
		for (const c of n.children.slice(0, cap)) {
			edges.push({ id: `t|${id}|${c}`, source: id, target: c, cls: 'tree', layout: true });
			walk(c);
		}
		const r = mapRemaining(m, n);
		if (r.client + r.server > 0) {
			const sid = moreId(id);
			const noun = n.children.length && m.nodes[n.children[0]]?.kind === 'page' ? 'pages' : 'more';
			nodes.push({
				id: sid,
				label: `+${(r.client + r.server).toLocaleString()} ${noun}`,
				full: 'Click to show more',
				cls: 'more',
				color: '#94a3b8'
			});
			edges.push({ id: `t|${id}|${sid}`, source: id, target: sid, cls: 'tree', layout: true });
		}
	};
	walk(MAP_ROOT);
	return { nodes, edges };
};

/** Map node ids from the root down to `id`. */
export const mapPath = (m: MapState, id: string): string[] => {
	const out: string[] = [];
	let cur: string | null = id;
	while (cur && m.nodes[cur]) {
		out.unshift(cur);
		cur = m.nodes[cur].parent;
	}
	return out;
};

// ====================================================================================== page focus
export type PageIdx = { node: TreeNode; parent: string | null; cat: CatKey | null; depth: number };

export type PageView = {
	pageId: string;
	tree: PageTree;
	index: Map<string, PageIdx>;
	expanded: Set<string>;
	cap: Map<string, number>;
	limitPerGroup: number;
};

export const ITEM_CAP = 8;
export const GROUP_CAP = 24;

export const indexTree = (tree: PageTree): Map<string, PageIdx> => {
	const idx = new Map<string, PageIdx>();
	const walk = (n: TreeNode, parent: string | null, cat: CatKey | null, depth: number) => {
		let c = cat;
		if (n.kind === 'category') c = catKey(n.category, n.subtype, n.id, n.label) ?? cat;
		else if (!c) c = catKey(n.category);
		idx.set(n.id, { node: n, parent, cat: c, depth });
		for (const k of n.children) walk(k, n.id, c, depth + 1);
	};
	walk(tree.page, null, null, 0);
	return idx;
};

/** page + categories open; groups open while the canvas stays readable; rows, regions… closed. */
export const defaultExpanded = (tree: PageTree): Set<string> => {
	// first view stays readable: page -> categories -> groups, and only small groups pre-opened (~18 items);
	// everything else opens on click
	const s = new Set<string>([tree.page.id]);
	let budget = 18;
	for (const cat of tree.page.children) s.add(cat.id);
	const groups = tree.page.children.flatMap((c) => c.children).filter((g) => g.children.length);
	// smallest groups first, so many small groups open rather than one huge one
	for (const g of [...groups].sort((a, b) => a.children.length - b.children.length)) {
		const cost = Math.min(g.children.length, ITEM_CAP);
		if (budget - cost < 0) continue;
		budget -= cost;
		s.add(g.id);
	}
	return s;
};

export const newPageView = (pageId: string, tree: PageTree, limitPerGroup: number): PageView => ({
	pageId,
	tree,
	index: indexTree(tree),
	expanded: defaultExpanded(tree),
	cap: new Map(),
	limitPerGroup
});

/** Keep expansion and caps when the tree is re-fetched with a larger limit_per_group. */
export const replaceTree = (v: PageView, tree: PageTree, limitPerGroup: number) => {
	v.tree = tree;
	v.index = indexTree(tree);
	v.limitPerGroup = limitPerGroup;
};

export const capFor = (v: PageView, n: TreeNode) =>
	v.cap.get(n.id) ?? (n.kind === 'page' || n.kind === 'category' ? GROUP_CAP : ITEM_CAP);

export const serverMore = (n: TreeNode) =>
	n.more > 0 ? n.more : n.kind === 'group' && n.count !== null ? Math.max(0, n.count - n.children.length) : 0;

export const treeRemaining = (v: PageView, n: TreeNode) => ({
	client: Math.max(0, n.children.length - capFor(v, n)),
	server: serverMore(n)
});

const KIND_NOUN: Record<string, string> = {
	row: 'cells',
	table: 'rows',
	region: 'items',
	group: 'items',
	category: 'groups'
};

/** Items under a node: its own count, else the sum over its groups (page, category), else its children. */
export const itemTotal = (n: TreeNode): number => {
	if (n.count !== null && n.count > 0) return n.count;
	if (n.kind === 'page' || n.kind === 'category')
		return n.children.reduce((a, c) => a + itemTotal(c), 0) + n.more;
	return n.children.length + n.more;
};

export const treeNodeLabel = (v: PageView, n: TreeNode): { label: string; full: string } => {
	if (n.kind === 'page') {
		const t = v.tree;
		const name = `Page ${t.page_number ?? ''}${t.printed_label ? ` (${t.printed_label})` : ''}`.trim();
		return { label: `${name}\n${plural(itemTotal(n), 'object')}`, full: n.label || name };
	}
	const count = itemTotal(n);
	const open = v.expanded.has(n.id);
	const arrow = n.children.length ? (open ? '▾ ' : '▸ ') : '';
	if (n.kind === 'category' || n.kind === 'group') {
		return { label: `${arrow}${short(n.label, 40)}\n${count.toLocaleString()}`, full: n.label };
	}
	const prov = provOf(n.provenance);
	const conf = n.provenance?.confidence;
	const bits = [
		n.subtype && n.subtype.toLowerCase() !== n.label.toLowerCase() ? short(n.subtype, 24) : '',
		n.children.length && !open ? `${itemTotal(n)} ${KIND_NOUN[n.kind] ?? 'items'}` : '',
		prov && prov.label !== 'Docling' ? `${prov.label}${conf !== null && conf !== undefined ? ` ${pct(conf)}` : ''}` : ''
	].filter(Boolean);
	return {
		label: bits.length ? `${arrow}${short(n.label)}\n${bits.join(' · ')}` : `${arrow}${short(n.label)}`,
		full: n.label
	};
};

export type LinkBundle = { id: string; source: string; target: string; links: TreeLink[] };

export const outsideId = (o: OutsideTarget) => `out|${o.kind}|${o.id}`;

export type PageBuild = CElements & {
	/** edge id -> the links it draws (aggregated when an endpoint is collapsed) */
	bundles: Record<string, LinkBundle>;
	/** outside stub id -> target */
	outside: Record<string, OutsideTarget>;
	visible: Set<string>;
};

export const buildPage = (
	v: PageView,
	opts: { links: boolean; outside: boolean; tiers: Set<string> }
): PageBuild => {
	const nodes: CNode[] = [];
	const edges: CEdge[] = [];
	const visible = new Set<string>();

	const walk = (n: TreeNode) => {
		const meta = v.index.get(n.id);
		const cat = meta?.cat ?? null;
		const { label, full } = treeNodeLabel(v, n);
		let cls =
			n.kind === 'page'
				? 'root'
				: n.kind === 'category'
					? 'category'
					: n.kind === 'group'
						? 'group'
						: `item k-${n.kind}`;
		if (n.children.length && !v.expanded.has(n.id)) cls += ' collapsed';
		if (n.kind === 'review' || n.kind === 'coverage') cls += ' warn';
		const p = (n.provenance?.method ?? '').toString().toLowerCase();
		if (p === 'vlm') cls += ' vlm';
		nodes.push({
			id: n.id,
			label,
			full,
			cls,
			color: n.kind === 'page' ? LEVELS.page.color : catColor(cat)
		});
		visible.add(n.id);
		if (!v.expanded.has(n.id)) return;
		const cap = capFor(v, n);
		for (const c of n.children.slice(0, cap)) {
			edges.push({ id: `t|${c.id}`, source: n.id, target: c.id, cls: 'tree', layout: true });
			walk(c);
		}
		const r = treeRemaining(v, n);
		if (r.client + r.server > 0) {
			const sid = moreId(n.id);
			nodes.push({
				id: sid,
				label: `+${(r.client + r.server).toLocaleString()} more`,
				full: 'Click to show more',
				cls: 'more',
				color: catColor(cat)
			});
			edges.push({ id: `t|${sid}`, source: n.id, target: sid, cls: 'tree', layout: true });
		}
	};
	walk(v.tree.page);

	const bundles: Record<string, LinkBundle> = {};
	const outside: Record<string, OutsideTarget> = {};
	if (opts.links || opts.outside) {
		const visibleOf = (id: string): string | null => {
			let cur: string | null = id;
			while (cur) {
				if (visible.has(cur)) return cur;
				cur = v.index.get(cur)?.parent ?? null;
			}
			return null;
		};
		const isAncestor = (a: string, b: string) => {
			let cur: string | null = v.index.get(b)?.parent ?? null;
			while (cur) {
				if (cur === a) return true;
				cur = v.index.get(cur)?.parent ?? null;
			}
			return false;
		};
		const stubLayout = new Set<string>();
		const stub = (o: OutsideTarget, tier: string, incoming: boolean): string => {
			const id = outsideId(o);
			if (!outside[id]) {
				outside[id] = o;
				const pg = o.page_number !== null && o.page_number !== undefined ? ` p.${o.page_number}` : '';
				nodes.push({
					id,
					label: `${incoming ? '←' : '→'} ${short(o.label, 34)}${pg}`,
					full: `${o.label} (${o.kind}${pg}) — click to go there`,
					cls: 'outside',
					color: tierOf(tier).color
				});
			}
			return id;
		};
		// an endpoint in the tree but hidden (collapsed, or beyond the group cap) is drawn on its nearest visible
		// ancestor; beyond the server cap the API names the group that holds it (hidden_*_in)
		const endpoint = (id: string, hiddenIn: string | null) =>
			visibleOf(id) ?? (hiddenIn ? visibleOf(hiddenIn) : null);
		for (const l of v.tree.links) {
			if (!opts.tiers.has(l.tier) || l.nested) continue;
			if ((l.outside_source || l.outside_target) && !opts.outside) continue;
			if (!l.outside_source && !l.outside_target && !opts.links) continue;
			let s: string | null;
			let t: string | null;
			let kind = 'link';
			if (l.outside_source && l.outside_target) continue;
			if (l.outside_target) {
				s = endpoint(l.source, l.hidden_source_in);
				if (!s) continue;
				t = stub(l.outside_target, l.tier, false);
				kind = 'outlink';
			} else if (l.outside_source) {
				t = endpoint(l.target, l.hidden_target_in);
				if (!t) continue;
				s = stub(l.outside_source, l.tier, true);
				kind = 'inlink';
			} else {
				s = endpoint(l.source, l.hidden_source_in);
				t = endpoint(l.target, l.hidden_target_in);
			}
			if (!s || !t || s === t) continue;
			if (kind === 'link' && (isAncestor(s, t) || isAncestor(t, s))) continue;
			const key = `${kind}|${s}|${t}|${l.rel_type}`;
			const b = (bundles[key] ??= { id: key, source: s, target: t, links: [] });
			b.links.push(l);
		}
		for (const b of Object.values(bundles)) {
			const tiers = b.links.map((l) => l.tier);
			const tier = tiers.includes('AMBIGUOUS') ? 'AMBIGUOUS' : tiers.includes('INFERRED') ? 'INFERRED' : 'EXTRACTED';
			const out = b.id.startsWith('outlink|') || b.id.startsWith('inlink|');
			// each stub is placed by dagre through its first link (incoming stubs sit below their target too)
			const stubId = b.id.startsWith('inlink|') ? b.source : b.target;
			const layout = out && !stubLayout.has(stubId);
			if (layout) stubLayout.add(stubId);
			const rel = b.links[0].rel_type.replace(/_/g, ' ').toLowerCase();
			const flip = layout && b.id.startsWith('inlink|'); // layout edges run parent -> stub
			edges.push({
				id: b.id,
				source: flip ? b.target : b.source,
				target: flip ? b.source : b.target,
				cls: `${out ? 'outlink' : 'link'}${flip ? ' incoming' : ''} tier-${tier}${b.links.length > 1 ? ' agg' : ''}${b.links.every((l) => (l.status ?? '').toLowerCase() === 'candidate') ? ' candidate' : ''}`,
				layout,
				color: tierOf(tier).color,
				label: b.links.length > 1 ? `${rel} ×${b.links.length}` : rel
			});
		}
	}
	return { nodes, edges, bundles, outside, visible };
};

/** Tree ids from the page down to `id`. */
export const treePath = (v: PageView, id: string): string[] => {
	const out: string[] = [];
	let cur: string | null = id;
	while (cur && v.index.has(cur)) {
		out.unshift(cur);
		cur = v.index.get(cur)!.parent;
	}
	return out;
};

/** Find a tree node by its graph ref (kind, id). */
export const findByRef = (v: PageView, kind: string, id: string): string | null => {
	if (v.index.has(id)) return id; // a tree id (category / group / field from the info payload)
	for (const [tid, m] of v.index) if (m.node.ref && m.node.ref.id === id && m.node.ref.kind === kind) return tid;
	for (const [tid, m] of v.index) if (m.node.ref && m.node.ref.id === id) return tid;
	return null;
};

/** Make a tree node visible: open its ancestors and raise their caps so it is not hidden behind "+N more". */
export const revealInTree = (v: PageView, tid: string) => {
	const path = treePath(v, tid);
	for (let i = 0; i < path.length - 1; i++) {
		const pid = path[i];
		v.expanded.add(pid);
		const parent = v.index.get(pid)!.node;
		const pos = parent.children.findIndex((c) => c.id === path[i + 1]);
		if (pos >= capFor(v, parent)) v.cap.set(pid, pos + 1);
	}
};

// ---------------------------------------------------------------------------------------------- per-document memory
/** Leaving the graph screen and coming back keeps the map and the last page focus. */
export const memory = new Map<string, { map: MapState | null; page: PageView | null }>();
