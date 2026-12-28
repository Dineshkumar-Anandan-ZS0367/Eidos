<script lang="ts">
	// The assistant persona ("Roddy"), with the configured reasoning model only in the tooltip (Admin detail).
	import { onMount } from 'svelte';
	import { models } from '$lib/stores/models';
	import { eidosConfig, loadEidosConfig } from '$lib/components/eidos/util';
	import Icon from '$lib/components/ui/Icon.svelte';

	const reasoning = $derived(($models ?? []).find((m) => m.role === 'reasoning') ?? null);
	const name = $derived($eidosConfig?.assistant_name || 'Roddy');
	onMount(() => {
		loadEidosConfig();
	});
</script>

<a
	href="/admin"
	class="hidden max-w-[16rem] items-center gap-1.5 truncate rounded-lg px-2.5 py-1.5 text-sm text-base-600 transition hover:bg-base-100 sm:inline-flex dark:text-base-300 dark:hover:bg-base-850"
	title={reasoning?.model
		? `${name} answers with the reasoning model configured in Admin (${reasoning.model})`
		: `${name} - configure the reasoning model in Admin`}
>
	<Icon name="sparkle" class="size-4 shrink-0" />
	<span class="truncate font-medium">{name}</span>
</a>
