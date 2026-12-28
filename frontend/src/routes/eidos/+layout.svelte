<script lang="ts">
	// Eidos screens: shared header (tabs + API status/settings) inside the app shell.
	import { i18n } from '$lib/i18n';
	import { onMount } from 'svelte';
	import { page } from '$app/stores';
	import { eidosApiBase, getHealth, type EidosHealth } from '$lib/api';
	import ApiSettings from '$lib/components/eidos/ApiSettings.svelte';
	import SidebarToggle from '$lib/components/layout/SidebarToggle.svelte';
	import { lastVid, loadEidosConfig } from '$lib/components/eidos/util';

	let { children } = $props();

	let health = $state<EidosHealth | null>(null);

	const checkHealth = async () => {
		try {
			health = await getHealth();
		} catch {
			health = {
				ok: false,
				db: false,
				qdrant: false,
				docling: { url: '', ok: false },
				version: ''
			};
		}
	};

	onMount(() => {
		checkHealth();
		loadEidosConfig();
	});

	const path = $derived($page.url.pathname);
	const vidParam = $derived($page.url.searchParams.get('vid') ?? $page.params?.vid ?? null);
	const withVid = (href: string) => {
		const v = vidParam || lastVid();
		return v ? `${href}?vid=${encodeURIComponent(v)}` : href;
	};

	const tabs = $derived([
		{ id: 'library', label: $i18n.t('Library'), href: '/library' },
		{ id: 'graph', label: $i18n.t('Knowledge graph'), href: withVid('/eidos/graph') },
		{ id: 'page', label: $i18n.t('Page viewer'), href: withVid('/eidos/page') },
		{ id: 'classic', label: $i18n.t('Classic screens'), href: '/eidos/classic' }
	]);
	const active = $derived(path.split('/')[2] || 'graph');
	const activeLabel = $derived(tabs.find((t) => t.id === active)?.label ?? 'Eidos');
</script>

<svelte:head><title>{activeLabel} · Eidos</title></svelte:head>

<div class="flex h-full min-w-0 flex-1 flex-col">
	<nav class="flex items-center gap-1 px-2 py-1.5 md:px-3">
		<SidebarToggle />
		<div
			class="flex min-w-0 items-center gap-1 overflow-x-auto scrollbar-none text-sm"
			role="tablist"
		>
			{#each tabs as t (t.id)}
				<a
					draggable="false"
					role="tab"
					aria-selected={active === t.id}
					aria-current={active === t.id ? 'page' : null}
					class="min-w-fit select-none rounded-lg px-2.5 py-1 transition {active === t.id
						? 'bg-base-100 text-base-900 dark:bg-base-850 dark:text-base-100'
						: 'text-base-500 hover:text-base-800 dark:text-base-400 dark:hover:text-base-100'}"
					href={t.href}>{t.label}</a
				>
			{/each}
		</div>

		<div class="ml-auto flex shrink-0 items-center gap-1">
			<ApiSettings
				{health}
				onSaved={() => {
					loadEidosConfig(true);
					checkHealth();
				}}
			/>
		</div>
	</nav>

	{#if health && !health.ok}
		<div
			class="mx-3 mb-1 rounded-xl bg-amber-500/10 px-3 py-1.5 text-xs text-amber-700 dark:text-amber-300"
		>
			{health.version
				? $i18n.t('The Eidos API is up but not healthy (database, Qdrant or Docling).')
				: $i18n.t(
						'Cannot reach the Eidos API at {{url}}. Start it with “make api”, or change the URL (gear icon).',
						{ url: $eidosApiBase }
					)}
		</div>
	{/if}

	<div class="min-w-0 flex-1 overflow-y-auto overflow-x-hidden px-3 pb-4 md:px-4" id="eidos-container">
		{#key $eidosApiBase}
			{@render children?.()}
		{/key}
	</div>
</div>
