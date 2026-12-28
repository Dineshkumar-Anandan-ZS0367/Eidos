<script lang="ts" generics="T extends string">
	// iOS-style segmented control as an ARIA radiogroup: a recessed track with a raised thumb that springs to the
	// selected option. Keyboard: Tab focuses the selected option, ←/→ (↑/↓) move and select, Home/End jump.
	// Each option carries an icon and a label (meaning never by colour alone); `tone` tints the thumb.
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';

	type Option = { value: T; label: string; icon?: IconName; tone?: 'cool' | 'warm'; hint?: string };

	let {
		options,
		value,
		label,
		disabled = false,
		busy = false,
		compactLabels = false,
		onChange,
		class: className = ''
	}: {
		options: Option[];
		value: T;
		/** accessible name of the group */
		label: string;
		disabled?: boolean;
		/** a change is being saved: thumb breathes, aria-busy */
		busy?: boolean;
		/** hide option labels below the sm breakpoint (icons stay; the label stays in aria-label) */
		compactLabels?: boolean;
		onChange: (v: T) => void;
		class?: string;
	} = $props();

	let buttons = $state<HTMLButtonElement[]>([]);
	const index = $derived(Math.max(0, options.findIndex((o) => o.value === value)));
	const current = $derived(options[index]);

	const pick = (i: number, focus = false) => {
		const o = options[(i + options.length) % options.length];
		if (focus) buttons[(i + options.length) % options.length]?.focus();
		if (o && o.value !== value && !disabled) onChange(o.value);
	};

	const onKey = (e: KeyboardEvent, i: number) => {
		const k = e.key;
		if (k === 'ArrowRight' || k === 'ArrowDown') pick(i + 1, true);
		else if (k === 'ArrowLeft' || k === 'ArrowUp') pick(i - 1, true);
		else if (k === 'Home') pick(0, true);
		else if (k === 'End') pick(options.length - 1, true);
		else return;
		e.preventDefault();
	};
</script>

<div
	class="sk-seg {className}"
	role="radiogroup"
	aria-label={label}
	aria-busy={busy}
	aria-disabled={disabled}
	style="--n: {options.length}"
>
	<span
		class="sk-seg__thumb"
		data-tone={current?.tone}
		aria-hidden="true"
		style="width: calc((100% - 6px) / {options.length}); transform: translateX({index * 100}%)"
	></span>
	{#each options as o, i (o.value)}
		<button
			bind:this={buttons[i]}
			type="button"
			role="radio"
			class="sk-seg__opt"
			data-tone={o.value === value ? o.tone : undefined}
			aria-checked={o.value === value}
			aria-label={compactLabels ? o.label : undefined}
			tabindex={o.value === value ? 0 : -1}
			title={o.hint ?? o.label}
			{disabled}
			onclick={() => pick(i)}
			onkeydown={(e) => onKey(e, i)}
		>
			{#if o.icon}<Icon name={o.icon} class="size-4 shrink-0" strokeWidth={2} />{/if}
			<span class={compactLabels ? 'max-sm:sr-only' : ''}>{o.label}</span>
		</button>
	{/each}
</div>
