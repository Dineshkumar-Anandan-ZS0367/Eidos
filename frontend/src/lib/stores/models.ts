// The model behind chat answers, for the "Reasoning: <model>" badge (from Admin).
import { writable } from 'svelte/store';
import { getModels, type ModelConfig } from '$lib/api';

export const models = writable<ModelConfig[] | null>(null);

let loading: Promise<void> | null = null;
export const loadModels = (force = false) => {
	if (loading && !force) return loading;
	loading = getModels()
		.then((m) => models.set(m ?? []))
		.catch(() => {
			loading = null;
			models.set([]);
		});
	return loading;
};
