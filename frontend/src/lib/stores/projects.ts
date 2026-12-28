// Projects for the sidebar, plus each expanded project's chats.
import { writable } from 'svelte/store';
import { listChats, listProjects, type ChatSession, type Project } from '$lib/api';

export const projects = writable<Project[]>([]);
export const projectsLoaded = writable(false);
export const projectsError = writable('');
/** project id -> its chats (loaded when the project is expanded in the sidebar). */
export const projectChats = writable<Record<string, ChatSession[]>>({});

let seq = 0;
export const refreshProjects = async () => {
	const mine = ++seq;
	try {
		const rows = await listProjects();
		if (mine !== seq) return;
		projects.set(rows ?? []);
		projectsError.set('');
	} catch (e) {
		if (mine === seq) projectsError.set((e as Error).message);
	} finally {
		if (mine === seq) projectsLoaded.set(true);
	}
};

export const refreshProjectChats = async (projectId: string) => {
	try {
		const rows = await listChats(undefined, false, projectId);
		// tolerate an API that ignores the filter: keep only this project's chats
		const mine = (rows ?? []).filter((c) => c.project_id === projectId);
		projectChats.update((m) => ({ ...m, [projectId]: mine }));
	} catch {
		/* keep what we had */
	}
};

export const patchProjectRow = (id: string, patch: Partial<Project>) =>
	projects.update((rows) => rows.map((r) => (r.id === id ? { ...r, ...patch } : r)));
