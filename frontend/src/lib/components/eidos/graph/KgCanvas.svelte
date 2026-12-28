<script lang="ts">
	// Cytoscape canvas: port of Eidos/ui/kgcanvas/frontend/index.html (styles, placement of new nodes around the
	// expanded node, locked-old-nodes cose settle, tooltips, events). The parent owns the state; this component
	// diffs `elements` into cytoscape and reports user actions through `onEvent`.
	import { onDestroy, onMount, untrack } from 'svelte';
	import cytoscape from 'cytoscape';
	import { STYLE, TIER_STYLE, type Elements } from './kg';

	type Action = 'select' | 'expand' | 'remove' | 'edge';
	type Viewport = { zoom: number; pan: { x: number; y: number } } | null;

	let {
		elements,
		focus = null,
		selected = null,
		showLabels = false,
		relayout = 0,
		positions = {},
		viewport = null,
		height = 640,
		token = '',
		onEvent,
		onPersist
	}: {
		elements: Elements;
		focus?: string | null;
		selected?: string | null;
		showLabels?: boolean;
		relayout?: number;
		positions?: Record<string, { x: number; y: number }>;
		viewport?: Viewport;
		height?: number;
		/** passed back to onPersist as it was when this canvas was created */
		token?: string;
		onEvent: (action: Action, id: string) => void;
		onPersist?: (
			token: string,
			positions: Record<string, { x: number; y: number }>,
			viewport: Viewport
		) => void;
	} = $props();

	const mountToken = untrack(() => token);

	let wrapEl = $state<HTMLDivElement>();
	let cyEl: HTMLDivElement;
	let cy: cytoscape.Core | null = null;
	let tapTimer: ReturnType<typeof setTimeout> | null = null;
	let lastStyleKey = '';
	let lastRelayout: number | null = null;
	let restored = false;
	let isDark = $state(false);
	let observer: MutationObserver | null = null;

	let tip = $state<{ x: number; y: number; title: string; sub: string } | null>(null);

	const PRIMARY = '#3cc9b5';

	const themeColors = () => {
		const bg = wrapEl ? getComputedStyle(wrapEl).backgroundColor : '';
		return {
			text: isDark ? '#e6e9ec' : '#1f2937',
			bg: bg && bg !== 'rgba(0, 0, 0, 0)' ? bg : isDark ? '#171717' : '#f9fafb'
		};
	};

	const styleJson = (labels: boolean): unknown[] => {
		const { text, bg } = themeColors();
		const s: unknown[] = [
			{
				selector: 'node',
				style: {
					label: 'data(name)',
					color: text,
					'font-size': 10,
					'text-valign': 'bottom',
					'text-halign': 'center',
					'text-margin-y': 4,
					'text-wrap': 'ellipsis',
					'text-max-width': 150,
					width: 26,
					height: 26,
					'background-color': '#64748b',
					'border-width': 1,
					'border-color': isDark ? 'rgba(255,255,255,.25)' : 'rgba(0,0,0,.2)',
					'text-outline-width': 2,
					'text-outline-color': bg
				}
			},
			{
				selector: 'edge',
				style: {
					width: 1.4,
					'curve-style': 'bezier',
					'target-arrow-shape': 'triangle',
					'arrow-scale': 0.8,
					'line-color': '#94a3b8',
					'target-arrow-color': '#94a3b8',
					opacity: 0.85,
					label: labels ? 'data(name)' : '',
					'font-size': 8,
					color: text,
					'text-rotation': 'autorotate',
					'text-outline-width': 2,
					'text-outline-color': bg,
					'text-opacity': 0.8
				}
			},
			{
				selector: 'node:selected',
				style: { 'border-width': 4, 'border-color': PRIMARY, width: 34, height: 34 }
			},
			{
				selector: 'edge.hl',
				style: { width: 2.6, opacity: 1, 'z-index': 9, label: 'data(name)', 'font-size': 9 }
			},
			{ selector: 'node.fresh', style: { 'border-width': 3, 'border-color': '#facc15' } },
			{
				selector: 'edge:selected',
				style: { width: 3.2, 'line-color': PRIMARY, 'target-arrow-color': PRIMARY }
			}
		];
		for (const [g, st] of Object.entries(STYLE)) {
			s.push({
				selector: `node[group = "${g}"]`,
				style: {
					'background-color': st.color,
					shape: st.shape || 'ellipse',
					width: st.size || 26,
					height: st.size || 26
				}
			});
		}
		s.push({
			selector: 'node[group = "More"]',
			style: {
				'border-style': 'dashed',
				'border-width': 2,
				'border-color': '#94a3b8',
				'font-style': 'italic',
				'background-color': isDark ? '#1f2937' : '#cbd5e1'
			}
		});
		for (const [t, st] of Object.entries(TIER_STYLE)) {
			s.push({
				selector: `edge[tier = "${t}"]`,
				style: {
					'line-color': st.color,
					'target-arrow-color': st.color,
					'line-style': st.line || 'solid'
				}
			});
		}
		return s;
	};

	const send = (action: Action, id: string) => onEvent(action, id);

	const doRelayout = (animate: boolean) => {
		if (!cy || !cy.nodes().length) return;
		const roots = cy.nodes('[group = "Pack"]');
		const opts = roots.length
			? {
					name: 'breadthfirst',
					directed: false,
					roots,
					spacingFactor: 1.1,
					padding: 40,
					animate,
					animationDuration: 450
				}
			: {
					name: 'cose',
					padding: 40,
					animate,
					animationDuration: 450,
					nodeRepulsion: 9000,
					idealEdgeLength: 90
				};
		cy.layout(opts as unknown as cytoscape.LayoutOptions).run();
	};

	// place new nodes on a ring/arc around their anchor, facing away from the rest of the graph
	const placeAround = (anchor: cytoscape.NodeSingular, fresh: cytoscape.NodeCollection) => {
		if (!cy) return;
		const a = anchor.position();
		const others = cy.nodes().not(fresh).not(anchor);
		let base = 0;
		if (others.length) {
			const bb = others.boundingBox({});
			base = Math.atan2(a.y - (bb.y1 + bb.y2) / 2, a.x - (bb.x1 + bb.x2) / 2);
		}
		const n = fresh.length;
		const perRing = 18;
		fresh.forEach((node, i) => {
			const ring = Math.floor(i / perRing);
			const k = i % perRing;
			const m = Math.min(perRing, n - ring * perRing);
			const spread =
				m <= 1 ? 0 : m <= 6 ? Math.PI * 0.9 : Math.min(2 * Math.PI * (1 - 1 / m), Math.PI * 1.9);
			const ang = base - spread / 2 + (m <= 1 ? 0 : (spread * k) / (m - 1));
			const r = 110 + ring * 75 + Math.min(n, perRing) * 4;
			node.position({ x: a.x + r * Math.cos(ang), y: a.y + r * Math.sin(ang) });
		});
	};

	const sync = (
		el: Elements,
		focusId: string | null,
		sel: string | null,
		labels: boolean,
		relayoutTick: number,
		dark: boolean
	) => {
		if (!cy) return;
		const sk = JSON.stringify([labels, dark]);
		if (sk !== lastStyleKey) {
			cy.style(styleJson(labels) as unknown as cytoscape.StylesheetJson);
			lastStyleKey = sk;
		}

		const want = new Set<string>([
			...el.nodes.map((n) => n.data.id),
			...el.edges.map((e) => e.data.id)
		]);
		const firstPaint = cy.nodes().length === 0;
		cy.elements()
			.filter((x) => !want.has(x.id()))
			.remove();
		const before = new Set(cy.nodes().map((n) => n.id()));
		const addN = el.nodes.filter((n) => !cy!.getElementById(n.data.id).length);
		const addE = el.edges.filter((e) => !cy!.getElementById(e.data.id).length);
		el.nodes.forEach((n) => {
			const x = cy!.getElementById(n.data.id);
			if (x.length) x.data(n.data);
		});
		cy.nodes().removeClass('fresh');

		// restore saved positions once (navigating back to the graph page)
		const restoring =
			firstPaint &&
			!restored &&
			addN.length > 0 &&
			addN.every((n) => positions && positions[n.data.id]);
		restored = true;

		const fresh = cy.add(
			addN.map((n) => ({
				group: 'nodes' as const,
				data: n.data,
				...(restoring ? { position: { ...positions[n.data.id] } } : {})
			}))
		);
		cy.add(
			addE
				.filter((e) => want.has(e.data.source) && want.has(e.data.target))
				.map((e) => ({ group: 'edges' as const, data: e.data }))
		);

		if (restoring) {
			if (viewport) cy.viewport({ zoom: viewport.zoom, pan: viewport.pan });
			else cy.fit(undefined, 40);
		} else if (firstPaint || (relayoutTick !== lastRelayout && lastRelayout !== null)) {
			doRelayout(!firstPaint);
			if (firstPaint) cy.fit(undefined, 40);
		} else if (fresh.length) {
			// a brand-new focus (search hit added to the canvas) gets free space to the right of what is there
			let rest = fresh;
			if (focusId && !before.has(focusId) && fresh.getElementById(focusId).length) {
				const f = fresh.getElementById(focusId);
				const old = cy.nodes().not(fresh);
				if (old.length) {
					const bb = old.boundingBox({});
					f.position({ x: bb.x2 + 260, y: (bb.y1 + bb.y2) / 2 });
				} else f.position({ x: 0, y: 0 });
				before.add(focusId);
				rest = fresh.not(f);
			}
			// anchor: the node that was expanded, else an existing neighbour of each new node, else the centre
			const focusNode = focusId && before.has(focusId) ? cy.getElementById(focusId) : null;
			const groups = new Map<
				string,
				{ anchor: cytoscape.NodeSingular | null; nodes: cytoscape.NodeCollection }
			>();
			rest.forEach((nd) => {
				let anchor: cytoscape.NodeSingular | null = focusNode as cytoscape.NodeSingular | null;
				if (!anchor) {
					const nb = nd.neighborhood('node').filter((x) => before.has(x.id()));
					anchor = nb.length ? (nb[0] as cytoscape.NodeSingular) : null;
				}
				const key = anchor ? anchor.id() : '_';
				if (!groups.has(key)) groups.set(key, { anchor, nodes: cy!.collection() });
				const g = groups.get(key)!;
				g.nodes = g.nodes.union(nd);
			});
			for (const g of groups.values()) {
				if (g.anchor) placeAround(g.anchor, g.nodes);
				else
					g.nodes
						.layout({
							name: 'grid',
							boundingBox: cy.extent(),
							animate: false
						} as unknown as cytoscape.LayoutOptions)
						.run();
			}
			// settle only the new nodes: existing nodes are locked, so the rest of the canvas does not move
			const old = cy.nodes().not(fresh);
			old.lock();
			cy.layout({
				name: 'cose',
				randomize: false,
				animate: false,
				fit: false,
				nodeRepulsion: 7000,
				idealEdgeLength: 85,
				numIter: 500,
				nodeOverlap: 12,
				componentSpacing: 60
			} as unknown as cytoscape.LayoutOptions).run();
			old.unlock();
			fresh.addClass('fresh');
			const view = focusNode ? focusNode.union(fresh) : fresh;
			const c = cy;
			c.animate({
				fit: { eles: view.union(view.neighborhood('node')), padding: 60 },
				duration: 380,
				complete: () => {
					if (c.zoom() > 1.6)
						c.animate({ zoom: 1.6, center: { eles: view }, duration: 150 } as never);
				}
			} as never);
		}
		lastRelayout = relayoutTick;

		// selection mirrors the parent state
		cy.$(':selected').forEach((x) => {
			if (x.id() !== sel) x.unselect();
		});
		if (sel) {
			const x = cy.getElementById(sel);
			if (x.length && !x.selected()) x.select();
		}
	};

	const fit = () =>
		cy?.animate({ fit: { eles: cy.elements(), padding: 40 }, duration: 350 } as never);
	const zoomBy = (f: number) => {
		if (!cy) return;
		const z = cy.zoom() * f;
		cy.animate({
			zoom: { level: z, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } },
			duration: 200
		} as never);
	};

	const removeSelected = () => {
		if (!cy) return;
		const sel = cy.$('node:selected');
		if (sel.length) {
			const id = sel[0].id();
			sel.remove();
			send('remove', id);
		}
	};

	onMount(() => {
		isDark = document.documentElement.classList.contains('dark');
		observer = new MutationObserver(() => {
			isDark = document.documentElement.classList.contains('dark');
		});
		observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

		// focusable so Delete / Backspace removes the selected node (attached here, not as markup attributes)
		const onKey = (e: KeyboardEvent) => {
			if (e.key === 'Delete' || e.key === 'Backspace') {
				e.preventDefault();
				removeSelected();
			}
		};
		if (wrapEl) {
			wrapEl.tabIndex = 0;
			wrapEl.addEventListener('keydown', onKey);
		}

		cy = cytoscape({
			container: cyEl,
			elements: [],
			wheelSensitivity: 0.25,
			minZoom: 0.08,
			maxZoom: 3,
			boxSelectionEnabled: false
		});
		cy.on('tap', 'node', (e) => {
			const id = e.target.id();
			wrapEl?.focus({ preventScroll: true });
			if (tapTimer) clearTimeout(tapTimer);
			tapTimer = setTimeout(() => send('select', id), 260); // a double-click cancels the single click
		});
		cy.on('dbltap', 'node', (e) => {
			if (tapTimer) clearTimeout(tapTimer);
			send('expand', e.target.id());
		});
		cy.on('tap', 'edge', (e) => {
			wrapEl?.focus({ preventScroll: true });
			send('edge', e.target.id());
		});
		cy.on('cxttap', 'node', (e) => {
			const id = e.target.id();
			e.target.remove();
			tip = null;
			send('remove', id);
		});
		cy.on('select', 'node', (e) => {
			cy!.edges().removeClass('hl');
			e.target.connectedEdges().addClass('hl');
		});
		cy.on('unselect', 'node', (e) => {
			e.target.connectedEdges().removeClass('hl');
		});
		cy.on('mouseover', 'node', (e) => {
			const d = e.target.data();
			const p = e.renderedPosition || { x: 0, y: 0 };
			tip = {
				x: p.x,
				y: p.y,
				title: String(d.full || d.name || ''),
				sub: [d.group, d.detail, d.page ? `page ${d.page}` : null].filter(Boolean).join(' · ')
			};
		});
		cy.on('mousemove', (e) => {
			if (!tip) return;
			const p = e.renderedPosition || { x: 0, y: 0 };
			tip = { ...tip, x: p.x, y: p.y };
		});
		cy.on('mouseout', 'node', () => {
			tip = null;
		});
		lastRelayout = relayout;
	});

	$effect(() => {
		// track every input, then diff into cytoscape
		const args = [elements, focus, selected, showLabels, relayout, isDark] as const;
		untrack(() => {
			try {
				sync(...args);
			} catch (err) {
				console.error('kg canvas', err);
			}
		});
	});

	onDestroy(() => {
		if (tapTimer) clearTimeout(tapTimer);
		observer?.disconnect();
		if (cy) {
			const pos: Record<string, { x: number; y: number }> = {};
			cy.nodes().forEach((n) => {
				const p = n.position();
				pos[n.id()] = { x: p.x, y: p.y };
			});
			onPersist?.(mountToken, pos, { zoom: cy.zoom(), pan: { ...cy.pan() } });
			cy.destroy();
			cy = null;
		}
	});
