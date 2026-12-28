// Per-document canvas state for the knowledge-graph explorer (port of ui/views/graph.py _canvas/_merge/...).
// Kept in a Svelte store keyed by version id, so leaving the graph page and coming back keeps the canvas.
import { get, writable } from 'svelte/store';
import {
	graphExpand,
	graphNode,
	graphStart,
	type KgEdge,
	type KgNode,
	type KgResult
} from '$lib/api';
import { DEFAULT_LIMIT, MORE, moreStub, parseStub } from './kg';

export type Selection = { type: 'node' | 'edge'; id: string } | null;

export type CanvasState = {
	nodes: Record<string, KgNode>;
	edges: Record<string, KgEdge>;
	/** node id -> {"REL|dir": rows already loaded} */
	shown: Record<string, Record<string, number>>;
	expanded: Record<string, true>;
	selected: Selection;
	/** the node whose neighbours were loaded last (new nodes are placed around it) */
	focus: string | null;
	/** bump to re-run the whole layout */
	relayout: number;
	/** bump to drop the cytoscape instance (Clear canvas) */
	rev: number;
	/** saved positions and viewport, restored when the canvas is mounted again */
	positions: Record<string, { x: number; y: number }>;
	viewport: { zoom: number; pan: { x: number; y: number } } | null;
};

export type ExplorerOptions = {
	limit: number;
	families: string[];
	showLabels: boolean;
	tidy: boolean;
};

const blank = (rev = 0): CanvasState => ({
	nodes: {},
	edges: {},
	shown: {},
	expanded: {},
	selected: null,
	focus: null,
	relayout: 0,
	rev,
	positions: {},
	viewport: null
});

export const kgCanvases = writable<Record<string, CanvasState>>({});

/** Bumped on every canvas mutation (the canvas objects are mutated in place). */
export const kgRev = writable(0);

export const kgOptions = writable<ExplorerOptions>({
	limit: DEFAULT_LIMIT,
	families: [],
	showLabels: false,
	tidy: true
});

const touch = () => {
	kgCanvases.update((m) => m);
	kgRev.update((n) => n + 1);
};

export const canvasFor = (vid: string): CanvasState => {
	const all = get(kgCanvases);
	if (!all[vid]) all[vid] = blank(); // no notification: the empty canvas renders the same
	return all[vid];
};

export const resetCanvas = (vid: string) => {
	const c = canvasFor(vid);
	kgCanvases.update((m) => ({ ...m, [vid]: blank(c.rev + 1) }));
	kgRev.update((n) => n + 1);
};

const limit = () => Math.max(3, Math.min(60, Number(get(kgOptions).limit) || DEFAULT_LIMIT));
const families = () => {
	const f = get(kgOptions).families;
	return f && f.length ? f : undefined;
};

// ---------------------------------------------------------------------------------------------- mutations
const merge = (c: CanvasState, res: KgResult, parent: string | null): number => {
	let added = 0;
	for (const n of res.nodes ?? []) {
		if (!(n.id in c.nodes)) {
			c.nodes[n.id] = n;
			added++;
		}
	}
	for (const e of res.edges ?? []) c.edges[e.id] = e;
	if (parent) {
		for (const m of res.more ?? []) {
			const stub = moreStub(parent, m);
			c.nodes[stub.node.id] = stub.node;
			c.edges[stub.edge.id] = stub.edge;
		}
	}
	return added;
};

const removeIds = (c: CanvasState, ids: string[]) => {
	const gone = new Set(ids);
	for (const i of gone) {
		delete c.nodes[i];
		delete c.positions[i];
	}
	for (const [k, e] of Object.entries(c.edges)) {
		if (gone.has(e.source) || gone.has(e.target)) delete c.edges[k];
	}
	if (c.selected?.type === 'node' && gone.has(c.selected.id)) c.selected = null;
	if (c.selected?.type === 'edge' && !(c.selected.id in c.edges)) c.selected = null;
};

const dropStubs = (c: CanvasState, parent: string, rel?: string, dir?: string) => {
	const ids = Object.values(c.nodes)
		.filter(
			(n) =>
				n.kind === MORE &&
				n.parent === parent &&
				(rel === undefined || (n.rel_type === rel && n.dir === dir))
		)
		.map((n) => n.id);
	if (ids.length) removeIds(c, ids);
};

export const removeNode = (vid: string, id: string) => {
	removeIds(canvasFor(vid), [id]);
	touch();
};

export const select = (vid: string, sel: Selection) => {
	canvasFor(vid).selected = sel;
	touch();
};

export const bumpRelayout = (vid: string) => {
	canvasFor(vid).relayout++;
	touch();
};

