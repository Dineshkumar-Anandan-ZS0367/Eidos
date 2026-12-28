<script lang="ts">
	// Dropdown menu: a trigger plus a floating panel. The panel is moved to <body> (portal) and positioned with
	// position: fixed - an ancestor with a transform (e.g. a vertically centred "…" button) would otherwise
	// become its containing block, offsetting it and letting the sidebar's scroll area clip it.
	// <Menu>{#snippet trigger(toggle, open)}…{/snippet}{#snippet children(close)}<MenuItem …/>{/snippet}</Menu>
	import { tick, type Snippet } from 'svelte';

	let {
		// no fallback value, so bind:open={map[key]} works while the key is still undefined
		open = $bindable(),
		align = 'end',
		width = 'w-56',
		trigger,
		children
	}: {
		open?: boolean | undefined;
		align?: 'start' | 'end';
		width?: string;
		trigger: Snippet<[(e?: Event) => void, boolean]>;
		children: Snippet<[() => void]>;
	} = $props();

	let anchor = $state<HTMLSpanElement>();
	let panel = $state<HTMLDivElement>();
	let pos = $state({ top: -9999, left: -9999 });

	const place = async () => {
		await tick();
		if (!anchor || !panel) return;
		const r = anchor.getBoundingClientRect();
		const pw = panel.offsetWidth;
		const ph = panel.offsetHeight;
		let left = align === 'end' ? r.right - pw : r.left;
		left = Math.max(8, Math.min(left, window.innerWidth - pw - 8));
		let top = r.bottom + 4;
		if (top + ph > window.innerHeight - 8) top = Math.max(8, r.top - ph - 4);
		pos = { top, left };
	};

	$effect(() => {
		if (!open) return;
		place();
		const onScroll = (e: Event) => {
			if (panel && e.target instanceof Node && panel.contains(e.target)) return;
			open = false;
		};
		document.addEventListener('scroll', onScroll, true);
		return () => document.removeEventListener('scroll', onScroll, true);
	});

	/** Svelte action: render this node directly under <body>. */
	const portal = (node: HTMLElement) => {
		document.body.appendChild(node);
		return { destroy: () => node.remove() };
	};

	const toggle = (e?: Event) => {
		e?.preventDefault();
		e?.stopPropagation();
		open = !open;
	};
	const close = () => (open = false);
</script>

<svelte:window
	onpointerdown={(e) => {
		if (!open) return;
		const t = e.target as Node;
		if (panel?.contains(t) || anchor?.contains(t)) return;
		open = false;
	}}
	onkeydown={(e) => {
		if (open && e.key === 'Escape') {
			e.stopPropagation();
			open = false;
		}
	}}
	onresize={() => open && place()}
/>

<span bind:this={anchor} class="inline-flex">{@render trigger(toggle, !!open)}</span>

{#if open}
	<div
		use:portal
		bind:this={panel}
		class="pop-in fixed z-[120] {width} rounded-2xl border border-base-200 bg-base-0 p-1.5 text-sm shadow-lg shadow-black/5 dark:border-base-750 dark:bg-base-800 dark:shadow-black/40"
		style="top: {pos.top}px; left: {pos.left}px"
		role="menu"
	>
		{@render children(close)}
	</div>
{/if}