</script>

<div
	bind:this={wrapEl}
	class="relative w-full overflow-hidden rounded-2xl border border-base-100 dark:border-base-800 bg-base-50 dark:bg-base-950 outline-none"
	style="height: {height}px"
	role="application"
	aria-label="Knowledge graph canvas"
>
	<!-- inline style on purpose: cytoscape adds `.__________cytoscape_container { position: relative }`, which would
	     beat a class and collapse this box to 0 px height -->
	<div bind:this={cyEl} style="position: absolute; inset: 0; width: 100%; height: 100%"></div>

	<div class="absolute top-2 right-2 z-10 flex gap-1">
		<button
			class="px-2.5 py-1 text-xs rounded-lg border border-base-200 dark:border-base-700 bg-base-0/90 dark:bg-base-900/90 hover:border-teal-500 transition"
			title="Fit everything into view"
			onclick={fit}>Fit</button
		>
		<button
			class="px-2.5 py-1 text-xs rounded-lg border border-base-200 dark:border-base-700 bg-base-0/90 dark:bg-base-900/90 hover:border-teal-500 transition"
			title="Re-arrange the whole canvas"
			onclick={() => doRelayout(true)}>Re-arrange</button
		>
		<button
			class="px-2.5 py-1 text-xs rounded-lg border border-base-200 dark:border-base-700 bg-base-0/90 dark:bg-base-900/90 hover:border-teal-500 transition"
			title="Zoom in"
			aria-label="Zoom in"
			onclick={() => zoomBy(1.25)}>+</button
		>
		<button
			class="px-2.5 py-1 text-xs rounded-lg border border-base-200 dark:border-base-700 bg-base-0/90 dark:bg-base-900/90 hover:border-teal-500 transition"
			title="Zoom out"
			aria-label="Zoom out"
			onclick={() => zoomBy(1 / 1.25)}>−</button
		>
	</div>

	{#if tip}
		<div
			class="pointer-events-none absolute z-20 max-w-[340px] rounded-lg border border-teal-500/60 bg-base-0/95 dark:bg-base-950/95 px-2 py-1 text-xs shadow-lg"
			style="left: {Math.max(
				0,
				Math.min(tip.x + 14, (wrapEl?.clientWidth ?? 600) - 300)
			)}px; top: {tip.y + 14}px"
		>
			<div class="font-medium">{tip.title}</div>
			{#if tip.sub}<div class="text-[11px] opacity-70">{tip.sub}</div>{/if}
		</div>
	{/if}

	<div class="pointer-events-none absolute left-2.5 bottom-2 z-10 text-[11px] opacity-60">
		click = details · double-click = expand · right-click = remove · drag to move
	</div>
</div>
