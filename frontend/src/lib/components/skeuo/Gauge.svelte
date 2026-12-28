<script lang="ts">
	// Analog instrument dial (inline SVG): brushed bezel, engraved ticks, optional coloured zones, a needle that
	// springs to the value (static under prefers-reduced-motion). value = null renders the needle parked at zero
	// and "not tracked" - never a fake 0. The readout below the dial is text, so the value is never colour-only.
	let {
		value,
		max,
		min = 0,
		label,
		unit = '',
		format = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 1 }),
		zones = [],
		ticks = 10,
		size = 168,
		note = '',
		untrackedText = 'not tracked yet'
	}: {
		value: number | null | undefined;
		max: number;
		min?: number;
		label: string;
		unit?: string;
		format?: (v: number) => string;
		/** fractions of the range, e.g. [{from: .8, to: 1, tone: 'bad'}] */
		zones?: { from: number; to: number; tone: 'ok' | 'warn' | 'bad' | 'cool' | 'warm' }[];
		ticks?: number;
		size?: number;
		note?: string;
		untrackedText?: string;
	} = $props();

	const SWEEP = 240;
	const START = -120;
	const R = 70;
	const C = 90;
	const tracked = $derived(value !== null && value !== undefined && Number.isFinite(value));
	const span = $derived(Math.max(1e-9, max - min));
	const frac = $derived(tracked ? Math.min(1, Math.max(0, ((value as number) - min) / span)) : 0);
	const angle = $derived(START + frac * SWEEP);
	const over = $derived(tracked && (value as number) > max);

	const pt = (deg: number, r: number) => {
		const a = ((deg - 90) * Math.PI) / 180;
		return [C + r * Math.cos(a), C + r * Math.sin(a)];
	};
	const arc = (f0: number, f1: number, r: number) => {
		const a0 = START + f0 * SWEEP;
		const a1 = START + f1 * SWEEP;
		const [x0, y0] = pt(a0, r);
		const [x1, y1] = pt(a1, r);
		return `M ${x0} ${y0} A ${r} ${r} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${x1} ${y1}`;
	};
	const TONE: Record<string, string> = {
		ok: 'var(--sk-ok)',
		warn: 'var(--sk-warn)',
		bad: 'var(--sk-bad)',
		cool: 'var(--sk-cool)',
		warm: 'var(--sk-warm)'
	};
	const tickList = $derived(Array.from({ length: ticks + 1 }, (_, i) => i / ticks));
	const readout = $derived(tracked ? `${format(value as number)}${unit ? ` ${unit}` : ''}` : untrackedText);
	const uid = `g${Math.random().toString(36).slice(2, 8)}`;
</script>

<figure class="flex flex-col items-center gap-1" style="width: {size}px">
	<svg
		viewBox="0 0 180 150"
		width={size}
		height={size * (150 / 180)}
		role="img"
		aria-label="{label}: {readout}{tracked ? `, scale ${format(min)} to ${format(max)}${unit ? ` ${unit}` : ''}` : ''}"
	>
		<defs>
			<radialGradient id="{uid}-face" cx="50%" cy="38%" r="65%">
				<stop offset="0%" stop-color="var(--sk-surface-top)" />
				<stop offset="100%" stop-color="var(--sk-surface-bottom)" />
			</radialGradient>
			<linearGradient id="{uid}-bezel" x1="0" y1="0" x2="0" y2="1">
				<stop offset="0%" stop-color="var(--sk-highlight)" />
				<stop offset="50%" stop-color="var(--sk-inset-2)" />
				<stop offset="100%" stop-color="var(--sk-line-strong)" />
			</linearGradient>
			<filter id="{uid}-sh" x="-20%" y="-20%" width="140%" height="140%">
				<feDropShadow dx="0" dy="1.5" stdDeviation="1.2" flood-opacity="0.35" />
			</filter>
		</defs>
		<!-- bezel + face -->
		<circle cx={C} cy={C} r="86" fill="url(#{uid}-bezel)" />
		<circle cx={C} cy={C} r="80" fill="url(#{uid}-face)" stroke="var(--sk-line)" />
		<!-- track + zones -->
		<path d={arc(0, 1, R)} fill="none" stroke="var(--sk-inset-2)" stroke-width="7" stroke-linecap="round" />
		{#each zones as z, i (i)}
			<path
				d={arc(z.from, z.to, R)}
				fill="none"
				stroke={TONE[z.tone]}
				stroke-width="7"
				stroke-linecap="butt"
				opacity="0.85"
			/>
		{/each}
		{#if tracked}
			<path
				d={arc(0, Math.max(0.001, frac), R - 11)}
				fill="none"
				stroke="var(--sk-cool)"
				stroke-width="3"
				stroke-linecap="round"
				opacity="0.75"
			/>
		{/if}
		<!-- engraved ticks -->
		{#each tickList as f, i (i)}
			{@const [x0, y0] = pt(START + f * SWEEP, i % 5 === 0 ? 55 : 59)}
			{@const [x1, y1] = pt(START + f * SWEEP, 64)}
			<line
				x1={x0}
				y1={y0}
				x2={x1}
				y2={y1}
				stroke="var(--sk-ink-2)"
				stroke-width={i % 5 === 0 ? 2 : 1}
				stroke-linecap="round"
			/>
		{/each}
		<text x={pt(START, 44)[0] + 4} y={pt(START, 44)[1] + 4} font-size="9" fill="var(--sk-muted)" text-anchor="middle"
			>{format(min)}</text
		>
		<text x={pt(START + SWEEP, 44)[0] - 4} y={pt(START + SWEEP, 44)[1] + 4} font-size="9" fill="var(--sk-muted)"
			text-anchor="middle">{format(max)}</text
		>
		<!-- needle -->
		<g class="sk-needle" style="transform: rotate({angle}deg); transform-origin: {C}px {C}px" filter="url(#{uid}-sh)">
			<path
				d="M {C - 2.6} {C + 12} L {C} {C - 62} L {C + 2.6} {C + 12} Z"
				fill={tracked ? (over ? 'var(--sk-bad)' : 'var(--sk-warm)') : 'var(--sk-faint)'}
			/>
		</g>
		<circle cx={C} cy={C} r="8" fill="var(--sk-ink-2)" />
		<circle cx={C} cy={C - 1} r="4.5" fill="var(--sk-surface-top)" opacity="0.6" />
		<!-- glass reflection -->
		<path d="M 26 70 A 64 64 0 0 1 154 70 Q 90 52 26 70 Z" fill="white" opacity="0.07" />
	</svg>
	<figcaption class="-mt-1 text-center leading-tight">
		<div class="sk-num text-[17px] font-semibold {tracked ? 'sk-ink' : 'sk-muted text-sm italic'}">{readout}</div>
		<div class="sk-engrave mt-0.5">{label}</div>
		{#if note}<div class="sk-muted mt-0.5 text-[11px]">{note}</div>{/if}
	</figcaption>
</figure>

<style>
	.sk-needle {
		transition: transform 900ms cubic-bezier(0.34, 1.45, 0.64, 1);
	}
	@media (prefers-reduced-motion: reduce) {
		.sk-needle {
			transition: none;
		}
	}
</style>
