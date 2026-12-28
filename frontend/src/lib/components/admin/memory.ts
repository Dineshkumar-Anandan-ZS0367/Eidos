// Admin → Memory helpers: status tones reuse the shared badge tones (components/eidos/util TONE_CLASS).
import type { MemoryAction, MemoryStatus } from '$lib/api/memory';
import type { Tone } from '$lib/components/eidos/util';

export const STATUS_TONE: Record<MemoryStatus, Tone> = {
	proposed: 'amber',
	active: 'green',
	disabled: 'gray',
	rejected: 'red'
};

/** Review actions offered per status (the server's transition table decides; 409 otherwise). */
export const ACTIONS_FOR: Record<MemoryStatus, Exclude<MemoryAction, 'edit'>[]> = {
	proposed: ['approve', 'reject'],
	active: ['disable'],
	disabled: ['enable'],
	rejected: ['approve']
};

export const EDITABLE: MemoryStatus[] = ['proposed', 'active', 'disabled'];

export const ACTION_LABEL: Record<MemoryAction, string> = {
	approve: 'Approve',
	reject: 'Reject',
	disable: 'Disable',
	enable: 'Enable',
	edit: 'Edit'
};
