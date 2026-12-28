<script lang="ts">
	// Settings → Archived chats: restore (back to the sidebar) or delete permanently (audited).
	import { deleteChat, listChats, updateChat, type ChatSession } from '$lib/api';
	import { refreshChats } from '$lib/stores/chats';
	import { refreshProjectChats } from '$lib/stores/projects';
	import { confirmAction } from '$lib/stores/confirm';
	import { toast } from '$lib/stores/toast';
	import Modal from '$lib/components/ui/Modal.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';

	let { show = $bindable(false) }: { show?: boolean } = $props();
	let rows = $state<ChatSession[] | null>(null);
	let error = $state('');

	const load = async () => {
		error = '';
		try {
			rows = await listChats(undefined, true);
		} catch (e) {
			error = (e as Error).message;
		}
	};
	$effect(() => {
		if (show) load();
	});

	const restore = async (c: ChatSession) => {
		try {
			await updateChat(c.id, { archived: false });
			rows = (rows ?? []).filter((r) => r.id !== c.id);
			refreshChats();
			if (c.project_id) refreshProjectChats(c.project_id);
			toast.success(`Restored “${c.title || 'New chat'}”`);
		} catch (e) {
			toast.error(`Restore: ${(e as Error).message}`);
		}
	};
	const remove = async (c: ChatSession) => {
		const ok = await confirmAction({
			title: 'Delete chat?',
			message: `“${c.title || 'New chat'}” and its messages will be deleted. This is recorded in the audit log.`,
			confirmLabel: 'Delete'
		});
		if (!ok) return;
		try {
			await deleteChat(c.id);
			rows = (rows ?? []).filter((r) => r.id !== c.id);
			toast.success('Chat deleted');
		} catch (e) {
			toast.error(`Delete: ${(e as Error).message}`);
		}
	};
</script>

<Modal bind:show title="Archived chats" size="max-w-xl">
	{#if error}
		<div class="text-sm text-red-500">{error}</div>
	{:else if rows === null}
		<div class="py-8"><Spinner /></div>
	{:else if !rows.length}
		<div class="py-8 text-center text-sm text-base-500">No archived chats.</div>
	{:else}
		<div class="max-h-[60vh] divide-y divide-base-100 overflow-y-auto dark:divide-base-800">
			{#each rows as c (c.id)}
				<div class="flex items-center gap-2 py-2">
					<Icon name="archive" class="size-4 shrink-0 text-base-400" />
					<div class="min-w-0 flex-1">
						<div class="truncate text-sm">{c.title || 'New chat'}</div>
						<div class="truncate text-xs text-base-500">
							{c.project_name ? `${c.project_name} · ` : ''}{new Date(c.updated_at).toLocaleString()}
						</div>
					</div>
					<button
						class="rounded-lg border border-base-200 px-2.5 py-1 text-xs hover:bg-base-50 dark:border-base-750 dark:hover:bg-base-850"
						onclick={() => restore(c)}>Restore</button
					>
					<button
						class="rounded-lg border border-red-500/40 px-2.5 py-1 text-xs text-red-600 hover:bg-red-500/10 disabled:opacity-40 dark:text-red-400"
						disabled={c.locked}
						title={c.locked ? 'Locked - unlock it first' : 'Delete permanently'}
						onclick={() => remove(c)}>Delete</button
					>
				</div>
			{/each}
		</div>
	{/if}
</Modal>
