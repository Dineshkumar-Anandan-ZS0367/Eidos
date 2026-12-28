// Theme: system / light / dark, saved in localStorage['eidos.theme'] and applied as <html class="dark">.
import { writable } from 'svelte/store';

export type ThemeChoice = 'system' | 'light' | 'dark';
const KEY = 'eidos.theme';

const read = (): ThemeChoice => {
	try {
		const t = localStorage.getItem(KEY);
		return t === 'light' || t === 'dark' ? t : 'system';
	} catch {
		return 'system';
	}
};

export const theme = writable<ThemeChoice>(typeof localStorage === 'undefined' ? 'system' : read());

const media = () =>
	typeof window !== 'undefined' ? window.matchMedia('(prefers-color-scheme: dark)') : null;

export const applyTheme = (t: ThemeChoice) => {
	if (typeof document === 'undefined') return;
	const dark = t === 'dark' || (t === 'system' && !!media()?.matches);
	document.documentElement.classList.toggle('dark', dark);
};

export const setTheme = (t: ThemeChoice) => {
	try {
		if (t === 'system') localStorage.removeItem(KEY);
		else localStorage.setItem(KEY, t);
	} catch {
		/* ignore */
	}
	theme.set(t);
	applyTheme(t);
};

/** Follow the OS setting while the choice is "system". Returns an unsubscribe function. */
export const watchSystemTheme = (): (() => void) => {
	const m = media();
	if (!m) return () => {};
	let current: ThemeChoice = 'system';
	const unsub = theme.subscribe((t) => (current = t));
	const onChange = () => current === 'system' && applyTheme('system');
	m.addEventListener('change', onChange);
	return () => {
		unsub();
		m.removeEventListener('change', onChange);
	};
};
