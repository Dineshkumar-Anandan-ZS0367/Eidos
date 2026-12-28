<script lang="ts" module>
	export type GraphParams = {
		mode: string | null;
		page: string | null;
		kind: string | null;
		id: string | null;
	};
</script>

<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Classified knowledge graph (docs/WORKSPACE_CONTRACTS.md, "Agent F2"):
	//   1. Document map: document → TOC sections → documents → subsections → pages, top-down (dagre), lazy.
	//   2. Page focus: the classified page tree (page → categories → groups → items) with link overlays and
	//      outside-link stubs, plus a breadcrumb back up.
	//   3. Free expand: the existing click-to-expand explorer (GraphExplorer), unchanged.
	import { onDestroy, untrack } from 'svelte';
	import { toast } from '$lib/stores/toast';
	import { findPageByNumber } from '$lib/api';
	import {
		graphNodeInfo,
		graphOutline,
		graphOutlineChildren,
		graphPageTree,
		graphSearch,
		graphTocPages,
		type InfoHeader,
		type InfoItem,
		type KgSearchHit,
		type OutsideTarget,
		type TreeNode
	} from '$lib/api/graph';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import ClassCanvas from './ClassCanvas.svelte';
	import SidePanel, { type PanelActions, type PanelTarget, type SummaryChild } from './SidePanel.svelte';
	import GraphExplorer from './GraphExplorer.svelte';
	import { kindLabel } from './kg';
	import {
		CATS,
		CAT_ORDER,
		COVERAGE_COLOR,
		LEVELS,
		MAP_CAP,
		MAP_ROOT,
		PROV,
		TIERS,
		addPages,
		addTocChildren,
		buildMap,
		buildPage,
		capFor,
		catColor,
		findByRef,
		itemTotal,
		levelKey,
		mapNodeLabel,
		mapPath,
		mapRemaining,
		memory,
		moreId,
		newMap,
		newPageView,
		PAGES_PER_LOAD,
		replaceTree,
		revealInTree,
		tocId,
		treeRemaining,
		type CElements,
		type MapNode,
		type MapState,
		type PageBuild,
		type PageView
	} from './classified';

	let {
		vid,
		params,
		onUrl
	}: { vid: string; params: GraphParams; onUrl: (p: GraphParams, push: boolean) => void } = $props();

	type Mode = 'map' | 'page' | 'free';

	// ------------------------------------------------------------------------------------------ state
	// The map and page models are plain objects mutated in place; `rev` is bumped after every mutation.
	const mem = untrack(() => {
		const m = memory.get(vid) ?? { map: null, page: null };
		memory.set(vid, m);
		return m;
	});
	let map = $state.raw<MapState | null>(mem.map);
	let pv = $state.raw<PageView | null>(mem.page);

	let mode = $state<Mode>('map');
	let rev = $state(0);
	const touch = () => rev++;

	let mapSel = $state<string>(MAP_ROOT);
	let pageSel = $state<string | null>(null);
	let edgeSel = $state<string | null>(null);
	let fitReq = $state<{ ids: string[]; tick: number } | null>(null);
	let fitTick = 0;
	const fitOn = (ids: string[]) => (fitReq = { ids, tick: ++fitTick });

	let outlineError = $state('');
	let pageError = $state('');
	let crumbs = $state<InfoItem[]>([]);
	let pageHead = $state<InfoHeader | null>(null);
	let freeTarget = $state<{ kind: string; id: string } | null>(null);
	let busy = $state(0);

	let showLinks = $state(true);
	let showOutside = $state(true);
	let edgeLabels = $state(false);
	let tierOn = $state<Record<string, boolean>>({ EXTRACTED: true, INFERRED: true, AMBIGUOUS: true });

	const run = async <T,>(label: string, fn: () => Promise<T>): Promise<T | undefined> => {
		busy++;
		try {
			return await fn();
		} catch (e) {
			toast.error(`${label}: ${(e as Error).message}`);
			return undefined;
		} finally {
			busy--;
		}
	};

	// ------------------------------------------------------------------------------------------ URL
	const keyOf = (p: Partial<GraphParams>) =>
		JSON.stringify([p.mode || null, p.page || null, p.kind || null, p.id || null]);
	let lastKey = '';

	const setUrl = (p: Partial<GraphParams>, push = false) => {
		const full: GraphParams = {
			mode: p.mode ?? null,
			page: p.page ?? null,
			kind: p.kind ?? null,
			id: p.id ?? null
		};
		const k = keyOf(full);
		if (k === lastKey) return;
		lastKey = k;
		onUrl(full, push);
	};

	$effect(() => {
		const p = params;
		const k = keyOf(p);
		if (k === lastKey) return;
		lastKey = k;
		untrack(() => applyParams(p));
	});

	const applyParams = async (p: GraphParams) => {
		if (p.mode === 'free') {
			mode = 'free';
			freeTarget = p.kind && p.id ? { kind: p.kind, id: p.id } : null;
			return;
		}
		if (p.page) {
			const pid = await run($i18n.t('Open page'), () => resolvePage(p.page!));
			if (pid)
				await openPage(pid, {
					select: p.kind && p.id ? { kind: p.kind, id: p.id } : null,
					url: false
				});
			else if (pid === null) {
				toast.error($i18n.t('Page {{n}} was not found in this document.', { n: p.page }));
				await goMap({ url: false });
			}
			return;
		}
		if (p.kind && p.id) {
			await reveal({ kind: p.kind, id: p.id, label: '' }, false);
			return;
		}
		await goMap({ url: false });
	};

	/** `page=` takes a page id or a 1-based page number. */
	const resolvePage = async (v: string): Promise<string | null> => {
		if (/^\d{1,6}$/.test(v)) {
			const p = await findPageByNumber(vid, parseInt(v));
			return p?.page_id ?? null;
		}
		return v;
	};

	// ------------------------------------------------------------------------------------------ document map
	const ensureMap = async (): Promise<MapState | null> => {
		if (map) return map;
		outlineError = '';
		busy++;
		try {
			const outline = await graphOutline(vid);
			const m = newMap(vid, outline);
			if (!outline.children.length && (outline.meta.pages ?? 1) > 0)
				await loadPages(m, m.nodes[MAP_ROOT]).catch(() => undefined);
			map = m;
			mem.map = map;
			touch();
		} catch (e) {
			outlineError = (e as Error).message;
		} finally {
			busy--;
		}
		return map;
	};

	const visibleMapKids = (m: MapState, id: string): string[] => {
		const n = m.nodes[id];
		if (!n?.children || !m.expanded.has(id)) return [];
		const kids = n.children.slice(0, m.cap.get(id) ?? MAP_CAP);
		const r = mapRemaining(m, n);
		return r.client + r.server ? [...kids, moreId(id)] : kids;
	};

	// a document without a TOC lists all its pages under the root (node_id = vid, see Agent G's router)
	const loadPages = async (m: MapState, n: MapNode) => {
		const nodeId = n.toc?.id ?? (n.kind === 'document' ? vid : null);
		if (!nodeId) return;
		const r = await graphTocPages(vid, nodeId, n.pagesLoaded, PAGES_PER_LOAD);
		addPages(m, n.id, r.pages, r.total ?? n.toc?.pages_count ?? n.pagesTotal ?? null);
	};

	const loadChildren = async (m: MapState, n: MapNode) => {
		if (n.children !== null || !n.toc) return;
		n.children = [];
		try {
			if (n.toc.has_children) addTocChildren(m, n.id, await graphOutlineChildren(vid, n.toc.id));
			if (!n.children.length && n.toc.pages_count > 0) await loadPages(m, n);
		} catch (e) {
			n.children = null;
			throw e;
		}
	};

	const expandMap = async (id: string, fit = true) => {
		const m = map;
		const n = m?.nodes[id];
		if (!m || !n || (n.kind !== 'toc' && n.kind !== 'document')) return;
		await run($i18n.t('Expand'), () => loadChildren(m, n));
		m.expanded.add(id);
		touch();
		if (fit) fitOn([id, ...visibleMapKids(m, id)]);
	};

	const moreMap = async (parent: string) => {
		const m = map;
		const n = m?.nodes[parent];
		if (!m || !n) return;
		const r = mapRemaining(m, n);
		const cap = m.cap.get(parent) ?? MAP_CAP;
		if (r.client > 0) m.cap.set(parent, cap + 50);
		else if (r.server > 0) {
			await run($i18n.t('Load more pages'), () => loadPages(m, n));
			m.cap.set(parent, n.children?.length ?? cap);
		}
		touch();
		fitOn([parent, ...visibleMapKids(m, parent).slice(cap)]);
	};

	const tapMap = async (id: string) => {
		if (id.startsWith('more|')) return moreMap(id.slice(5));
		const m = map;
		const n = m?.nodes[id];
		if (!m || !n) return;
		if (n.kind === 'page' && n.page) return openPage(n.page.page_id, { push: true });
		const was = mapSel === id;
		mapSel = id;
		if (n.kind === 'toc' && n.ref) setUrl({ kind: n.ref.kind, id: n.ref.id });
		else setUrl({});
		if (!m.expanded.has(id)) await expandMap(id);
		else if (was && id !== MAP_ROOT) {
			m.expanded.delete(id);
			touch();
			fitOn([id]);
		} else touch();
	};

	const goMap = async (opts: { url?: boolean; push?: boolean } = {}) => {
		mode = 'map';
		edgeSel = null;
		const m = await ensureMap();
		if (opts.url !== false) {
			const n = m?.nodes[mapSel];
			setUrl(n?.kind === 'toc' && n.ref ? { kind: n.ref.kind, id: n.ref.id } : {}, opts.push ?? true);
		}
		if (m) fitOn([mapSel, ...visibleMapKids(m, mapSel)]);
	};

	const revealToc = async (id: string) => {
		const m = await ensureMap();
		if (!m) return;
		const target = tocId(id);
		if (!m.nodes[target]) {
			const info = await run($i18n.t('Find section'), () => graphNodeInfo('toc_node', id));
			for (const a of info?.ancestors ?? []) {
				if (a.kind !== 'toc_node') continue;
				const mid = tocId(a.id);
				if (m.nodes[mid] && !m.expanded.has(mid)) await expandMap(mid, false);
			}
		}
		if (!m.nodes[target]) {
			toast.info($i18n.t('That section is not in the outline.'));
			return;
		}
		const path = mapPath(m, target);
		for (let i = 0; i < path.length - 1; i++) {
			const p = m.nodes[path[i]];
			m.expanded.add(p.id);
			const pos = p.children?.indexOf(path[i + 1]) ?? -1;
			if (pos >= (m.cap.get(p.id) ?? MAP_CAP)) m.cap.set(p.id, pos + 1);
		}
		mapSel = target;
		if (!m.expanded.has(target)) await expandMap(target, false);
		touch();
		fitOn([target, ...visibleMapKids(m, target)]);
	};

	// ------------------------------------------------------------------------------------------ page focus
	const loadCrumbs = (pageId: string) => {
		crumbs = [];
		pageHead = null;
		graphNodeInfo('page', pageId)
			.then((i) => {
				if (pv?.pageId !== pageId) return;
				crumbs = i.ancestors.filter((a) => a.kind !== 'page' && a.kind !== 'document_version');
				pageHead = i.header;
			})
			.catch(() => {
				crumbs = [];
			});
	};

	const openPage = async (
		pageId: string,
		opts: { select?: { kind: string; id: string } | null; push?: boolean; url?: boolean } = {}
	) => {
		pageError = '';
		if (!pv || pv.pageId !== pageId) {
			busy++;
			try {
				const tree = await graphPageTree(pageId, 50);
				pv = newPageView(pageId, tree, 50);
				mem.page = pv;
				loadCrumbs(pageId);
			} catch (e) {
				pageError = (e as Error).message;
				mode = 'page';
				return;
			} finally {
				busy--;
			}
		} else if (!crumbs.length) loadCrumbs(pageId);
		const v = pv!;
		mode = 'page';
		edgeSel = null;
		pageSel = v.tree.page.id;
		let fit: string[] = [];
		if (opts.select) {
			const tid = findByRef(v, opts.select.kind, opts.select.id);
			if (tid) {
				revealInTree(v, tid);
				pageSel = tid;
				fit = [tid];
			}
		}
		touch();
		// no selection: frame the page and its categories (the readable top of the tree), not every leaf
		fitOn(fit.length ? fit : [v.tree.page.id, ...v.tree.page.children.map((c) => c.id)]);
		if (opts.url !== false)
			setUrl(
				{ page: pageId, kind: opts.select?.kind ?? null, id: opts.select?.id ?? null },
				opts.push ?? true
			);
	};

	const openPageNumber = async (n: number) => {
		if (!Number.isFinite(n) || n < 1) return;
		const pid = await run($i18n.t('Open page'), () => resolvePage(String(n)));
		if (pid) await openPage(pid, { push: true });
		else if (pid === null) toast.info($i18n.t('Page {{n}} was not found in this document.', { n }));
	};

	const visibleTreeKids = (v: PageView, id: string): string[] => {
		const n = v.index.get(id)?.node;
		if (!n || !v.expanded.has(id)) return [];
		const kids = n.children.slice(0, capFor(v, n)).map((c) => c.id);
		const r = treeRemaining(v, n);
		return r.client + r.server ? [...kids, moreId(id)] : kids;
	};

	const morePage = async (parent: string) => {
		const v = pv;
		const n = v?.index.get(parent)?.node;
		if (!v || !n) return;
		const r = treeRemaining(v, n);
		const cap = capFor(v, n);
		if (r.client > 0) v.cap.set(parent, cap + 16);
		else if (r.server > 0) {
			if (v.limitPerGroup >= 1000) {
				toast.info($i18n.t('This group is very large; open it in the page viewer or the free explorer.'));
				return;
			}
			const lim = Math.min(1000, v.limitPerGroup * 4);
			const tree = await run($i18n.t('Load more'), () => graphPageTree(v.pageId, lim));
			if (!tree) return;
			replaceTree(v, tree, lim);
			v.cap.set(parent, cap + 16);
		}
		touch();
		fitOn([parent, ...visibleTreeKids(v, parent).slice(Math.max(0, cap - 2))]);
	};

	const selectTree = (tid: string, fit = true) => {
		const v = pv;
		if (!v || !v.index.has(tid)) return;
		revealInTree(v, tid);
		pageSel = tid;
		edgeSel = null;
		const ref = v.index.get(tid)!.node.ref;
		setUrl({ page: v.pageId, kind: ref?.kind ?? null, id: ref?.id ?? null });
		touch();
		if (fit) fitOn([tid]);
	};

	const tapPage = async (id: string) => {
		const v = pv;
		if (!v) return;
		if (id.startsWith('more|')) return morePage(id.slice(5));
		if (id.startsWith('out|')) {
			const o = built && 'outside' in built ? (built as PageBuild).outside[id] : null;
			if (o) await goOutside(o);
			return;
		}
		const m = v.index.get(id);
		if (!m) return;
		const was = pageSel === id;
		pageSel = id;
		edgeSel = null;
		const ref = m.node.ref;
		setUrl({ page: v.pageId, kind: ref?.kind ?? null, id: ref?.id ?? null });
		if (m.node.children.length) {
			if (!v.expanded.has(id)) {
				v.expanded.add(id);
				// an item's children come in typed groups ("Table cell", "Symbol"…): open small ones in one go
				if (m.node.kind !== 'page' && m.node.kind !== 'category' && m.node.children.length <= 4)
					for (const g of m.node.children) if (g.kind === 'group') v.expanded.add(g.id);
				touch();
				fitOn([id, ...visibleTreeKids(v, id)]);
				return;
			}
			if (was && id !== v.tree.page.id) {
				v.expanded.delete(id);
				touch();
				fitOn([id, ...(m.parent ? [m.parent] : [])]);
				return;
			}
		}
		touch();
	};

	const goOutside = async (o: OutsideTarget) => {
		if (o.kind === 'page') return openPage(o.id, { push: true });
		if (o.page_id) return openPage(o.page_id, { select: { kind: o.kind, id: o.id }, push: true });
		return reveal({ kind: o.kind, id: o.id, label: o.label });
	};

	// ------------------------------------------------------------------------------------------ reveal (any item)
	const reveal = async (item: InfoItem | { kind: string; id: string; label: string; page_id?: string | null }, url = true) => {
		const { kind, id } = item;
		if (mode === 'page' && pv) {
			const tid = findByRef(pv, kind, id);
			if (tid) return selectTree(tid);
		}
		if (['tree', 'category', 'group', 'field'].includes(kind)) {
			toast.info($i18n.t('That item is not loaded in the current page tree.'));
			return;
		}
		if (kind === 'page') return openPage(id, { push: true, url });
		if (kind === 'document_version' || kind === 'document') {
			mapSel = MAP_ROOT;
			return goMap({ url });
		}
		if (kind === 'toc_node') {
			mode = 'map';
			edgeSel = null;
			await revealToc(id);
			if (url) setUrl({ kind, id }, true);
			return;
		}
		let pageId = (item.page_id as string | null | undefined) ?? null;
		if (!pageId) {
			const info = await run($i18n.t('Find node'), () => graphNodeInfo(kind, id));
			pageId = info?.header.page_id ?? null;
		}
		if (pageId) return openPage(pageId, { select: { kind, id }, push: true, url });
		toast.info($i18n.t('That node is not on a page; showing it in the free explorer.'));
		goFree(kind, id);
	};

	const goFree = (kind?: string | null, id?: string | null) => {
		mode = 'free';
		freeTarget = kind && id ? { kind, id } : null;
		setUrl({ mode: 'free', kind: kind ?? null, id: id ?? null }, true);
	};

	const freeFromHere = () => {
		if (mode === 'page' && pv && pageSel) {
			const ref = pv.index.get(pageSel)?.node.ref;
			return goFree(ref?.kind, ref?.id);
		}
		if (mode === 'map' && map) {
			const ref = map.nodes[mapSel]?.ref;
			return goFree(ref?.kind === 'toc_node' ? ref.kind : null, ref?.kind === 'toc_node' ? ref.id : null);
		}
		goFree();
	};

	// ------------------------------------------------------------------------------------------ elements
	const built = $derived.by((): CElements | PageBuild | null => {
		void rev;
		if (mode === 'map' && map) return buildMap(map);
		if (mode === 'page' && pv)
			return buildPage(pv, {
				links: showLinks,
				outside: showOutside,
				tiers: new Set(Object.entries(tierOn).filter(([, on]) => on).map(([t]) => t))
			});
		return null;
	});
	const pageBuild = $derived(mode === 'page' && built && 'bundles' in built ? (built as PageBuild) : null);
	const linkCount = $derived(pageBuild ? Object.keys(pageBuild.bundles).length : 0);
	const pageTitle = $derived.by(() => {
		void rev;
		if (!pv) return '';
		const n = pv.tree.page_number ?? pageHead?.page_number;
		const pl = pv.tree.printed_label ?? pageHead?.printed_label;
		return `${$i18n.t('Page')} ${n ?? ''}${pl ? ` (${pl})` : ''}`;
	});
	const pageNo = $derived.by(() => {
		void rev;
		return pv?.tree.page_number ?? pageHead?.page_number ?? null;
	});

	// ------------------------------------------------------------------------------------------ panel
	const mapChild = (m: MapState, id: string): SummaryChild => {
		const n = m.nodes[id];
		const { full } = mapNodeLabel(m, n);
		return {
			id,
			label: full,
			sub: n.toc ? `${n.toc.pages_count} p` : '',
			color: n.kind === 'toc' ? LEVELS[levelKey(n.toc?.level, n.depth)].color : LEVELS.page.color
		};
	};

	const subtree = (n: TreeNode, out: Set<string> = new Set()) => {
		out.add(n.id);
		for (const c of n.children) subtree(c, out);
		return out;
	};

	const panel = $derived.by((): PanelTarget => {
		void rev;
		if (mode === 'map') {
			const m = map;
			if (!m) return { type: 'none' };
			const n = m.nodes[mapSel];
			if (!n || n.kind === 'document')
				return {
					type: 'doc',
					outline: m.outline,
					top: (m.nodes[MAP_ROOT].children ?? []).map((c) => mapChild(m, c))
				};
			if (n.kind === 'toc' && n.toc && n.ref)
				return {
					type: 'info',
					kind: n.ref.kind,
					id: n.ref.id,
					label: n.toc.label,
					color: LEVELS[levelKey(n.toc.level, n.depth)].color,
					toc: n.toc,
					canShowPages: n.toc.has_children && n.toc.pages_count > 0 && n.pagesLoaded === 0
				};
			if (n.ref) return { type: 'info', kind: n.ref.kind, id: n.ref.id, label: n.id, color: LEVELS.page.color };
			return { type: 'none' };
		}
		if (mode === 'page' && pv && pageBuild) {
			const v = pv;
			if (edgeSel && pageBuild.bundles[edgeSel]) {
				const names: Record<string, string> = {};
				for (const l of pageBuild.bundles[edgeSel].links) {
					for (const x of [l.source, l.target]) {
						const m = v.index.get(x);
						if (m) names[x] = m.node.label;
					}
				}
				return { type: 'links', links: pageBuild.bundles[edgeSel].links, names };
			}
			if (!pageSel) return { type: 'none' };
			if (pageBuild.outside[pageSel]) {
				const o = pageBuild.outside[pageSel];
				const same = (x: OutsideTarget | null) => !!x && x.kind === o.kind && x.id === o.id;
				const from = [
					...new Set(
						v.tree.links
							.filter((l) => same(l.outside_target) || same(l.outside_source))
							.map((l) => {
								const mine = same(l.outside_target) ? l.source : l.target;
								return v.index.get(mine)?.node.label ?? mine;
							})
					)
				].slice(0, 8);
				return { type: 'outside', target: o, from };
			}
			const m = v.index.get(pageSel);
			if (!m) return { type: 'none' };
			if (m.node.ref)
				return {
					type: 'info',
					kind: m.node.ref.kind,
					id: m.node.ref.id,
					label: m.node.label,
					color: m.node.kind === 'page' ? LEVELS.page.color : catColor(m.cat)
				};
			// category / group without a graph ref: a summary computed from the tree
			const ids = subtree(m.node);
			const prov: Record<string, number> = {};
			for (const id of ids) {
				const t = v.index.get(id)?.node;
				if (!t || t.kind === 'category' || t.kind === 'group' || !t.provenance?.method) continue;
				const k = String(t.provenance.method).toLowerCase();
				prov[k] = (prov[k] ?? 0) + 1;
			}
			const rels = new Map<string, { rel: string; tier: string; count: number; outside: number }>();
			for (const l of v.tree.links) {
				if (!ids.has(l.source)) continue;
				const k = `${l.rel_type}|${l.tier}`;
				const r = rels.get(k) ?? { rel: l.rel_type, tier: l.tier, count: 0, outside: 0 };
				r.count++;
				if (l.outside_target) r.outside++;
				rels.set(k, r);
			}
			return {
				type: 'summary',
				treeId: m.node.id,
				label: m.node.label,
				kindLabel:
					m.node.kind === 'category'
						? $i18n.t('Category')
						: m.node.kind === 'group'
							? `${$i18n.t('Group')}${m.cat ? ` · ${CATS[m.cat].label}` : ''}`
							: kindLabel(m.node.kind),
				color: catColor(m.cat),
				count: itemTotal(m.node),
				children: m.node.children.map((c) => ({
					id: c.id,
					label: c.label,
					sub: c.kind === 'group' || c.kind === 'category' ? String(itemTotal(c)) : (c.subtype ?? ''),
					color: catColor(v.index.get(c.id)?.cat)
				})),
				hidden: m.node.more,
				provMix: Object.entries(prov).sort((a, b) => b[1] - a[1]),
				rels: [...rels.values()].sort((a, b) => b.count - a.count)
			};
		}
		return { type: 'none' };
	});

	const actions: PanelActions = {
		onReveal: (item) => reveal(item),
		onSelectTree: (tid) => selectTree(tid),
		onSelectMap: (mid) => tapMap(mid),
		onOutside: (o) => goOutside(o),
		onFree: (kind, id) => goFree(kind, id),
		onPageFocus: (pid) => openPage(pid, { push: true }),
		onShowPages: async () => {
			const m = map;
			const n = m?.nodes[mapSel];
			if (!m || !n) return;
			await run($i18n.t('Load pages'), () => loadPages(m, n));
			m.expanded.add(n.id);
			touch();
			fitOn([n.id, ...visibleMapKids(m, n.id)]);
		}
	};

	// ------------------------------------------------------------------------------------------ search
	let query = $state('');
	let hits = $state<KgSearchHit[]>([]);
	let searching = $state(false);
	let searchOpen = $state(false);
	let searchTimer: ReturnType<typeof setTimeout> | null = null;
	let searchSeq = 0;
	let searchBox = $state<HTMLDivElement>();

	const doSearch = (q: string) => {
		if (searchTimer) clearTimeout(searchTimer);
		if (!q.trim()) {
			hits = [];
			searching = false;
			return;
		}
		searching = true;
		searchTimer = setTimeout(async () => {
			const seq = ++searchSeq;
			try {
				const r = await graphSearch(vid, q.trim());
				if (seq === searchSeq) hits = r ?? [];
			} catch {
				if (seq === searchSeq) hits = [];
			} finally {
				if (seq === searchSeq) searching = false;
			}
		}, 280);
	};

	const pickHit = (h: KgSearchHit) => {
		searchOpen = false;
		query = '';
		hits = [];
		reveal({ kind: h.kind, id: String(h.id), label: h.label });
	};

	let gotoPage = $state('');

	onDestroy(() => {
		if (searchTimer) clearTimeout(searchTimer);
	});

	// ------------------------------------------------------------------------------------------ layout
	let innerHeight = $state(900);
	const canvasHeight = $derived(Math.max(480, Math.min(1200, innerHeight - 260)));

	const mapLegend = [
		['document', LEVELS.document],
		['section', LEVELS.section],
		['doc', LEVELS.doc],
		['subsection', LEVELS.subsection],
		['page', LEVELS.page]
	] as const;

	const btn =
		'rounded-xl border border-base-200 px-3 py-1.5 text-sm transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850';
