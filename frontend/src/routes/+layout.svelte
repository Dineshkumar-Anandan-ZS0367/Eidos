<script lang="ts">
	// App shell: sidebar + page, global dialogs (search, new project, confirm), keyboard shortcuts and the
	// shared run poller. The only backend is the Eidos API.
	import '../app.css';
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import Sidebar from '$lib/components/layout/Sidebar.svelte';
	import SearchDialog from '$lib/components/layout/SearchDialog.svelte';
	import NewProjectDialog from '$lib/components/layout/NewProjectDialog.svelte';
	import Toaster from '$lib/components/ui/Toaster.svelte';
	import GlobalConfirm from '$lib/components/ui/GlobalConfirm.svelte';
	import { mobile, searchOpen, showSidebar } from '$lib/stores/ui';
	import { watchSystemTheme } from '$lib/stores/theme';
	import { refreshChats } from '$lib/stores/chats';
	import { refreshProjects } from '$lib/stores/projects';
	import { startRunPolling } from '$lib/stores/runs';
	import { loadModels } from '$lib/stores/models';

	let { children } = $props();

	onMount(() => {
		const stopTheme = watchSystemTheme();
		const mq = window.matchMedia('(max-width: 767px)');
		const onMq = () => {
			mobile.set(mq.matches);
			if (mq.matches) showSidebar.set(false);
		};
		onMq();
		mq.addEventListener('change', onMq);
		refreshChats();
		refreshProjects();
		loadModels();
		const stopRuns = startRunPolling();
		return () => {
			stopTheme();
			stopRuns();
			mq.removeEventListener('change', onMq);
		};
	});

	// ⌘K / Ctrl+K search chats, ⌘⇧O / Ctrl+Shift+O new chat, ⌘⇧S / Ctrl+Shift+S toggle the sidebar
	const onKey = (e: KeyboardEvent) => {
		const mod = e.metaKey || e.ctrlKey;
		if (!mod || e.altKey) return;
		const k = e.key.toLowerCase();
		if (k === 'k' && !e.shiftKey) {
			e.preventDefault();
			searchOpen.update((v) => !v);
		} else if (k === 'o' && e.shiftKey) {
			e.preventDefault();
			searchOpen.set(false);
			goto('/');
		} else if (k === 's' && e.shiftKey) {
			e.preventDefault();
			showSidebar.update((v) => !v);
		}
	};
</script>

<svelte:window onkeydown={onKey} />

<div class="flex h-dvh w-full overflow-hidden">
	<Sidebar />
	<main class="sk-canvas flex h-dvh min-w-0 flex-1 flex-col">
		{@render children?.()}
	</main>
</div>

<SearchDialog />
<NewProjectDialog />
<GlobalConfirm />
<Toaster />
