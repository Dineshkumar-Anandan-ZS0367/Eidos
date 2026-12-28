<script lang="ts" module>
	import cytoscape from 'cytoscape';
	import dagre from 'cytoscape-dagre';

	let registered = false;
	const ensureDagre = () => {
		if (registered) return;
		try {
			cytoscape.use(dagre);
		} catch {
			/* already registered (hot reload) */
		}
		registered = true;
	};
</script>

<script lang="ts">
	// Hierarchical canvas for the classified graph (document map and page focus): rounded labelled boxes laid out
	// top-down with dagre over the tree edges only; link edges are curved overlays that do not move the layout.
	// The parent owns the model and passes plain elements; this component diffs them into cytoscape.
	import { onDestroy, onMount, untrack } from 'svelte';
	import type { CElements, CNode } from './classified';

	type Viewport = { zoom: number; pan: { x: number; y: number } };

	let {
		elements,
		selected = null,
		fit = null,
		edgeLabels = false,
		height = 640,
		viewport = null,
		onTap,
		onDblTap,
		onEdgeTap,
		onBackground,
		onViewport
	}: {
		elements: CElements;
		selected?: string | null;
		/** fit the view to these ids (animated) after the next layout; bump `tick` to re-run */
		fit?: { ids: string[]; tick: number } | null;
		edgeLabels?: boolean;
		height?: number;
		viewport?: Viewport | null;
		onTap: (id: string) => void;
		onDblTap?: (id: string) => void;
		onEdgeTap?: (id: string) => void;
		onBackground?: () => void;
		onViewport?: (v: Viewport) => void;
	} = $props();

	let wrapEl = $state<HTMLDivElement>();
	let cyEl: HTMLDivElement;
	let cy: cytoscape.Core | null = null;
	let isDark = $state(false);
	let observer: MutationObserver | null = null;
	let tapTimer: ReturnType<typeof setTimeout> | null = null;
	let lastSig = '';
	let lastStyle = '';
	let lastFitTick = -1;
	let firstPaint = true;
	let tip = $state<{ x: number; y: number; text: string } | null>(null);

	const PRIMARY = '#14b8a6';
	const FONT = 'Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif';
	const FS = 11;
	const LH = 1.4;

	// ------------------------------------------------------------------------------------------ colours
	const hex = (h: string): [number, number, number] => {
		const s = h.replace('#', '');
		const f = s.length === 3 ? s.split('').map((c) => c + c).join('') : s;
		return [0, 2, 4].map((i) => parseInt(f.slice(i, i + 2), 16) || 0) as [number, number, number];
	};
	const mix = (a: string, b: string, t: number) => {
		const x = hex(a);
		const y = hex(b);
		return `rgb(${x.map((v, i) => Math.round(v * t + y[i] * (1 - t))).join(',')})`;
	};
	const theme = () =>
		isDark
			? { bg: '#141416', surface: '#1f1f23', text: '#e5e7eb', muted: '#9ca3af', line: '#3f3f46' }
			: { bg: '#f8fafc', surface: '#ffffff', text: '#1f2937', muted: '#6b7280', line: '#cbd5e1' };

	const has = (n: CNode, c: string) => (' ' + n.cls + ' ').includes(' ' + c + ' ');

	const paint = (n: CNode) => {
		const t = theme();
		const c = n.color;
		if (has(n, 'root')) return { fill: c, fg: '#ffffff', bd: mix(c, '#000000', 0.75) };
		if (has(n, 'category')) return { fill: c, fg: '#ffffff', bd: mix(c, '#000000', 0.8) };
		if (has(n, 'lvl-section') || has(n, 'lvl-pack'))
			return { fill: c, fg: '#ffffff', bd: n.ring ?? mix(c, '#000000', 0.8) };
		if (has(n, 'toc') || has(n, 'group'))
			return { fill: mix(c, t.surface, isDark ? 0.24 : 0.14), fg: t.text, bd: n.ring ?? c };
		if (has(n, 'more')) return { fill: t.bg, fg: t.muted, bd: mix(c, t.bg, 0.7) };
		if (has(n, 'outside')) return { fill: mix(c, t.surface, 0.1), fg: t.text, bd: c };
		if (has(n, 'page')) return { fill: t.surface, fg: t.text, bd: n.ring ?? c };
		return { fill: t.surface, fg: t.text, bd: mix(c, t.surface, 0.75) };
	};

	// ------------------------------------------------------------------------------------------ label sizing
	let measureCtx: CanvasRenderingContext2D | null = null;
	const measure = (label: string, bold: boolean, fs: number) => {
		if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
		const lines = label.split('\n');
		let w = 0;
		lines.forEach((ln, i) => {
			if (!measureCtx) {
				w = Math.max(w, ln.length * fs * 0.6);
				return;
			}
			measureCtx.font = `${bold && i === 0 ? 600 : 400} ${fs}px ${FONT}`;
			w = Math.max(w, measureCtx.measureText(ln).width);
		});
		return { w, h: lines.length * fs * LH };
	};
	const dims = (n: CNode) => {
		const fs = has(n, 'root') ? 13 : has(n, 'category') || has(n, 'lvl-section') ? 12 : FS;
		const bold = has(n, 'root') || has(n, 'category') || has(n, 'group') || has(n, 'toc');
		const { w, h } = measure(n.label, bold, fs);
		const px = has(n, 'root') ? 18 : 12;
		const py = has(n, 'root') ? 12 : 8;
		return { w: Math.max(56, Math.ceil(w) + px * 2), h: Math.ceil(h) + py * 2, fs };
	};

	const nodeData = (n: CNode) => ({ ...n, ...paint(n), ...dims(n) });

	// ------------------------------------------------------------------------------------------ style
	const styleJson = (labels: boolean): unknown[] => {
		const t = theme();
		return [
			{
				selector: 'node',
				style: {
					shape: 'round-rectangle',
					'corner-radius': 9,
					width: 'data(w)',
					height: 'data(h)',
					label: 'data(label)',
					'font-family': FONT,
					'font-size': 'data(fs)',
					'line-height': LH,
					'text-wrap': 'wrap',
					'text-max-width': 1000,
					'text-valign': 'center',
					'text-halign': 'center',
					color: 'data(fg)',
					'background-color': 'data(fill)',
					'border-width': 1.5,
					'border-color': 'data(bd)',
					'transition-property': 'background-color, border-color, opacity',
					'transition-duration': 200
				}
			},
			{ selector: 'node.root', style: { 'font-weight': 700, 'border-width': 2 } },
			{ selector: 'node.category, node.lvl-section, node.lvl-pack', style: { 'font-weight': 600 } },
			{ selector: 'node.group, node.toc', style: { 'border-width': 1.5 } },
			{ selector: 'node.collapsed', style: { 'border-width': 2.5 } },
			{ selector: 'node.more', style: { 'border-style': 'dashed', 'font-style': 'italic' } },
			{ selector: 'node.outside', style: { 'border-style': 'dashed', 'border-width': 2 } },
			{ selector: 'node.warn', style: { 'border-color': '#ef4444', 'border-width': 2 } },
			{ selector: 'node.review', style: { 'border-width': 2.5 } },
			{
				selector: 'node:selected',
				style: {
					'underlay-color': PRIMARY,
					'underlay-padding': 6,
					'underlay-opacity': 0.35,
					'underlay-shape': 'round-rectangle',
					'border-color': PRIMARY,
					'border-width': 2.5
				}
			},
			{ selector: 'node.dim', style: { opacity: 0.28 } },
			{ selector: 'node.flash', style: { 'underlay-color': '#facc15', 'underlay-opacity': 0.5, 'underlay-padding': 9 } },
			{
				selector: 'edge',
				style: {
					width: 1.3,
					'line-color': t.line,
					'target-arrow-color': t.line,
					'curve-style': 'taxi',
					'taxi-direction': 'downward',
					'taxi-turn': 22,
					'taxi-turn-min-distance': 6,
					'target-arrow-shape': 'none',
					opacity: 0.95,
					'font-family': FONT,
					'font-size': 9,
					color: t.text,
					'text-background-color': t.bg,
					'text-background-opacity': 0.85,
					'text-background-padding': 2,
					'text-rotation': 'autorotate'
				}
			},
			{
				selector: 'edge.link, edge.outlink',
				style: {
					'curve-style': 'unbundled-bezier',
					'control-point-distances': 70,
					'control-point-weights': 0.5,
					width: 1.6,
					'line-color': 'data(color)',
					'target-arrow-color': 'data(color)',
					'target-arrow-shape': 'triangle',
					'arrow-scale': 0.8,
					opacity: 0.7,
					label: labels ? 'data(label)' : '',
					'z-index': 5
				}
			},
			{ selector: 'edge.outlink', style: { 'curve-style': 'bezier' } },
			{
				// incoming link from another page, drawn tree-node -> stub for the layout: arrow at the tree node
				selector: 'edge.incoming',
				style: {
					'target-arrow-shape': 'none',
					'source-arrow-shape': 'triangle',
					'source-arrow-color': 'data(color)'
				}
			},
			{ selector: 'edge.agg', style: { width: 2.6 } },
			{ selector: 'edge.candidate', style: { opacity: 0.45 } },
			{ selector: 'edge.tier-INFERRED', style: { 'line-style': 'dashed' } },
			{ selector: 'edge.tier-AMBIGUOUS', style: { 'line-style': 'dotted', width: 2 } },
			{
				selector: 'edge.hl',
				style: { opacity: 1, width: 2.6, label: 'data(label)', 'z-index': 20 }
			},
			{ selector: 'edge.dim', style: { opacity: 0.12 } },
			{
				selector: 'edge:selected',
				style: { width: 3.2, 'line-color': PRIMARY, 'target-arrow-color': PRIMARY, label: 'data(label)', opacity: 1 }
			}
		];
	};

	// ------------------------------------------------------------------------------------------ layout
	const LAYOUT = {
		name: 'dagre',
		rankDir: 'TB',
		nodeSep: 26,
		rankSep: 64,
		edgeSep: 14,
		ranker: 'network-simplex',
		padding: 40
	};

	const runLayout = (animate: boolean, after: () => void) => {
		if (!cy) return;
		const eles = cy.elements().filter((e) => e.isNode() || !!e.data('layout'));
		const l = eles.layout({
			...LAYOUT,
			fit: false,
			animate,
			animationDuration: 420,
			animationEasing: 'ease-in-out-cubic'
		} as unknown as cytoscape.LayoutOptions);
		l.one('layoutstop', after);
		l.run();
	};

	const fitTo = (ids: string[] | null, animate = true) => {
		if (!cy || !cy.nodes().length) return;
		let eles = cy.collection();
		if (ids && ids.length) for (const id of ids) eles = eles.union(cy.getElementById(id));
		if (!eles.length) eles = cy.elements();
		const c = cy;
		// keep labels readable: never zoom in past 1.35 nor out below 0.6 when fitting
		const cap = () => {
			if (c.zoom() > 1.35) c.animate({ zoom: 1.35, center: { eles } } as never, { duration: 160 } as never);
			else if (c.zoom() < 0.6) c.animate({ zoom: 0.6, center: { eles } } as never, { duration: 160 } as never);
		};
		if (!animate) {
			c.fit(eles, 50);
			if (c.zoom() > 1.35 || c.zoom() < 0.6) {
				c.zoom(Math.min(1.35, Math.max(0.6, c.zoom())));
				c.center(eles);
			}
			return;
		}
		c.animate({ fit: { eles, padding: 60 } } as never, { duration: 380, easing: 'ease-in-out-cubic', complete: cap } as never);
	};

	// ------------------------------------------------------------------------------------------ sync
	const sync = (el: CElements, sel: string | null, f: typeof fit, labels: boolean, dark: boolean) => {
		if (!cy) return;
		const sk = `${labels}|${dark}`;
		const themeChanged = sk !== lastStyle;
		if (themeChanged) {
			cy.style(styleJson(labels) as unknown as cytoscape.StylesheetJson);
			lastStyle = sk;
		}
		const want = new Set<string>([...el.nodes.map((n) => n.id), ...el.edges.map((e) => e.id)]);
		cy.batch(() => {
			cy!.elements()
				.filter((x) => !want.has(x.id()))
				.remove();
			const born: string[] = [];
			for (const n of el.nodes) {
				const x = cy!.getElementById(n.id);
				const d = nodeData(n);
				if (x.length) {
					x.data(d);
					x.classes(n.cls);
				} else {
					born.push(n.id);
					// new children start at their parent's position, so the layout animation grows them out of it
					const parentEdge = el.edges.find((e) => e.target === n.id && e.layout);
					const p = parentEdge ? cy!.getElementById(parentEdge.source) : null;
					cy!.add({
						group: 'nodes',
						data: d,
						classes: n.cls,
						position: p && p.length ? { ...p.position() } : { x: 0, y: 0 }
					});
				}
			}
			for (const e of el.edges) {
				const x = cy!.getElementById(e.id);
				const d = { ...e, layout: e.layout ? 1 : 0 };
				if (x.length) {
					x.data(d);
					x.classes(e.cls);
				} else if (cy!.getElementById(e.source).length && cy!.getElementById(e.target).length) {
					cy!.add({ group: 'edges', data: d, classes: e.cls });
				}
			}
		});

		const sig =
			el.nodes.map((n) => `${n.id}:${n.label.length}`).join('|') +
			'#' +
			el.edges
				.filter((e) => e.layout)
				.map((e) => e.id)
				.join('|');
		const structural = sig !== lastSig;
		lastSig = sig;

		// selection mirrors the parent
		cy.$(':selected').forEach((x) => {
			if (x.id() !== sel) x.unselect();
		});
		if (sel) {
			const x = cy.getElementById(sel);
			if (x.length && !x.selected()) x.select();
		}

		const wantFit = f && f.tick !== lastFitTick;
		if (f) lastFitTick = f.tick;
		if (structural) {
			const first = firstPaint;
			firstPaint = false;
			if (first && viewport) {
				runLayout(false, () => cy?.viewport({ zoom: viewport!.zoom, pan: viewport!.pan }));
			} else
				runLayout(!first, () => {
					if (first) fitTo(wantFit ? f!.ids : null, false);
					else if (wantFit) fitTo(f!.ids);
				});
		} else if (wantFit) fitTo(f!.ids);
	};

	// ------------------------------------------------------------------------------------------ controls
	const zoomBy = (k: number) => {
		if (!cy) return;
		cy.animate(
			{ zoom: { level: cy.zoom() * k, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } } } as never,
			{ duration: 180 } as never
		);
	};

	const highlight = (node: cytoscape.NodeSingular | null) => {
		if (!cy) return;
		cy.elements().removeClass('hl dim');
		if (!node) return;
		node.connectedEdges('.link, .outlink').addClass('hl');
	};

	onMount(() => {
		ensureDagre();
		isDark = document.documentElement.classList.contains('dark');
		observer = new MutationObserver(() => {
			isDark = document.documentElement.classList.contains('dark');
		});
		observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

		cy = cytoscape({
			container: cyEl,
			elements: [],
			wheelSensitivity: 0.25,
			minZoom: 0.05,
			maxZoom: 2.5,
			boxSelectionEnabled: false,
			autoungrabify: false
		});
		cy.on('tap', 'node', (e) => {
			const id = e.target.id();
			if (tapTimer) clearTimeout(tapTimer);
			if (!onDblTap) {
				onTap(id);
				return;
			}
			tapTimer = setTimeout(() => onTap(id), 220);
		});
		cy.on('dbltap', 'node', (e) => {
			if (tapTimer) clearTimeout(tapTimer);
			onDblTap?.(e.target.id());
		});
		cy.on('tap', 'edge', (e) => onEdgeTap?.(e.target.id()));
		cy.on('tap', (e) => {
			if (e.target === cy) onBackground?.();
		});
		cy.on('mouseover', 'node', (e) => {
			highlight(e.target);
			const p = e.renderedPosition ?? { x: 0, y: 0 };
			const full = String(e.target.data('full') ?? '');
			tip = full ? { x: p.x, y: p.y, text: full } : null;
		});
		cy.on('mousemove', (e) => {
			if (!tip) return;
			const p = e.renderedPosition ?? { x: 0, y: 0 };
			tip = { ...tip, x: p.x, y: p.y };
		});
		cy.on('mouseout', 'node', () => {
			highlight(cy?.$('node:selected')[0] ?? null);
			tip = null;
		});
		cy.on('select', 'node', (e) => highlight(e.target));
		cy.on('viewport', () => {
			if (cy) onViewport?.({ zoom: cy.zoom(), pan: { ...cy.pan() } });
		});
	});

	$effect(() => {
		const args = [elements, selected, fit, edgeLabels, isDark] as const;
		untrack(() => {
			try {
				sync(...args);
			} catch (err) {
				console.error('classified canvas', err);
			}
		});
	});

	onDestroy(() => {
		if (tapTimer) clearTimeout(tapTimer);
		observer?.disconnect();
		cy?.destroy();
		cy = null;
	});

	export const fitAll = () => fitTo(null);
