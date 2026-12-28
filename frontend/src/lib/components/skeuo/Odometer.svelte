<script lang="ts">
	// Mechanical counter: each digit is a wheel that rolls to its value (static under prefers-reduced-motion).
	// Screen readers get the formatted number once (aria-label); the wheels are hidden from them.
	let {
		value,
		label,
		format = (v: number) => Math.round(v).toLocaleString(),
		untrackedText = 'not tracked yet',
		size = 'md'
	}: {
		value: number | null | undefined;
		label: string;
		format?: (v: number) => string;
		untrackedText?: string;
		size?: 'sm' | 'md' | 'lg';
	} = $props();

	const tracked = $derived(value !== null && value !== undefined && Number.isFinite(value));
	const text = $derived(tracked ? format(value as number) : '');
	const chars = $derived([...text]);
	const fs = $derived(size === 'lg' ? 'text-[26px]' : size === 'sm' ? 'text-[15px]' : 'text-[20px]');
</script>

<div class="flex flex-col gap-1">
	{#if tracked}
		<div class="odo sk-num inline-flex self-start {fs}" role="img" aria-label="{label}: {text}">
			{#each chars as ch, i (`${chars.length - i}`)}
				{#if /\d/.test(ch)}
					<span class="wheel" aria-hidden="true"
						><span class="strip" style="transform: translateY(-{Number(ch) * 10}%)"
							>{#each [0, 1, 2, 3, 4, 5, 6, 7, 8, 9] as d (d)}<span>{d}</span>{/each}</span
						></span
					>
				{:else}
					<span class="sep" aria-hidden="true">{ch}</span>
				{/if}
			{/each}
		</div>
	{:else}
		<div class="sk-muted text-sm italic">{untrackedText}</div>
	{/if}
	<div class="sk-engrave">{label}</div>
</div>

<style>
	.odo {
		padding: 3px;
		gap: 2px;
		border-radius: 8px;
		background: linear-gradient(180deg, #1b2029, #2b313b 50%, #1b2029);
		box-shadow:
			inset 0 2px 4px rgb(0 0 0 / 0.6),
			0 1px 0 var(--sk-highlight);
		line-height: 1;
		font-weight: 650;
		color: #f4f6f9;
	}
	.wheel {
		position: relative;
		display: inline-block;
		height: 1.25em;
		width: 0.78em;
		overflow: hidden;
		border-radius: 4px;
		background: linear-gradient(180deg, #11151b 0%, #3a414c 45%, #3a414c 55%, #11151b 100%);
	}
	.strip {
		display: flex;
		flex-direction: column;
		transition: transform 800ms cubic-bezier(0.34, 1.3, 0.64, 1);
	}
	.strip > span {
		height: 1.25em;
		display: flex;
		align-items: center;
		justify-content: center;
	}
	.sep {
		display: inline-flex;
		align-items: flex-end;
		padding: 0 1px 2px;
		color: #c9d0da;
	}
	@media (prefers-reduced-motion: reduce) {
		.strip {
			transition: none;
		}
	}
	@media (forced-colors: active) {
		.odo,
		.wheel {
			background: Canvas;
			color: CanvasText;
			border: 1px solid CanvasText;
		}
	}
</style>
