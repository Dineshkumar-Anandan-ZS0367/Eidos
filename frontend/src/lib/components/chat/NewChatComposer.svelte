<script lang="ts">
	// Composer that starts a chat: files are staged here and uploaded into the new chat on Send (with or without
	// text); library documents picked with "+" are attached the same way. Used by "/" and the project page. `stage(files)` lets a surrounding drop zone add files.
	import { goto } from '$app/navigation';
	import { createChat, type DocumentRow } from '$lib/api';
	import { pendingFirstMessage, refreshChats } from '$lib/stores/chats';
	import { refreshProjectChats, refreshProjects } from '$lib/stores/projects';
	import { toast } from '$lib/stores/toast';
	import Composer from './Composer.svelte';
	import LibraryPicker from './LibraryPicker.svelte';
	import { itemKey, kindOf, type ComposerItem } from './types';

	let {
		projectId = null,
		placeholder = 'Ask anything about your documents',
		scope = $bindable<{ vid: string; name: string } | null>(null),
		autofocus = true
	}: {
		projectId?: string | null;
		placeholder?: string;
		scope?: { vid: string; name: string } | null;
		autofocus?: boolean;
	} = $props();

	let items = $state<ComposerItem[]>([]);
	let busy = $state(false);
	let pickerOpen = $state(false);

	export const stage = (files: File[]) => {
		items.push(
			...files
				.filter((f) => !items.some((x) => x.name === f.name && x.size === f.size))
				.map((f) => ({
					key: itemKey(),
					name: f.name,
					size: f.size,
					kind: kindOf(f.name),
					phase: 'staged' as const,
					file: f
				}))
		);
	};

	export const start = async (content: string) => {
		if (busy) return;
		busy = true;
		try {
			const s = await createChat({ scope_version_id: scope?.vid ?? null, project_id: projectId });
			pendingFirstMessage.set({
				chatId: s.id,
				content,
				files: items.map((i) => i.file!).filter(Boolean),
				versionIds: items.filter((i) => i.versionId).map((i) => ({ vid: i.versionId!, name: i.name }))
			});
			items = [];
			refreshChats();
			if (projectId) {
				refreshProjectChats(projectId);
				refreshProjects();
			}
			await goto(`/c/${s.id}`);
		} catch (e) {
			toast.error(`Cannot start a chat: ${(e as Error).message}`);
		} finally {
			busy = false;
		}
	};
</script>

<LibraryPicker
	bind:show={pickerOpen}
	allowAll={false}
	onPick={(d: DocumentRow | null) => {
		if (!d || items.some((x) => x.versionId === d.version_id)) return;
		const name = d.title || d.filename;
		items.push({ key: itemKey(), name, kind: kindOf(d.filename), phase: 'staged', versionId: d.version_id });
	}}
/>

<Composer
	streaming={busy}
	{autofocus}
	{placeholder}
	{items}
	allowFilesOnly
	spreadsheets
	scopeLabel={scope?.name ?? null}
	onSend={start}
	onFiles={stage}
	onRemoveItem={(it) => (items = items.filter((x) => x.key !== it.key))}
	onLibrary={() => (pickerOpen = true)}
	onClearScope={() => (scope = null)}
/>