</script>

<div
	bind:this={wrapEl}
	class="relative w-full overflow-hidden rounded-2xl border border-base-100 bg-base-50 outline-none dark:border-base-800 dark:bg-base-950"
	style="height: {height}px"
	role="application"
	aria-label="Classified graph canvas"
>
	<!-- inline style on purpose: cytoscape adds `.__________cytoscape_container { position: relative }`, which would
	     beat a class and collapse this box to 0 px height -->
	<div bind:this={cyEl} style="position: absolute; inset: 0; width: 100%; height: 100%"></div>

	<div class="absolute top-2 right-2 z-10 flex gap-1">
		{#each [['Fit', 'Fit everything into view', () => fitTo(null)], ['+', 'Zoom in', () => zoomBy(1.25)], ['−', 'Zoom out', () => zoomBy(0.8)]] as [t, title, fn] (t)}
			<button
				class="rounded-lg border border-base-200 bg-base-0/90 px-2.5 py-1 text-xs transition hover:border-teal-500 dark:border-base-700 dark:bg-base-900/90"
				title={title as string}
				aria-label={title as string}
				onclick={fn as () => void}>{t}</button
			>
		{/each}
	</div>

	{#if tip}
		<div
			class="pointer-events-none absolute z-20 max-w-[360px] rounded-lg border border-teal-500/60 bg-base-0/95 px-2 py-1 text-xs shadow-lg dark:bg-base-950/95"
			style="left: {Math.max(0, Math.min(tip.x + 14, (wrapEl?.clientWidth ?? 600) - 320))}px; top: {tip.y + 16}px"
		>
			{tip.text}
		</div>
	{/if}
</div>
