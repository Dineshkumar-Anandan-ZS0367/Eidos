<script lang="ts">
	// Horizontal "level meter" bars: recessed track, raised fill, the value printed as text beside it.
	// rows: {label, value (null = not tracked), hint?, color? (a series slot, identity only)}.
	let {
		rows,
		format = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 1 }),
		max,
		empty = 'Nothing recorded in this period.',
		label
	}: {
		rows: { label: string; value: number | null | undefined; hint?: string; color?: string; sub?: string }[];
		format?: (v: number) => string;
		max?: number;
		empty?: string;
		/** accessible name of the list */
		label: string;
	} = $props();

	const top = $derived(max ?? Math.max(1, ...rows.map((r) => (r.value ?? 0) as number)));
</script>

{#if !rows.length}
	<p class="sk-muted text-sm">{empty}</p>
{:else}
	<ul class="space-y-2" aria-label={label}>
		{#each rows as r, i (`${r.label}|${i}`)}
			{@const v = r.value}
			{@const has = v !== null && v !== undefined && Number.isFinite(v)}
			<li class="grid grid-cols-[minmax(6rem,34%)_1fr_auto] items-center gap-2.5 text-[13px]" title={r.hint}>
				<span class="sk-ink-2 truncate" title={r.label}>{r.label}</span>
				<span class="track" aria-hidden="true">
					{#if has}
						<span
							class="fill"
							style="width: {Math.max(2, Math.min(100, ((v as number) / top) * 100))}%; --c: {r.color ??
								'var(--sk-series-1)'}"
						></span>
					{/if}
				</span>
				<span class="sk-num sk-ink min-w-[3.5rem] text-right font-semibold">
					{#if has}{format(v as number)}{:else}<span class="sk-muted text-xs font-normal italic">not tracked</span
						>{/if}
					{#if r.sub}<span class="sk-muted block text-[11px] font-normal">{r.sub}</span>{/if}
				</span>
			</li>
		{/each}
	</ul>
{/if}

<style>
	.track {
		position: relative;
		height: 12px;
		border-radius: 9999px;
		background: linear-gradient(180deg, var(--sk-inset-2), var(--sk-inset));
		box-shadow: var(--sk-shadow-inset);
		overflow: hidden;
	}
	.fill {
		position: absolute;
		inset: 2px auto 2px 2px;
		border-radius: 9999px;
		background: linear-gradient(180deg, color-mix(in oklab, var(--c) 80%, white), var(--c));
		box-shadow:
			inset 0 1px 0 rgb(255 255 255 / 0.4),
			0 0 6px color-mix(in oklab, var(--c) 45%, transparent);
		transition: width 700ms cubic-bezier(0.34, 1.2, 0.64, 1);
	}
	@media (prefers-reduced-motion: reduce) {
		.fill {
			transition: none;
		}
	}
	@media (forced-colors: active) {
		.fill {
			background: Highlight;
		}
	}
</style>