/** Saved by the canvas when it unmounts. */
export const saveView = (
	vid: string,
	rev: number,
	positions: Record<string, { x: number; y: number }>,
	viewport: CanvasState['viewport']
) => {
	const c = get(kgCanvases)[vid];
	if (!c || c.rev !== rev) return; // the canvas was cleared meanwhile
	c.positions = positions;
	c.viewport = viewport;
};

/** "Start from TOC": the pack and its top-level sections. */
export const startFromToc = async (vid: string): Promise<number> => {
	const res = await graphStart(vid);
	const c = canvasFor(vid);
	if (!res?.nodes?.length) return 0;
	const root = res.nodes[0].id;
	const added = merge(c, res, root);
	(c.shown[root] ??= {})['CHILD_SECTION_OF|in'] = 40;
	c.expanded[root] = true;
	c.focus = root;
	c.selected = { type: 'node', id: root };
	touch();
	return added;
};

/** Double-click / Expand: the node's primary relationship groups, first page of each. */
export const expandNode = async (vid: string, nid: string): Promise<number> => {
	const c = canvasFor(vid);
	const n = c.nodes[nid];
	if (!n) return 0;
	if (n.kind === MORE) return loadMore(vid, nid);
	if (c.expanded[nid]) {
		c.selected = { type: 'node', id: nid };
		touch();
		return 0;
	}
	const lim = limit();
	const res = await graphExpand(vid, {
		node_id: nid,
		kind: n.kind,
		mode: 'primary',
		limit: lim,
		offset: 0,
		families: families()
	});
	c.focus = nid;
	const shown = (c.shown[nid] ??= {});
	for (const e of res.edges ?? []) {
		const key = `${e.rel_type}|${e.source === nid ? 'out' : 'in'}`;
		shown[key] = Math.max(shown[key] ?? 0, lim);
	}
	c.expanded[nid] = true;
	dropStubs(c, nid);
	const added = merge(c, res, nid);
	if (nid in c.nodes) c.selected = { type: 'node', id: nid };
	touch();
	return added;
};

/** "Show" / "More" in the side panel: one relationship group, next page. */
export const loadGroup = async (
	vid: string,
	nid: string,
	rel: string,
	dir: 'in' | 'out'
): Promise<number> => {
	const c = canvasFor(vid);
	const n = c.nodes[nid];
	if (!n) return 0;
	const key = `${rel}|${dir}`;
	const done = c.shown[nid]?.[key] ?? 0;
	const lim = limit();
	const res = await graphExpand(vid, {
		node_id: nid,
		kind: n.kind,
		mode: 'group',
		rel_type: rel,
		dir,
		limit: lim,
		offset: done
	});
	(c.shown[nid] ??= {})[key] = done + lim;
	c.focus = nid;
	dropStubs(c, nid, rel, dir);
	const added = merge(c, res, nid);
	touch();
	return added;
};

/** A "+N more" node: replaces itself with the next page of its group. */
export const loadMore = async (vid: string, stubId: string): Promise<number> => {
	const c = canvasFor(vid);
	const s = parseStub(stubId);
	if (!s) return 0;
	const parent = c.nodes[s.parent];
	if (!parent) {
		removeIds(c, [stubId]);
		touch();
		return 0;
	}
	const lim = limit();
	const res = await graphExpand(vid, {
		node_id: s.parent,
		kind: parent.kind,
		mode: 'group',
		rel_type: s.rel_type,
		dir: s.dir,
		limit: lim,
		offset: s.offset
	});
	removeIds(c, [stubId]);
	(c.shown[s.parent] ??= {})[`${s.rel_type}|${s.dir}`] = s.offset + lim;
	c.focus = s.parent;
	const added = merge(c, res, s.parent);
	touch();
	return added;
};

/** Search hit / query params: put a node on the canvas, select it and (optionally) expand it. */
export const addNode = async (
	vid: string,
	kind: string,
	id: string,
	expand = true
): Promise<boolean> => {
	const c = canvasFor(vid);
	if (!(id in c.nodes)) {
		const card = await graphNode(vid, kind, id);
		if (!card) return false;
		const node: KgNode = {
			id,
			kind: card.kind ?? kind,
			group: card.group ?? 'Item',
			name: card.name ?? kind,
			full_name: card.full_name ?? card.name,
			detail: card.detail ?? null,
			page_number: card.page_number ?? null,
			page_id: card.page_id ?? null,
			bbox: card.bbox ?? null
		};
		c.nodes[id] = node;
		c.focus = id;
	}
	c.selected = { type: 'node', id };
	touch();
	if (expand) await expandNode(vid, id);
	return true;
};
