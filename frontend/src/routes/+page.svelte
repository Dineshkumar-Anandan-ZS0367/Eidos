<script lang="ts">
	// "/" — new chat (ChatGPT empty state): a centred question, the composer ("+" to upload PDFs and images or
	// pick a library document; drag and drop works anywhere), and suggestion chips. /?scope=<vid> preselects a
	// document.
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { getDocument } from '$lib/api';
	import { loadEidosConfig } from '$lib/components/eidos/util';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import ModelBadge from '$lib/components/chat/ModelBadge.svelte';
	import DropZone from '$lib/components/chat/DropZone.svelte';
	import NewChatComposer from '$lib/components/chat/NewChatComposer.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';

	let composer = $state<NewChatComposer>();
	let scope = $state<{ vid: string; name: string } | null>(null);

	onMount(() => loadEidosConfig());

	$effect(() => {
		const vid = page.url.searchParams.get('scope');
		if (!vid) return;
		scope = { vid, name: 'One document' };
		getDocument(vid)
			.then((d) => {
				if (scope?.vid === vid) scope = { vid, name: d.title || d.filename };
			})
			.catch(() => {});
	});

	const suggestions = [
		{ icon: 'search', text: 'Which drawings show pump P-101A?' },
		{ icon: 'layers', text: 'What is the material of the main header?' },
		{ icon: 'list', text: 'List the documents in the electrical section' },
		{ icon: 'alert', text: 'Which pages still need review?' }
	] as const;
</script>

<svelte:head><title>Eidos</title></svelte:head>

<DropZone onFiles={(f) => composer?.stage(f)} spreadsheets class="flex h-full flex-col" label="Add files to a new chat">
	<PageHeader>
		<span class="sk-ink px-1 text-lg font-semibold">Eidos</span>
		{#snippet actions()}<ModelBadge />{/snippet}
	</PageHeader>
	<div class="flex flex-1 flex-col items-center justify-center px-4 pb-[14vh]">
		<div class="w-full max-w-3xl">
			<h1 class="sk-ink sk-spring-in mb-8 text-center text-[28px] font-semibold tracking-tight">
				What can I help you find in your documents?
			</h1>
			<NewChatComposer bind:this={composer} bind:scope />
			<div class="mt-4 flex flex-wrap justify-center gap-2">
				{#each suggestions as s (s.text)}
					<button class="sk-chip min-h-10 px-3.5 text-sm" onclick={() => composer?.start(s.text)}>
						<Icon name={s.icon} class="sk-muted size-4" />
						{s.text}
					</button>
				{/each}
			</div>
		</div>
	</div>
</DropZone>
