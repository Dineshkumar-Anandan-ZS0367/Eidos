<script lang="ts">
	// Left sidebar (ChatGPT layout): New chat, Search chats (⌘K), Library; Projects (expand to chats); Chats
	// grouped by date; then Activity (live badge), Knowledge graph, Admin and Settings.
	import { page } from '$app/state';
	import type { ChatSession } from '$lib/api';
	import { chats, chatsError, chatsLoaded } from '$lib/stores/chats';
	import { projects, projectsError, projectsLoaded } from '$lib/stores/projects';
	import { liveRunCount } from '$lib/stores/runs';
	import { mobile, newProjectOpen, searchOpen, showSidebar } from '$lib/stores/ui';
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';
	import SettingsPopover from './SettingsPopover.svelte';
	import ChatRow from './ChatRow.svelte';
	import ProjectRow from './ProjectRow.svelte';

	const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform);
	const mod = isMac ? '⌘' : 'Ctrl+';

	// ------------------------------------------------------------------------------------------ sections
	const EXPANDED_KEY = 'eidos.sidebar.expanded';
	const readExpanded = (): Record<string, boolean> => {
		try {
			return JSON.parse(localStorage.getItem(EXPANDED_KEY) ?? '{}') ?? {};
		} catch {
			return {};
		}
	};
	let expanded = $state<Record<string, boolean>>(readExpanded());
	const toggle = (key: string) => {
		// projects are expanded unless the user collapsed them (ChatGPT shows each project's chats nested)
		expanded = { ...expanded, [key]: expanded[key] === false };
		try {
			localStorage.setItem(EXPANDED_KEY, JSON.stringify(expanded));
		} catch {
			/* ignore */
		}
	};
	// sections are open unless closed ("sec:" keys default to open)
	const sectionOpen = (k: string) => expanded[`sec:${k}`] !== false;
	const toggleSection = (k: string) => {
		expanded = { ...expanded, [`sec:${k}`]: !sectionOpen(k) };
		try {
			localStorage.setItem(EXPANDED_KEY, JSON.stringify(expanded));
		} catch {
			/* ignore */
		}
	};

	// ------------------------------------------------------------------------------------------ date groups
	const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

	const groups = $derived.by(() => {
		const today = startOfDay(new Date());
		const day = 86400000;
		const out: { label: string; rows: ChatSession[] }[] = [
			{ label: 'Pinned', rows: [] },
			{ label: 'Today', rows: [] },
			{ label: 'Yesterday', rows: [] },
			{ label: 'Previous 7 days', rows: [] },
			{ label: 'Previous 30 days', rows: [] },
			{ label: 'Older', rows: [] }
		];
		const sorted = [...$chats].sort(
			(a, b) => +new Date(b.updated_at || b.created_at) - +new Date(a.updated_at || a.created_at)
		);
		for (const c of sorted) {
			if (c.pinned) {
				out[0].rows.push(c);
				continue;
			}
			const t = new Date(c.updated_at || c.created_at).getTime();
			const idx =
				t >= today ? 1 : t >= today - day ? 2 : t >= today - 7 * day ? 3 : t >= today - 30 * day ? 4 : 5;
			out[idx].rows.push(c);
		}
		return out.filter((g) => g.rows.length);
	});

	const path = $derived(page.url.pathname);
	const closeOnMobile = () => {
		if ($mobile) showSidebar.set(false);
	};

	// skeuo: the current page is a raised pill on the recessed sidebar; others lift on hover
	const item = (active: boolean) =>
		`sk-nav sk-focusable flex min-h-10 w-full items-center gap-2.5 rounded-xl px-2.5 text-sm ${
			active ? 'sk-nav--active' : ''
		}`;

	const bottom: { href: string; label: string; icon: IconName; match: (p: string) => boolean }[] = [
		{ href: '/runs', label: 'Activity', icon: 'activity', match: (p) => p.startsWith('/runs') },
		{
			href: '/eidos/graph',
			label: 'Knowledge graph',
			icon: 'graph',
			match: (p) => p.startsWith('/eidos/graph') || p.startsWith('/eidos/page')
		},
		{ href: '/usage', label: 'Usage', icon: 'gauge', match: (p) => p.startsWith('/usage') },
		{ href: '/admin', label: 'Admin', icon: 'shield', match: (p) => p.startsWith('/admin') }
	];
</script>

