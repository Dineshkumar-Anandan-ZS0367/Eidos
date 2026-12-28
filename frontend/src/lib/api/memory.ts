// Agent memory (docs/MEMORY_CONTRACTS.md, package C): short notes on HOW to find or read things, reviewed in
// Admin → Memory. Memory is never evidence and never a value: agents read it, never cite it.
import { request } from './index';

export type MemoryScopeKind = 'pack' | 'template' | 'user' | 'global' | 'thread';
export type MemoryStatus = 'proposed' | 'active' | 'rejected' | 'disabled';
export type MemoryAction = 'approve' | 'reject' | 'disable' | 'enable' | 'edit';

export type MemoryHistoryItem = {
	version: number;
	at: string;
	actor: string;
	action: string;
	status: MemoryStatus | string;
	comment?: string;
	/** edit: the content before the edit. */
	previous?: string;
};

export type MemoryEntry = {
	id: string;
	scope_kind: MemoryScopeKind;
	scope_key: string;
	/** Document title / filename (pack), workbook filename(s) (template), "Global", … */
	scope_label?: string | null;
	topic: string;
	content: string;
	status: MemoryStatus;
	/** kind: agent_proposal | hitl_schema | hitl_correction | alias | admin | system | conversation */
	source: { kind?: string; refs?: Record<string, unknown>; reason_code?: string; [k: string]: unknown };
	created_by: string | null;
	reviewed_by: string | null;
	review_comment: string | null;
	hits: number;
	version: number;
	history: MemoryHistoryItem[];
	created_at: string | null;
	updated_at: string | null;
	reviewed_at: string | null;
};

export type MemoryScope = {
	kind: MemoryScopeKind;
	key: string;
	label: string | null;
	counts: Record<MemoryStatus, number>;
};

export type MemoryPreview = {
	/** memory.enabled in the profile: when false agents read nothing right now. */
	enabled: boolean;
	scopes: { kind: MemoryScopeKind; key: string; label: string | null }[];
	/** "/memories/<kind>/AGENTS.md" (and overflow topic files) -> text. */
	files: Record<string, string>;
	/** "none" when no active note applies. */
	version: string;
};

export type MemoryListParams = {
	scope_kind?: string;
	scope_key?: string;
	status?: string;
	q?: string;
	limit?: number;
	offset?: number;
};

const enc = encodeURIComponent;
const M = '/api/memory';

const qs = (p: Record<string, unknown>) => {
	const sp = new URLSearchParams();
	for (const [k, v] of Object.entries(p)) {
		if (Array.isArray(v)) {
			for (const x of v) if (x) sp.append(k, String(x));
		} else if (v !== undefined && v !== null && v !== '') {
			sp.set(k, String(v));
		}
	}
	return sp.size ? `?${sp}` : '';
};

export const listMemory = (p: MemoryListParams = {}) =>
	request<{ total: number; items: MemoryEntry[] }>(`${M}/entries${qs(p)}`);

export const getMemory = (id: string) => request<MemoryEntry>(`${M}/entries/${enc(id)}`);

/** Admin note (active at once). A template scope may be named by `workbook_id` instead of its signature. */
export const createMemory = (body: {
	scope_kind: Exclude<MemoryScopeKind, 'thread'>;
	scope_key?: string;
	workbook_id?: string;
	topic?: string;
	content: string;
}) => request<MemoryEntry>(`${M}/entries`, { method: 'POST', body: JSON.stringify(body) });

export const reviewMemory = (
	id: string,
	body: { action: MemoryAction; comment?: string; content?: string; topic?: string }
) => request<MemoryEntry>(`${M}/entries/${enc(id)}/review`, { method: 'POST', body: JSON.stringify(body) });

/** Exactly what an agent reads for these documents / workbook / user. */
export const previewMemory = (
	p: { version_id?: string[]; header_signature?: string; workbook_id?: string; user?: string } = {}
) => request<MemoryPreview>(`${M}/preview${qs(p)}`);

export const listMemoryScopes = () => request<MemoryScope[]>(`${M}/scopes`);

export const MEMORY_SCOPE_LABEL: Record<MemoryScopeKind, string> = {
	pack: 'Document',
	template: 'Workbook template',
	user: 'User',
	global: 'Global',
	thread: 'Conversation'
};

export const MEMORY_SOURCE_LABEL: Record<string, string> = {
	agent_proposal: 'Agent proposal',
	hitl_schema: 'Schema',
	hitl_correction: 'Correction',
	alias: 'Alias',
	admin: 'Admin',
	system: 'System',
	conversation: 'Conversation'
};
