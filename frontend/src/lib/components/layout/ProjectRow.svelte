<script lang="ts">
	// One project in the sidebar: icon + name (opens /p/[id]), a chevron that expands its chats, and a hover
	// "…" menu (rename, delete).
	import { tick } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { deleteProject, projectIcon, updateProject, type Project } from '$lib/api';
	import {
		patchProjectRow,
		projectChats,
		refreshProjectChats,
		refreshProjects
	} from '$lib/stores/projects';
	import { refreshChats } from '$lib/stores/chats';
	import { mobile, showSidebar } from '$lib/stores/ui';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Menu from '$lib/components/ui/Menu.svelte';
	import MenuItem from '$lib/components/ui/MenuItem.svelte';
	import ChatRow from './ChatRow.svelte';

	let {
		project,
		expanded = false,
		onToggle
	}: { project: Project; expanded?: boolean; onToggle: () => void } = $props();

	let menuOpen = $state(false);
	let renaming = $state(false);
	let value = $state('');
	let input = $state<HTMLInputElement>();

	const active = $derived(page.url.pathname === `/p/${project.id}`);
	const chats = $derived($projectChats[project.id]);

	$effect(() => {
		if (expanded && !chats) refreshProjectChats(project.id);
	});

	const startRename = async () => {
		renaming = true;
		value = project.name;
		await tick();
		input?.focus();
		input?.select();
	};

	const commitRename = async () => {
		if (!renaming) return;
		renaming = false;
		const name = value.trim();
		const old = project.name;
		if (!name || name === old) return;
		patchProjectRow(project.id, { name });
		try {
			await updateProject(project.id, { name });
		} catch (e) {
			patchProjectRow(project.id, { name: old });
			toast.error(`Rename: ${(e as Error).message}`);
		}
	};

	const remove = async () => {
		const ok = await confirmAction({
			title: 'Delete project?',
			message: `“${project.name}” and its chats will be deleted. Its files stay in the Library.`,
			confirmLabel: 'Delete project'
		});
		if (!ok) return;
		try {
			await deleteProject(project.id);
			toast.success('Project deleted');
			refreshProjects();
			refreshChats();
			if (page.url.pathname.startsWith(`/p/${project.id}`)) goto('/');
		} catch (e) {
			toast.error(`Delete: ${(e as Error).message}`);
		}
	};
</script>

<div class="group relative">
	{#if renaming}
		<input
			bind:this={input}
			bind:value
			class="w-full rounded-lg border border-base-300 bg-base-0 px-2.5 py-1.5 text-sm outline-none dark:border-base-700 dark:bg-base-900"
			onkeydown={(e) => {
				if (e.key === 'Enter') commitRename();
				if (e.key === 'Escape') renaming = false;
			}}
			onblur={commitRename}
		/>
	{:else}
		<div
			class="sk-nav flex min-h-9 items-center rounded-xl text-sm {active ? 'sk-nav--active' : ''}"
		>
			<button
				class="ml-1 flex size-6 shrink-0 items-center justify-center rounded-md text-[12px] transition hover:bg-base-200 dark:hover:bg-base-750"
				aria-label={expanded ? 'Collapse project' : 'Expand project'}
				aria-expanded={expanded}
				onclick={onToggle}
			>
				<span class="group-hover:hidden">{projectIcon(project)}</span>
				<Icon
					name={expanded ? 'chevron-down' : 'chevron-right'}
					class="hidden size-3.5 group-hover:block"
				/>
			</button>
			<a
				href={`/p/${project.id}`}
				class="flex min-w-0 flex-1 items-center self-stretch pl-1.5 pr-8"
				onclick={() => $mobile && showSidebar.set(false)}
				ondblclick={(e) => {
					e.preventDefault();
					startRename();
				}}
			>
				<span class="truncate">{project.name}</span>
			</a>
		</div>
		<div
			class="absolute right-1 top-[18px] -translate-y-1/2 transition {menuOpen
				? 'opacity-100'
				: 'opacity-0 group-hover:opacity-100 focus-within:opacity-100'}"
		>
			<Menu bind:open={menuOpen} width="w-48" align="start">
				{#snippet trigger(toggle)}
					<button
						class="rounded-md p-1 text-base-500 hover:text-base-900 dark:hover:text-base-0"
						aria-label="Project options"
						onclick={toggle}><Icon name="more" strokeWidth={2.6} /></button
					>
				{/snippet}
				{#snippet children(close)}
					<MenuItem
						icon="edit"
						label="Rename"
						onclick={() => {
							close();
							startRename();
						}}
					/>
					<div class="my-1 h-px bg-base-100 dark:bg-base-750"></div>
					<MenuItem
						icon="trash"
						label="Delete project"
						danger
						onclick={() => {
							close();
							remove();
						}}
					/>
				{/snippet}
			</Menu>
		</div>
	{/if}

	{#if expanded}
		<div class="fade-in">
			{#if !chats}
				<div class="h-8 pl-8 text-xs leading-8 text-base-400">Loading…</div>
			{:else if !chats.length}
				<div class="h-8 pl-8 text-xs leading-8 text-base-400">No chats yet</div>
			{:else}
				{#each chats.slice(0, 8) as c (c.id)}
					<ChatRow chat={c} indent />
				{/each}
				{#if chats.length > 8}
					<a
						href={`/p/${project.id}`}
						class="block h-8 pl-8 text-xs leading-8 text-base-500 hover:text-base-800 dark:hover:text-base-200"
						>See all ({chats.length})</a
					>
				{/if}
			{/if}
		</div>
	{/if}
</div>
