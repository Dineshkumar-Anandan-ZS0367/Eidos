// Tiny toast notifications (rendered by components/ui/Toaster.svelte).
import { writable } from 'svelte/store';

export type ToastKind = 'success' | 'error' | 'info';
export type Toast = { id: number; kind: ToastKind; text: string };

export const toasts = writable<Toast[]>([]);
let next = 1;

const push = (kind: ToastKind, text: string, ms = kind === 'error' ? 6000 : 3500) => {
	const id = next++;
	toasts.update((t) => [...t.slice(-4), { id, kind, text }]);
	setTimeout(() => dismiss(id), ms);
	return id;
};

export const dismiss = (id: number) => toasts.update((t) => t.filter((x) => x.id !== id));

export const toast = {
	success: (text: string) => push('success', text),
	error: (text: string) => push('error', text),
	info: (text: string) => push('info', text)
};
