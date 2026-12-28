<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Classic screens: the Streamlit pages that are not ported yet, opened in a new tab.
	import { onMount } from 'svelte';
	import { eidosConfig, loadEidosConfig } from '$lib/components/eidos/util';


	onMount(() => {
		loadEidosConfig();
	});

	const base = $derived(
		($eidosConfig?.streamlit_url || `${location.protocol}//${location.hostname}:8501`).replace(
			/\/+$/,
			''
		)
	);

	const screens = [
		{
			path: '/toc',
			title: 'TOC Explorer',
			text: 'Browse the pack’s table of contents: documents, sections and page ranges, with verification status.'
		},
		{
			path: '/workspace',
			title: 'Page Workspace',
			text: 'One page at a time: the render, detected regions and views, extracted items, tables and text.'
		},
		{
			path: '/knowledge',
			title: 'Knowledge',
			text: 'Entities, tags and information items across the document, with where each was found.'
		},
		{
			path: '/quality',
			title: 'Quality',
			text: 'Coverage per page, failed or partial pages and the review queue for ambiguous links.'
		},
		{
			path: '/admin',
			title: 'Admin',
			text: 'Profiles, vocabularies, stage settings and maintenance tasks.'
		}
	];
</script>

<div class="mx-auto max-w-5xl py-3">
	<div class="mb-1 text-lg font-medium">{$i18n.t('Classic screens')}</div>
	<div class="mb-4 text-sm text-base-500">
		{$i18n.t('These screens still live in the Streamlit app and open in a new tab.')}
		<span class="font-mono text-xs">{base}</span>
	</div>
	<div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
		{#each screens as s (s.path)}
			<a
				href={`${base}${s.path}`}
				target="_blank"
				rel="noopener noreferrer"
				class="group flex flex-col gap-1.5 rounded-2xl border border-base-100 p-4 transition hover:border-base-300 hover:bg-base-50 dark:border-base-800 dark:hover:border-base-700 dark:hover:bg-base-850"
			>
				<div class="flex items-center justify-between">
					<span class="font-medium">{$i18n.t(s.title)}</span>
					<span
						class="text-base-400 transition group-hover:text-base-700 dark:group-hover:text-base-200"
						>↗</span
					>
				</div>
				<div class="text-sm text-base-500">{$i18n.t(s.text)}</div>
				<div class="mt-auto font-mono text-xs text-base-400">{s.path}</div>
			</a>
		{/each}
	</div>
</div>
