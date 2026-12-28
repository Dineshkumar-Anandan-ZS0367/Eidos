<script lang="ts">
	// One chat in the sidebar: link, inline rename, and a hover "…" menu (pin, rename, move to project, delete).
	import { tick } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { deleteChat, projectIcon, updateChat, type ChatSession } from '$lib/api';
	import { dropChatRow, patchChatRow, refreshChats } from '$lib/stores/chats';
	import { projectChats, projects, refreshProjectChats, refreshProjects } from '$lib/stores/projects';
	import { mobile, showSidebar } from '$lib/stores/ui';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Menu from '$lib/components/ui/Menu.svelte';
	import MenuItem from '$lib/components/ui/MenuItem.svelte';

	let { chat, indent = false }: { chat: ChatSession; indent?: boolean } = $props();

	let menuOpen = $state(false);
	let moving = $state(false);
	let renaming = $state(false);
	let value = $state('');
	let input = $state<HTMLInputElement>();

	const active = $derived(page.url.pathname === `/c/${chat.id}`);

	const patchEverywhere = (patch: Partial<ChatSession>) => {
		patchChatRow(chat.id, patch);
		if (chat.project_id)
			projectChats.update((m) => ({
				...m,
				[chat.project_id!]: (m[chat.project_id!] ?? []).map((c) =>
					c.id === chat.id ? { ...c, ...patch } : c
				)
			}));
	};

	const togglePin = async () => {
		const pinned = !chat.pinned;
		patchEverywhere({ pinned });
		try {
			await updateChat(chat.id, { pinned });
		} catch (e) {
			patchEverywhere({ pinned: !pinned });
			toast.error(`Pin: ${(e as Error).message}`);
		}
	};

	const startRename = async () => {
		renaming = true;
		value = chat.title ?? '';
		await tick();
		input?.focus();
		input?.select();
	};

	const commitRename = async () => {
		if (!renaming) return;
		renaming = false;
		const title = value.trim();
		const old = chat.title;
		if (!title || title === old) return;
		patchEverywhere({ title });
		try {
			await updateChat(chat.id, { title });
		} catch (e) {
			patchEverywhere({ title: old });
			toast.error(`Rename: ${(e as Error).message}`);
		}
	};

	const toggleLock = async () => {
		const locked = !chat.locked;
		patchEverywhere({ locked });
		try {
			await updateChat(chat.id, { locked });
			toast.success(locked ? 'Chat locked: it cannot be deleted, renamed, moved or archived' : 'Chat unlocked');
		} catch (e) {
			patchEverywhere({ locked: !locked });
			toast.error(`Lock: ${(e as Error).message}`);
		}
	};

	const share = async () => {
		const url = `${location.origin}/c/${chat.id}`;
		try {
			await navigator.clipboard.writeText(url);
			toast.success('Link to this chat copied');
		} catch {
			toast.info(url);
		}
	};

	const archive = async () => {
		try {
			await updateChat(chat.id, { archived: true });
			dropChatRow(chat.id);
			if (chat.project_id) refreshProjectChats(chat.project_id);
			toast.success('Chat archived (Settings → Archived chats)');
			if (active) goto(chat.project_id ? `/p/${chat.project_id}` : '/');
		} catch (e) {
			toast.error(`Archive: ${(e as Error).message}`);
		}
	};

	// ChatGPT-style shortcuts while the menu is open: P pin, R rename, L lock, A archive, Delete delete
	const onMenuKey = (e: KeyboardEvent) => {
		if (!menuOpen || moving || e.metaKey || e.ctrlKey || e.altKey) return;
		const k = e.key.toLowerCase();
		const act: Record<string, () => void> = {
			p: togglePin,
			r: () => !chat.locked && startRename(),
			l: toggleLock,
			a: () => !chat.locked && archive(),
			delete: () => !chat.locked && remove()
		};
		if (act[k]) {
			e.preventDefault();
			menuOpen = false;
			act[k]();
		}
	};

	const moveTo = async (projectId: string | null) => {
		const from = chat.project_id ?? null;
		if (from === projectId) return;
		try {
			await updateChat(chat.id, { project_id: projectId });
			const name = $projects.find((p) => p.id === projectId)?.name;
			toast.success(projectId ? `Moved to ${name ?? 'project'}` : 'Removed from the project');
		} catch (e) {
			toast.error(`Move: ${(e as Error).message}`);
		}
		refreshChats();
		refreshProjects();
		if (from) refreshProjectChats(from);
		if (projectId) refreshProjectChats(projectId);
	};

	const remove = async () => {
		const ok = await confirmAction({
			title: 'Delete chat?',
			message: `“${chat.title || 'New chat'}” and its messages will be deleted.`,
			confirmLabel: 'Delete'
		});
		if (!ok) return;
		try {
			await deleteChat(chat.id);
			dropChatRow(chat.id);
			if (chat.project_id) {
				refreshProjectChats(chat.project_id);
				refreshProjects();
			}
			if (active) goto(chat.project_id ? `/p/${chat.project_id}` : '/');
		} catch (e) {
			toast.error(`Delete: ${(e as Error).message}`);
		}
	};
</script>

<svelte:window onkeydown={onMenuKey} />

