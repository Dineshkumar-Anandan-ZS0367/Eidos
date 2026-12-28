<script lang="ts">
	// Toasts as raised cards: an icon per kind plus a spoken prefix (never colour alone), in one polite live region.
	import { dismiss, toasts } from '$lib/stores/toast';
	import Icon from './Icon.svelte';

	const ICON = { success: 'check-circle', error: 'x-circle', info: 'info' } as const;
	const TONE = { success: 'var(--sk-ok)', error: 'var(--sk-bad)', info: 'var(--sk-info)' };
</script>

<div
	class="pointer-events-none fixed bottom-4 right-4 z-[200] flex w-[min(24rem,calc(100vw-2rem))] flex-col gap-2"
	aria-live="polite"
>
	{#each $toasts as t (t.id)}
		<div
			class="sk-card sk-spring-in pointer-events-auto flex items-start gap-2.5 px-3.5 py-2.5 text-sm"
		>
			<span class="sr-only">{t.kind === 'error' ? 'Error:' : t.kind === 'success' ? 'Done:' : 'Note:'}</span>
			<span class="mt-0.5 shrink-0" style="color: {TONE[t.kind]}"><Icon name={ICON[t.kind]} class="size-4" /></span>
			<div class="sk-ink min-w-0 flex-1 break-words">{t.text}</div>
			<button
				class="sk-focusable sk-muted -m-1 inline-flex size-7 shrink-0 items-center justify-center rounded-full hover:text-[var(--sk-ink)] pointer-coarse:size-11"
				aria-label="Dismiss"
				onclick={() => dismiss(t.id)}><Icon name="x" class="size-3.5" /></button
			>
		</div>
	{/each}
</div>
