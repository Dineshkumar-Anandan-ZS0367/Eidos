// Minimal text helper: `$i18n.t('Upload {{n}} file(s)', { n: 3 })`. English only for now; the store keeps the
// call sites ready for real translations later.
import { readable } from 'svelte/store';

const interpolate = (text: string, vars?: Record<string, unknown>) =>
	vars ? text.replace(/\{\{\s*(\w+)\s*\}\}/g, (_, k) => String(vars[k] ?? '')) : text;

export const i18n = readable({ t: (key: string, vars?: Record<string, unknown>) => interpolate(key, vars) });