</script>

<svelte:window
	bind:innerHeight
	onclick={(e) => {
		if (searchOpen && searchBox && !searchBox.contains(e.target as Node)) searchOpen = false;
	}}
/>

<div class="flex flex-col gap-2">
	<!-- toolbar: mode switch, search, page jump -->
	<div class="flex flex-wrap items-center gap-2">
		<div class="flex rounded-xl border border-base-200 p-0.5 text-sm dark:border-base-700" role="tablist">
			{#each [['map', $i18n.t('Document map')], ['page', $i18n.t('Page focus')], ['free', $i18n.t('Free expand')]] as [m, l] (m)}
				<button
					role="tab"
					aria-selected={mode === m}
					class="rounded-lg px-3 py-1 transition {mode === m
						? 'bg-base-900 text-white dark:bg-base-100 dark:text-base-900'
						: 'text-base-600 hover:bg-base-50 disabled:opacity-40 dark:text-base-300 dark:hover:bg-base-850'}"
					disabled={m === 'page' && !pv}
					onclick={() => {
						if (m === 'map') goMap({ push: true });
						else if (m === 'page' && pv) openPage(pv.pageId, { push: true });
						else if (m === 'free') freeFromHere();
					}}>{l}</button
				>
			{/each}
		</div>

		{#if mode !== 'free'}
			<div class="relative min-w-[14rem] flex-1" bind:this={searchBox}>
				<input
					class="w-full rounded-xl border border-base-100 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-base-300 dark:border-base-800 dark:focus:border-base-600"
					placeholder={$i18n.t('Find: tag, document number, section, view…')}
					bind:value={query}
					oninput={() => {
						searchOpen = true;
						doSearch(query);
					}}
					onfocus={() => (searchOpen = true)}
					onkeydown={(e) => {
						if (e.key === 'Enter' && hits.length) pickHit(hits[0]);
						if (e.key === 'Escape') searchOpen = false;
					}}
				/>
				{#if searchOpen && query.trim()}
					<div
						class="absolute top-full right-0 left-0 z-30 mt-1 max-h-80 overflow-y-auto rounded-xl border border-base-100 bg-base-0 p-1 shadow-lg dark:border-base-800 dark:bg-base-900"
					>
						{#if searching}
							<div class="p-3"><Spinner className="size-4" /></div>
						{:else if !hits.length}
							<div class="px-3 py-2 text-xs text-base-500">{$i18n.t('Nothing matches.')}</div>
						{:else}
							{#each hits as h (`${h.kind}|${h.id}`)}
								<button
									class="flex w-full flex-col items-start rounded-lg px-2.5 py-1.5 text-left hover:bg-base-50 dark:hover:bg-base-850"
									onclick={() => pickHit(h)}
								>
									<span class="text-sm">{h.label}</span>
									<span class="text-xs text-base-500"
										>{kindLabel(h.kind)}{h.detail ? ` · ${h.detail}` : ''}{h.page_number ? ` · p.${h.page_number}` : ''}</span
									>
								</button>
							{/each}
						{/if}
					</div>
				{/if}
			</div>

			<label class="flex items-center gap-1 text-sm text-base-500">
				{$i18n.t('Page')}
				<input
					class="w-16 rounded-lg border border-base-200 bg-transparent px-2 py-1 text-center text-sm dark:border-base-700"
					type="number"
					min="1"
					bind:value={gotoPage}
					onkeydown={(e) => {
						if (e.key === 'Enter') openPageNumber(parseInt(String(gotoPage)));
					}}
					aria-label={$i18n.t('Open the page focus for a page number')}
				/>
			</label>
		{/if}
		{#if busy > 0}<Spinner className="size-4" />{/if}
	</div>

	{#if mode === 'free'}
		{#key vid}
			<GraphExplorer {vid} initialKind={freeTarget?.kind ?? null} initialId={freeTarget?.id ?? null} />
		{/key}
	{:else}
		<!-- breadcrumb (page focus) -->
		{#if mode === 'page' && pv}
			<nav class="flex flex-wrap items-center gap-1 text-xs text-base-500" aria-label={$i18n.t('Breadcrumb')}>
				<button class="rounded px-1 hover:bg-base-100 hover:text-base-900 dark:hover:bg-base-800 dark:hover:text-base-100" onclick={() => { mapSel = MAP_ROOT; goMap({ push: true }); }}
					>{map?.outline.label ?? $i18n.t('Document')}</button
				>
				{#each crumbs as c (`${c.kind}|${c.id}`)}
					<span>›</span>
					<button
						class="max-w-[18rem] truncate rounded px-1 hover:bg-base-100 hover:text-base-900 dark:hover:bg-base-800 dark:hover:text-base-100"
						title={c.label}
						onclick={() => reveal(c)}>{c.label}</button
					>
				{/each}
				<span>›</span>
				<span class="font-medium text-base-900 dark:text-base-100">{pageTitle}</span>
				{#if pageNo}
					<span class="ml-2 inline-flex gap-0.5">
						<button class="rounded px-1.5 hover:bg-base-100 dark:hover:bg-base-800" title={$i18n.t('Previous page')} aria-label={$i18n.t('Previous page')} disabled={pageNo <= 1} onclick={() => openPageNumber(pageNo - 1)}>‹</button>
						<button class="rounded px-1.5 hover:bg-base-100 dark:hover:bg-base-800" title={$i18n.t('Next page')} aria-label={$i18n.t('Next page')} onclick={() => openPageNumber(pageNo + 1)}>›</button>
					</span>
					<a class="ml-1 rounded px-1 hover:underline" href={`/eidos/page?vid=${encodeURIComponent(vid)}&page=${pageNo}`}>{$i18n.t('Open in page viewer')}</a>
				{/if}
			</nav>
		{/if}

		<div class="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_24rem]">
			<div class="min-w-0">
				{#if mode === 'map' && outlineError}
					<div
						class="flex flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-base-200 p-8 text-center dark:border-base-700"
						style="height: {canvasHeight}px"
					>
						<div class="font-medium">{$i18n.t('The document map is not available')}</div>
						<div class="max-w-md text-sm text-base-500">{outlineError}</div>
						<div class="flex gap-2">
							<button class={btn} onclick={() => goMap({ url: false })}>{$i18n.t('Retry')}</button>
							<button class={btn} onclick={() => goFree()}>{$i18n.t('Use free expand')}</button>
						</div>
					</div>
				{:else if mode === 'page' && pageError}
					<div
						class="flex flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-base-200 p-8 text-center dark:border-base-700"
						style="height: {canvasHeight}px"
					>
						<div class="font-medium">{$i18n.t('This page could not be classified')}</div>
						<div class="max-w-md text-sm text-base-500">{pageError}</div>
						<button class={btn} onclick={() => goMap({ push: true })}>{$i18n.t('Back to the document map')}</button>
					</div>
				{:else if built}
					{#key mode === 'map' ? 'map' : `page|${pv?.pageId}`}
						<ClassCanvas
							elements={built}
							selected={mode === 'map' ? mapSel : (edgeSel ?? pageSel)}
							fit={fitReq}
							{edgeLabels}
							height={canvasHeight}
							onTap={(id) => (mode === 'map' ? tapMap(id) : tapPage(id))}
							onEdgeTap={(id) => {
								if (mode === 'page' && !id.startsWith('t|')) edgeSel = id;
							}}
							onBackground={() => (edgeSel = null)}
						/>
					{/key}
				{:else}
					<div class="flex items-center justify-center rounded-2xl border border-base-100 dark:border-base-800" style="height: {canvasHeight}px">
						<Spinner className="size-6" />
					</div>
				{/if}

				<!-- legend and options -->
				<div class="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px] text-base-500">
					{#if mode === 'map'}
						<div class="flex flex-wrap items-center gap-1">
							{#each mapLegend as [k, l] (k)}
								<span class="rounded-md px-1.5 py-px text-white" style="background: {l.color}">{l.label === 'Document' && k === 'doc' ? $i18n.t('Document (TOC)') : $i18n.t(l.label)}</span>
							{/each}
						</div>
						<div class="flex items-center gap-2">
							<span>{$i18n.t('Border = coverage')}:</span>
							{#each ['complete', 'partial', 'failed'] as k (k)}
								<span class="inline-flex items-center gap-1"><span class="inline-block size-2.5 rounded-sm border-2" style="border-color: {COVERAGE_COLOR[k]}"></span>{$i18n.t(k)}</span>
							{/each}
						</div>
						<span>{$i18n.t('Click a section to expand it, click again to collapse; click a page to open its classified tree.')}</span>
					{:else}
						<div class="flex flex-wrap items-center gap-1">
							{#each CAT_ORDER as k (k)}
								<span class="rounded-md px-1.5 py-px text-white" style="background: {CATS[k].color}">{$i18n.t(CATS[k].label)}</span>
							{/each}
						</div>
						<div class="flex flex-wrap items-center gap-1.5" role="group" aria-label={$i18n.t('Link tiers')}>
							{#each Object.entries(TIERS) as [t, s] (t)}
								<button
									class="inline-flex items-center gap-1 rounded-md px-1 transition hover:bg-base-100 dark:hover:bg-base-800 {tierOn[t] ? '' : 'line-through opacity-40'}"
									title={$i18n.t('Show or hide these links')}
									onclick={() => (tierOn = { ...tierOn, [t]: !tierOn[t] })}
								>
									<svg width="20" height="6" aria-hidden="true"><line x1="0" y1="3" x2="20" y2="3" stroke={s.color} stroke-width="2" stroke-dasharray={s.line === 'dashed' ? '4 3' : s.line === 'dotted' ? '1 3' : ''} /></svg>
									{$i18n.t(s.label)}
								</button>
							{/each}
						</div>
						<div class="flex flex-wrap items-center gap-1">
							{#each Object.entries(PROV) as [k, p] (k)}
								<span class="inline-flex items-center gap-1"><span class="inline-block size-2 rounded-full" style="background: {p.color}"></span>{$i18n.t(p.label)}</span>
							{/each}
						</div>
						<label class="inline-flex items-center gap-1"><input type="checkbox" bind:checked={showLinks} />{$i18n.t('Links')} ({linkCount})</label>
						<label class="inline-flex items-center gap-1"><input type="checkbox" bind:checked={showOutside} />{$i18n.t('Outside links')}</label>
						<label class="inline-flex items-center gap-1"><input type="checkbox" bind:checked={edgeLabels} />{$i18n.t('Link names')}</label>
						<span>{$i18n.t('Click to open, click again to close · dashed box = more / another page')}</span>
					{/if}
				</div>
			</div>

			<aside
				class="min-w-0 self-start overflow-y-auto rounded-2xl border border-base-100 p-3 dark:border-base-800 lg:sticky lg:top-0"
				style="max-height: {canvasHeight + 40}px"
			>
				<SidePanel {vid} target={panel} currentPageId={mode === 'page' ? (pv?.pageId ?? null) : null} {actions} />
			</aside>
		</div>
	{/if}
</div>
