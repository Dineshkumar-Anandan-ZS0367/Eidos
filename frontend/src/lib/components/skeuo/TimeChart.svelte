<script lang="ts">
	// Time series on a recessed instrument screen (inline SVG). mode "stack": stacked columns per bucket;
	// mode "line": one 2px line per series (never stacked, one y axis). Legend always shown for >= 2 series,
	// hover / keyboard (←/→ on the focused chart) shows a readout of the bucket, and "Show table" gives the
	// numbers as a table. Colours follow the series key (`colors`), never its rank.
	type Series = { key: string; values: number[] };

	let {
		buckets,
		series,
		mode = 'stack',
		label,
		colors = {},
		names = {},
		unit = '',
		format = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 1 }),
		height = 170,
		bucketKind = 'day'
	}: {
		buckets: string[];
		series: Series[];
		mode?: 'stack' | 'line';
		label: string;
		colors?: Record<string, string>;
		names?: Record<string, string>;
		unit?: string;
		format?: (v: number) => string;
		height?: number;
		bucketKind?: 'day' | 'hour';
	} = $props();

	const SLOTS = Array.from({ length: 8 }, (_, i) => `var(--sk-series-${i + 1})`);
	const colorOf = (k: string, i: number) => colors[k] ?? SLOTS[Math.min(i, SLOTS.length - 1)];
	const nameOf = (k: string) => names[k] ?? k.replace(/_/g, ' ');

	const W = 640;
	const PAD = { l: 40, r: 8, t: 10, b: 22 };
	const n = $derived(buckets.length);
	const totals = $derived(buckets.map((_, i) => series.reduce((a, s) => a + (s.values[i] ?? 0), 0)));
	const maxV = $derived(
		Math.max(
			1,
			mode === 'stack' ? Math.max(0, ...totals) : Math.max(0, ...series.flatMap((s) => s.values))
		)
	);
	const nice = (v: number) => {
		const p = 10 ** Math.floor(Math.log10(v));
		const m = v / p;
		return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
	};
	const top = $derived(nice(maxV));
	const ih = $derived(height - PAD.t - PAD.b);
	const iw = W - PAD.l - PAD.r;
	const bw = $derived(n ? iw / n : iw);
	const y = (v: number) => PAD.t + ih - (v / top) * ih;
	const x = (i: number) => PAD.l + i * bw;
	const grid = $derived([0, 0.25, 0.5, 0.75, 1].map((f) => f * top));
	const fmtBucket = (iso: string, long = false) => {
		const d = new Date(iso);
		return bucketKind === 'hour'
			? d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
			: d.toLocaleDateString(undefined, long ? { weekday: 'short', month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric' });
	};
	const labelEvery = $derived(Math.max(1, Math.ceil(n / 7)));
	const empty = $derived(!series.length || totals.every((t) => !t));

	let active = $state<number | null>(null);
	let showTable = $state(false);

	const linePath = (s: Series) =>
		s.values.map((v, i) => `${i ? 'L' : 'M'} ${x(i) + bw / 2} ${y(v ?? 0)}`).join(' ');

	const onMove = (e: PointerEvent) => {
		const svg = e.currentTarget as SVGSVGElement;
		const r = svg.getBoundingClientRect();
		const px = ((e.clientX - r.left) / r.width) * W;
		const i = Math.floor((px - PAD.l) / bw);
		active = i >= 0 && i < n ? i : null;
	};
	const onKey = (e: KeyboardEvent) => {
		if (!n) return;
		if (e.key === 'ArrowRight') active = Math.min(n - 1, (active ?? -1) + 1);
		else if (e.key === 'ArrowLeft') active = Math.max(0, (active ?? n) - 1);
		else if (e.key === 'Home') active = 0;
		else if (e.key === 'End') active = n - 1;
		else if (e.key === 'Escape') active = null;
		else return;
		e.preventDefault();
	};
</script>

<div class="space-y-2">
	{#if series.length > 1}
		<ul class="flex flex-wrap gap-x-3 gap-y-1 text-xs" aria-label="Legend">
			{#each series as s, i (s.key)}
				<li class="sk-ink-2 inline-flex items-center gap-1.5">
					<span class="inline-block size-2.5 rounded-[3px]" style="background: {colorOf(s.key, i)}"></span>
					{nameOf(s.key)}
				</li>
			{/each}
		</ul>
	{/if}
	<div class="screen relative">
		<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
		<svg
			viewBox="0 0 {W} {height}"
			class="block h-auto w-full"
			role="img"
			tabindex="0"
			aria-label="{label}. Use the left and right arrow keys to read each {bucketKind}, or open the table."
			onpointermove={onMove}
			onpointerleave={() => (active = null)}
			onkeydown={onKey}
			onblur={() => (active = null)}
		>
			{#each grid as g (g)}
				<line x1={PAD.l} x2={W - PAD.r} y1={y(g)} y2={y(g)} stroke="var(--sk-grid)" />
				<text x={PAD.l - 6} y={y(g) + 3.5} font-size="10" text-anchor="end" fill="var(--sk-muted)"
					>{format(g)}</text
				>
			{/each}
			{#if mode === 'stack'}
				{#each buckets as _b, i (i)}
					{@const ys = series.map((s) => s.values[i] ?? 0)}
					{#each series as s, k (s.key)}
						{@const below = ys.slice(0, k).reduce((a, v) => a + v, 0)}
						{@const v = ys[k]}
						{#if v > 0}
							<rect
								x={x(i) + Math.max(1, bw * 0.18)}
								width={Math.max(1, bw * 0.64)}
								y={y(below + v) + (k ? 1 : 0)}
								height={Math.max(1, y(below) - y(below + v) - (k ? 1 : 0))}
								rx={Math.min(3, bw * 0.2)}
								fill={colorOf(s.key, k)}
								opacity={active === null || active === i ? 1 : 0.45}
							/>
						{/if}
					{/each}
				{/each}
			{:else}
				{#each series as s, k (s.key)}
					<path d={linePath(s)} fill="none" stroke={colorOf(s.key, k)} stroke-width="2" stroke-linejoin="round" />
				{/each}
				{#if active !== null}
					{#each series as s, k (s.key)}
						<circle
							cx={x(active) + bw / 2}
							cy={y(s.values[active] ?? 0)}
							r="4"
							fill={colorOf(s.key, k)}
							stroke="var(--sk-surface)"
							stroke-width="2"
						/>
					{/each}
				{/if}
			{/if}
			{#if active !== null}
				<line
					x1={x(active) + bw / 2}
					x2={x(active) + bw / 2}
					y1={PAD.t}
					y2={PAD.t + ih}
					stroke="var(--sk-ink-2)"
					stroke-dasharray="2 3"
					opacity="0.5"
				/>
			{/if}
			{#each buckets as b, i (b)}
				{#if i % labelEvery === 0}
					<text x={x(i) + bw / 2} y={height - 6} font-size="10" text-anchor="middle" fill="var(--sk-muted)"
						>{fmtBucket(b)}</text
					>
				{/if}
			{/each}
			<line x1={PAD.l} x2={W - PAD.r} y1={PAD.t + ih} y2={PAD.t + ih} stroke="var(--sk-line-strong)" />
		</svg>
		{#if empty}
			<div class="sk-muted pointer-events-none absolute inset-0 flex items-center justify-center text-sm">
				No data in this period
			</div>
		{/if}
		{#if active !== null}
			<div
				class="readout pointer-events-none absolute top-2 z-10 min-w-[9rem] rounded-xl px-3 py-2 text-xs"
				style="{active > n / 2 ? 'left: 3rem' : 'right: 0.75rem'}"
				aria-live="polite"
			>
				<div class="mb-1 font-semibold">{fmtBucket(buckets[active], true)}</div>
				{#each series as s, k (s.key)}
					<div class="flex items-center justify-between gap-3">
						<span class="inline-flex items-center gap-1.5"
							><span class="inline-block size-2 rounded-[2px]" style="background: {colorOf(s.key, k)}"
							></span>{nameOf(s.key)}</span
						>
						<span class="sk-num font-semibold">{format(s.values[active] ?? 0)}{unit ? ` ${unit}` : ''}</span>
					</div>
				{/each}
			</div>
		{/if}
	</div>
	<button
		type="button"
		class="sk-focusable sk-muted rounded text-xs underline underline-offset-2 hover:text-[var(--sk-ink)]"
		aria-expanded={showTable}
		onclick={() => (showTable = !showTable)}>{showTable ? 'Hide table' : 'Show table'}</button
	>
	{#if showTable}
		<div class="max-h-64 overflow-auto rounded-xl border border-sk-line">
			<table class="w-full text-left text-xs">
				<caption class="sr-only">{label}</caption>
				<thead class="sk-muted sticky top-0 bg-sk-surface">
					<tr>
						<th scope="col" class="px-2 py-1.5 font-semibold">{bucketKind === 'hour' ? 'Hour' : 'Day'}</th>
						{#each series as s (s.key)}<th scope="col" class="px-2 py-1.5 text-right font-semibold"
								>{nameOf(s.key)}</th
							>{/each}
					</tr>
				</thead>
				<tbody>
					{#each buckets as b, i (b)}
						<tr class="border-t border-sk-line">
							<th scope="row" class="px-2 py-1 font-normal">{fmtBucket(b, true)}</th>
							{#each series as s (s.key)}<td class="sk-num px-2 py-1 text-right">{format(s.values[i] ?? 0)}</td
								>{/each}
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</div>

<style>
	.screen {
		border-radius: 14px;
		padding: 8px 6px 2px;
		background: linear-gradient(180deg, var(--sk-inset-2), var(--sk-inset));
		box-shadow: var(--sk-shadow-inset);
		border: 1px solid var(--sk-line);
	}
	svg:focus-visible {
		outline: none;
		box-shadow: var(--sk-focus-ring);
		border-radius: 10px;
	}
	.readout {
		background: var(--sk-glass);
		-webkit-backdrop-filter: blur(10px);
		backdrop-filter: blur(10px);
		border: 1px solid var(--sk-line-strong);
		box-shadow: var(--sk-shadow-float);
		color: var(--sk-ink);
	}
</style>
