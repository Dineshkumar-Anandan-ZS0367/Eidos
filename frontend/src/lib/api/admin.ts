// Admin (docs/WORKSPACE_CONTRACTS.md, Agent P): the AI model per role and the processing switches.
import { request } from './index';

export type ModelRole =
	| 'reasoning'
	| 'vision'
	| 'verifier'
	| 'docling'
	| 'embedding'
	/** ColQwen late-interaction page / drawing-view embeddings (Evidence RAG visual index). */
	| 'visual_embedding'
	/** Optional small (<= 9B) domain classifier. */
	| 'classifier';
export type ApiStyle = 'openai_chat' | 'anthropic_messages' | 'docling_serve' | 'fastembed' | 'colqwen_pooling';
/** Where a value comes from: saved in Admin > .env > seed default. */
export type ValueSource = 'admin' | 'env' | 'seed';

export type ModelParams = {
	temperature?: number | null;
	max_tokens?: number | null;
	extra_body?: Record<string, unknown> | null;
	/** classifier role: declared model size in billions of parameters (at most 9). */
	model_size_b?: number | null;
	/** visual_embedding role: vector dimension (320 for ColQwen). Read-only. */
	dim?: number | null;
	[k: string]: unknown;
};

export type ModelConfig = {
	role: ModelRole;
	provider_key: string;
	api_style: ApiStyle;
	base_url: string | null;
	model: string | null;
	has_api_key: boolean;
	api_key_source: 'admin' | 'env' | 'none';
	params: ModelParams | null;
	timeout_s: number | null;
	max_concurrency: number | null;
	enabled: boolean;
	supports_vision: boolean;
	sources: Record<string, ValueSource> | null;
	/** Not in the contract: the API marks embedding read-only and says whether the role has a row. */
	read_only?: boolean;
	configured?: boolean;
};

export type ModelUpdate = {
	api_style?: ApiStyle;
	base_url?: string | null;
	model?: string | null;
	params?: ModelParams;
	timeout_s?: number | null;
	max_concurrency?: number | null;
	enabled?: boolean;
	supports_vision?: boolean;
	/** Write-only. */
	api_key?: string;
	clear_api_key?: boolean;
};

export type ModelTestResult = {
	ok: boolean;
	latency_ms: number | null;
	detail: string | null;
	model_reply?: string | null;
	/** classifier role: model size missing or above 9B. */
	warning?: string | null;
	/** visual_embedding role: vectors returned for a short text and a tiny image. */
	vectors?: { text: number; image: number; dim: number } | null;
};

export type AdminSettings = {
	vision_extraction: boolean;
	/** Docling Serve VLM pipeline (Granite Docling) for drawing / datasheet pages. */
	docling_vlm_pipeline?: boolean;
	docling_vlm_preset?: string;
	/** Granite Docling for drawing/datasheet pages only, or for every page. */
	docling_vlm_scope?: 'drawings' | 'all';
	cross_model_confirmation: { extraction: boolean; chat: boolean };
	chat_use_llm: boolean;
	workers: number;
	docling_concurrency: number;
	/** Parallel API calls per model (stored on the model, like its "max concurrent requests"). */
	vision_concurrency?: number | null;
	verifier_concurrency?: number | null;
	reasoning_concurrency?: number | null;
	visual_embedding_concurrency?: number | null;
	classifier_concurrency?: number | null;
	/** Evidence RAG: index page images and drawing views with ColQwen (background `evidence` runs). */
	visual_indexing?: boolean;
	/** Answer engine of new chats: standard (TOC-routed) or evidence (agent over text + graph + visual). */
	default_chat_engine?: 'toc' | 'evidence';
	/** Evidence engine answer pipeline (profile rag.pipeline): v1 agent-led search, v2 plan + fan-out + consolidation. */
	evidence_pipeline?: 'v1' | 'v2';
	/** Agent memory: the profile `memory` block (missing keys = code defaults). Send only what changed. */
	memory?: MemorySettings;
};

export type MemorySettings = {
	enabled: boolean;
	agent_proposals: boolean;
	auto_activate_from_hitl: boolean;
	max_entry_chars: number;
	max_chars_per_scope: number;
	max_proposals_per_answer: number;
	conversation: { enabled: boolean };
	copilot: {
		plan_hints: boolean;
		learn_from_schema: boolean;
		learn_from_corrections: boolean;
		learn_from_aliases: boolean;
	};
};

/** PUT body: every memory field optional (partial update of the profile block). */
export type AdminSettingsUpdate = Omit<Partial<AdminSettings>, 'memory'> & {
	memory?: Partial<Omit<MemorySettings, 'conversation' | 'copilot'>> & {
		conversation?: Partial<MemorySettings['conversation']>;
		copilot?: Partial<MemorySettings['copilot']>;
	};
};

const enc = encodeURIComponent;

export const getModels = () => request<ModelConfig[]>('/api/admin/models');
export const saveModel = (role: ModelRole, body: ModelUpdate) =>
	request<ModelConfig>(`/api/admin/models/${enc(role)}`, { method: 'PUT', body: JSON.stringify(body) });
export const testModel = (role: ModelRole) =>
	request<ModelTestResult>(`/api/admin/models/${enc(role)}/test`, { method: 'POST' });

export const getAdminSettings = () => request<AdminSettings>('/api/admin/settings');
export type DoclingPreset = { id: string; name: string; description?: string | null };
export const getDoclingPresets = () =>
	request<{ reachable: boolean; default: string | null; presets: DoclingPreset[]; error?: string }>(
		'/api/admin/docling/presets'
	);
export const saveAdminSettings = (body: AdminSettingsUpdate) =>
	request<AdminSettings>('/api/admin/settings', { method: 'PUT', body: JSON.stringify(body) });

export const ROLE_LABEL: Record<ModelRole, string> = {
	reasoning: 'Reasoning',
	vision: 'Vision extraction',
	verifier: 'Cross-model confirmation',
	docling: 'Docling',
	embedding: 'Embeddings',
	visual_embedding: 'Visual embedding (ColQwen)',
	classifier: 'Domain classifier'
};

// ------------------------------------------------------------------------------------------- audit
/** One audit record: who did what, when, from which browser (GET /api/admin/audit). */
export type AuditEntry = {
	id: string;
	at: string | null;
	actor: string;
	action: string;
	target_kind: string | null;
	target_id: string | null;
	summary: string;
	details: Record<string, unknown>;
	client: { ip?: string | null; user_agent?: string | null };
};

/** action: exact ("chat.delete") or a prefix with * ("chat.*"); before: ISO time for paging. */
export const listAudit = (p: { action?: string; q?: string; limit?: number; before?: string } = {}) => {
	const sp = new URLSearchParams();
	for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== '') sp.set(k, String(v));
	return request<AuditEntry[]>(`/api/admin/audit${sp.size ? `?${sp}` : ''}`);
};
