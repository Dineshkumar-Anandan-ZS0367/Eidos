// One app-wide confirmation dialog: `if (await confirmAction({...})) …`. Rendered by GlobalConfirm in the layout.
import { writable } from 'svelte/store';

export type ConfirmRequest = {
	title: string;
	message?: string;
	confirmLabel?: string;
	danger?: boolean;
};

type Pending = ConfirmRequest & { resolve: (ok: boolean) => void };

export const confirmState = writable<Pending | null>(null);

export const confirmAction = (req: ConfirmRequest): Promise<boolean> =>
	new Promise((resolve) => {
		confirmState.update((prev) => {
			prev?.resolve(false);
			return { ...req, resolve };
		});
	});