{#if $mobile && $showSidebar}
	<button
		class="fixed inset-0 z-40 bg-black/40"
		aria-label="Close sidebar"
		onclick={() => showSidebar.set(false)}
	></button>
{/if}

<aside
	class="sk-sidebar z-50 flex h-dvh w-[260px] shrink-0 flex-col transition-[margin,transform] duration-200 ease-out motion-reduce:transition-none
	{$mobile ? 'fixed left-0 top-0 shadow-xl' : 'relative'}
	{$showSidebar ? '' : $mobile ? '-translate-x-full' : '-ml-[260px]'}"
	aria-label="Sidebar"
	aria-hidden={!$showSidebar}
	inert={!$showSidebar}
>
	<!-- header -->
	<div class="flex h-14 items-center gap-2 px-3">
		<a href="/" class="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-1 py-1" onclick={closeOnMobile}>
			<span class="sk-raised flex size-8 items-center justify-center rounded-[10px]"
				><img src="/favicon.svg" alt="" class="size-5 rounded-md" /></span
			>
			<span class="sk-ink truncate text-[15px] font-semibold">Eidos</span>
		</a>
		<button
			class="sk-btn sk-btn--ghost sk-btn--round"
			title="Close sidebar ({mod}Shift+S)"
			aria-label="Close sidebar"
			onclick={() => showSidebar.set(false)}><Icon name="sidebar" class="size-[18px]" /></button
		>
	</div>

	<!-- primary actions -->
	<nav class="space-y-px px-2">
		<a href="/" class="group {item(path === '/')}" onclick={closeOnMobile}>
			<Icon name="edit" class="size-[18px]" />
			<span class="flex-1">New chat</span>
			<span class="kbd hidden group-hover:inline">{mod}⇧O</span>
		</a>
		<button class="group {item(false)}" onclick={() => searchOpen.set(true)}>
			<Icon name="search" class="size-[18px]" />
			<span class="flex-1 text-left">Search chats</span>
			<span class="kbd hidden group-hover:inline">{mod}K</span>
		</button>
		<a href="/library" class={item(path.startsWith('/library'))} onclick={closeOnMobile}>
			<Icon name="library" class="size-[18px]" />
			<span>Library</span>
		</a>
		<a href="/copilot" class={item(path.startsWith('/copilot'))} onclick={closeOnMobile}>
			<Icon name="grid" class="size-[18px]" />
			<span>BOQ Copilot</span>
		</a>
	</nav>

	<!-- projects + chats -->
	<div class="mt-3 min-h-0 flex-1 overflow-y-auto px-2 pb-3">
		<button
			class="group flex h-8 w-full items-center gap-1 px-2.5 text-left text-xs font-medium sk-muted"
			onclick={() => toggleSection('projects')}
		>
			Projects
			<Icon
				name={sectionOpen('projects') ? 'chevron-down' : 'chevron-right'}
				class="size-3 opacity-0 transition group-hover:opacity-100"
			/>
		</button>
		{#if sectionOpen('projects')}
			<button class={item(false)} onclick={() => newProjectOpen.set(true)}>
				<Icon name="folder-plus" class="size-[18px]" />
				<span>New project</span>
			</button>
			{#if $projectsError && !$projects.length && $projectsLoaded}
				<div class="px-2.5 py-1 text-xs sk-muted" title={$projectsError}>Projects unavailable</div>
			{/if}
			{#each $projects as p (p.id)}
				<ProjectRow project={p} expanded={expanded[p.id] !== false} onToggle={() => toggle(p.id)} />
			{/each}
		{/if}

		<button
			class="group mt-4 flex h-8 w-full items-center gap-1 px-2.5 text-left text-xs font-medium sk-muted"
			onclick={() => toggleSection('chats')}
		>
			Chats
			<Icon
				name={sectionOpen('chats') ? 'chevron-down' : 'chevron-right'}
				class="size-3 opacity-0 transition group-hover:opacity-100"
			/>
		</button>
		{#if sectionOpen('chats')}
			{#if !$chatsLoaded}
				<div class="space-y-1.5 px-2.5 py-1">
					{#each [70, 55, 80] as w (w)}
						<div class="h-3 animate-pulse rounded bg-base-150 dark:bg-base-850" style="width: {w}%"></div>
					{/each}
				</div>
			{:else if $chatsError && !$chats.length}
				<div class="px-2.5 py-1 text-xs sk-muted">Chat history unavailable: {$chatsError}</div>
			{:else if !$chats.length}
				<div class="px-2.5 py-1 text-xs sk-muted">No chats yet.</div>
			{/if}
			{#each groups as g (g.label)}
				<div class="px-2.5 pt-3 pb-1 text-xs sk-muted first:pt-1">{g.label}</div>
				{#each g.rows as c (c.id)}
					<ChatRow chat={c} />
				{/each}
			{/each}
		{/if}
	</div>

	<!-- bottom: activity, graph, admin, settings -->
	<div class="space-y-px border-t border-sk-line px-2 py-2">
		{#each bottom as n (n.href)}
			<a href={n.href} class={item(n.match(path))} onclick={closeOnMobile}>
				<Icon name={n.icon} class="size-[18px]" />
				<span class="flex-1">{n.label}</span>
				{#if n.href === '/runs' && $liveRunCount}
					<span
						class="flex items-center gap-1 rounded-full bg-sky-500/15 px-1.5 py-px text-[11px] font-medium tabular-nums text-sky-700 dark:text-sky-300"
						title="{$liveRunCount} run(s) in progress"
					>
						<span class="relative flex size-1.5">
							<span class="absolute inline-flex size-full animate-ping rounded-full bg-current opacity-60"></span>
							<span class="relative inline-flex size-1.5 rounded-full bg-current"></span>
						</span>
						{$liveRunCount}
					</span>
				{/if}
			</a>
		{/each}
		<SettingsPopover />
	</div>
</aside>
