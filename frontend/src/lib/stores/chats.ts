// Chat history for the sidebar (chats outside any project), plus what a freshly created chat must do on arrival.
import { writable } from 'svelte/store';
import { listChats, type ChatSession } from '$lib/api';

export const chats = writable<ChatSession[]>([]);
export const chatsLoaded = writable(false);
export const chatsError = writable('');

let seq = 0;

export const refreshChats = async () => {
	const mine = ++seq;
	try {
		const rows = await listChats(undefined, false, 'none');
		if (mine !== seq) return;
		chats.set((rows ?? []).filter((c) => !c.project_id));
		chatsError.set('');
	} catch (e) {
		if (mine === seq) chatsError.set((e as Error).message);
	} finally {
		if (mine === seq) chatsLoaded.set(true);
	}
};

/** Update one row locally (title, pinned…) without a round trip. */
export const patchChatRow = (id: string, patch: Partial<ChatSession>) =>
	chats.update((rows) => rows.map((r) => (r.id === id ? { ...r, ...patch } : r)));

export const dropChatRow = (id: string) => chats.update((rows) => rows.filter((r) => r.id !== id));

/**
 * Set by "/" or a project page when it creates a chat; /c/[id] runs it once on arrival:
 * upload `files` as attachments first, then send `content` (if any).
 */
export const pendingFirstMessage = writable<{
	chatId: string;
	content: string;
	files?: File[];
	/** Library documents to attach. */
	versionIds?: { vid: string; name: string }[];
	combineImages?: boolean;
} | null>(null);
