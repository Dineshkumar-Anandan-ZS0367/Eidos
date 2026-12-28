<script lang="ts">
	// Where a value comes from: Admin (saved here) > .env > default (seed).
	let { source }: { source: string | null | undefined } = $props();

	const INFO: Record<string, { label: string; cls: string; tip: string }> = {
		admin: {
			label: 'Admin',
			cls: 'bg-sky-500/10 text-sky-700 dark:text-sky-300',
			tip: 'Saved in Admin (overrides .env and the default)'
		},
		env: {
			label: '.env',
			cls: 'bg-violet-500/10 text-violet-700 dark:text-violet-300',
			tip: 'From the .env file'
		},
		seed: {
			label: 'Default',
			cls: 'bg-base-100 text-base-500 dark:bg-base-800 dark:text-base-400',
			tip: 'Built-in default'
		}
	};
	const info = $derived(source ? (INFO[source] ?? INFO.seed) : null);
</script>

{#if info}
	<span class="rounded-full px-1.5 py-px text-[10px] font-medium {info.cls}" title={info.tip}>{info.label}</span>
{/if}