<div class="group relative">
	{#if renaming}
		<input
			bind:this={input}
			bind:value
			class="w-full rounded-lg border border-base-300 bg-base-0 px-2.5 py-1.5 text-sm outline-none dark:border-base-700 dark:bg-base-900 {indent
				? 'pl-8'
				: ''}"
			onkeydown={(e) => {
				if (e.key === 'Enter') commitRename();
				if (e.key === 'Escape') renaming = false;
			}}
			onblur={commitRename}
		/>
	{:else}
		<a
			href={`/c/${chat.id}`}
			class="sk-nav sk-focusable flex min-h-9 items-center gap-1.5 rounded-xl pr-8 text-sm {indent
				? 'pl-8'
				: 'pl-2.5'} {active ? 'sk-nav--active' : ''}"
			aria-current={active ? 'page' : undefined}
			title={chat.last_message_preview || chat.title || ''}
			onclick={() => $mobile && showSidebar.set(false)}
			ondblclick={(e) => {
				e.preventDefault();
				startRename();
			}}
			oncontextmenu={(e) => {
				// right-click opens the same menu (pin, rename, move, delete)
				e.preventDefault();
				moving = false;
				menuOpen = true;
			}}
		>
			{#if chat.pinned}<Icon name="pin" class="sk-muted size-3 shrink-0" /><span class="sr-only">Pinned:</span>{/if}
			{#if chat.locked}<Icon name="lock" class="sk-muted size-3 shrink-0" /><span class="sr-only">Locked:</span>{/if}
			<span class="truncate">{chat.title || 'New chat'}</span>
			{#if chat.engine === 'evidence'}
				<span class="ml-auto shrink-0 text-[var(--sk-warm)]" title="Evidence engine"
					><Icon name="layers" class="size-3" /><span class="sr-only">(Evidence engine)</span></span
				>
			{/if}
		</a>
		<div
			class="absolute right-1 top-1/2 -translate-y-1/2 transition {menuOpen || active
				? 'opacity-100'
				: 'opacity-40 group-hover:opacity-100 focus-within:opacity-100'}"
		>
			<Menu bind:open={menuOpen} width="w-52" align="start">
				{#snippet trigger(toggle)}
					<button
						class="rounded-md p-1 text-base-500 hover:text-base-900 dark:hover:text-base-0"
						aria-label="Chat options"
						onclick={(e) => {
							moving = false;
							toggle(e);
						}}><Icon name="more" strokeWidth={2.6} /></button
					>
				{/snippet}
				{#snippet children(close)}
					{#if moving}
						<button
							class="mb-1 flex w-full items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs text-base-500 hover:bg-base-100 dark:hover:bg-base-750"
							onclick={() => (moving = false)}><Icon name="arrow-left" class="size-3.5" />Move to project</button
						>
						{#each $projects as p (p.id)}
							<MenuItem
								label={p.name}
								disabled={p.id === chat.project_id}
								onclick={() => {
									close();
									moveTo(p.id);
								}}
							>
								{#snippet trailing()}
									<span class="order-first flex size-5 items-center justify-center rounded-md bg-base-100 text-[11px] dark:bg-base-750"
										>{projectIcon(p)}</span
									>
								{/snippet}
							</MenuItem>
						{:else}
							<div class="px-2.5 py-2 text-xs text-base-500">No projects yet.</div>
						{/each}
						{#if chat.project_id}
							<div class="my-1 h-px bg-base-100 dark:bg-base-750"></div>
							<MenuItem
								icon="x"
								label="Remove from project"
								onclick={() => {
									close();
									moveTo(null);
								}}
							/>
						{/if}
					{:else}
						{#snippet kbd(k: string)}<span class="ml-auto pl-3 text-[11px] text-base-400">{k}</span>{/snippet}
						<MenuItem icon="pin" label={chat.pinned ? 'Unpin' : 'Pin'} onclick={() => { close(); togglePin(); }}>
							{#snippet trailing()}{@render kbd('P')}{/snippet}
						</MenuItem>
						<MenuItem icon="edit" label="Rename" disabled={chat.locked} title={chat.locked ? 'Unlock the chat to rename it' : undefined}
							onclick={() => { close(); startRename(); }}>
							{#snippet trailing()}{@render kbd('R')}{/snippet}
						</MenuItem>
						<MenuItem icon="share" label="Share" onclick={() => { close(); share(); }} />
						<MenuItem icon="lock" label={chat.locked ? 'Unlock' : 'Lock'} onclick={() => { close(); toggleLock(); }}>
							{#snippet trailing()}{@render kbd('L')}{/snippet}
						</MenuItem>
						{#if chat.project_id}
							<div class="truncate px-2.5 pt-2 pb-1 text-xs text-base-500">
								{$projects.find((p) => p.id === chat.project_id)?.name ?? chat.project_name ?? 'Project'}
							</div>
						{:else}
							<div class="my-1 h-px bg-base-100 dark:bg-base-750"></div>
						{/if}
						<MenuItem icon="folder-move" label="Move to project" disabled={chat.locked} onclick={() => (moving = true)}>
							{#snippet trailing()}<Icon name="chevron-right" class="size-3.5 text-base-400" />{/snippet}
						</MenuItem>
						{#if chat.project_id}
							<MenuItem icon="folder-move" label="Remove from project" disabled={chat.locked}
								onclick={() => { close(); moveTo(null); }} />
						{/if}
						<MenuItem icon="archive" label="Archive" disabled={chat.locked} onclick={() => { close(); archive(); }}>
							{#snippet trailing()}{@render kbd('A')}{/snippet}
						</MenuItem>
						<MenuItem icon="trash" label="Delete" danger disabled={chat.locked}
							title={chat.locked ? 'Locked chats cannot be deleted - unlock first' : undefined}
							onclick={() => { close(); remove(); }}>
							{#snippet trailing()}{@render kbd('Del')}{/snippet}
						</MenuItem>
					{/if}
				{/snippet}
			</Menu>
		</div>
	{/if}
</div>
