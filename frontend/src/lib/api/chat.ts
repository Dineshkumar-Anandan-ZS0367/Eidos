// Chat sessions (docs/FRONTEND_CONTRACTS.md, "Chat sessions"): stored by the Eidos API, answers streamed as SSE.
// Extended by docs/WORKSPACE_CONTRACTS.md (Agent P): projects, attachments, verification, pending files.
import {
	EidosApiError,
	detailOf,
	getEidosApiBase,
	postMultipart,
	qs,
	request,
	uploadForm
} from './index';
import type { Run, RunLite } from './runs';

export type ChatAttachment = {
	id: string;
	version_id: string;
	filename: string;
	pages: number | null;
	status: string | null;
	run: RunLite | null;
	/** The user message the file was sent with (null until a message is sent). */
	message_id?: string | null;
	frozen_at?: string | null;
};

/** Answer engine of a chat: `toc` = Standard (TOC-first search), `evidence` = Evidence agent (visual + graph,
 * cited claims). New chats get the Settings default (profile query.default_engine) when none is sent. */
export type ChatEngine = 'toc' | 'evidence';

export type ChatSession = {
	id: string;
	title: string | null;
	scope_version_id: string | null;
	scope_name?: string | null;
	pinned: boolean;
	archived: boolean;
	/** Protected: cannot be deleted, renamed, moved or archived until unlocked. */
	locked?: boolean;
	created_at: string;
	updated_at: string;
	last_message_preview?: string | null;
	project_id?: string | null;
	project_name?: string | null;
	attachments?: ChatAttachment[];
	engine?: ChatEngine;
	/** BOQ Copilot workbooks linked to the chat (GET /api/chats/{id} only): their stored rows, answers and evidence. */
	workbooks?: ChatWorkbook[];
};

/** A processed BOQ Copilot workbook linked to a chat (nothing re-processed; eidos.copilot.chat_context). */
export type ChatWorkbook = {
	workbook_id: string;
	filename: string;
	status: string;
	rows: number;
	answers: number;
	evidence: number;
	evidence_documents?: { version_id: string; filename: string; status: string; processed: boolean }[];
	missing?: string[];
	stale?: string[];
};
export type WorkbookLinkResult = {
	workbooks: ChatWorkbook[];
	unmatched: { filename: string; sha256: string; reason: string }[];
	messages: ChatMessage[];
};

export type ChatSourceLink = {
	vid: string;
	page: number;
	x0?: number | null;
	y0?: number | null;
	x1?: number | null;
	y1?: number | null;
	label?: string | null;
};

export type ChatSource = {
	n: number;
	title: string | null;
	doc_number: string | null;
	section_path: string[] | null;
	page_number: number | null;
	printed_label: string | null;
	view_label: string | null;
	object_type: string | null;
	snippet: string | null;
	uncertain: boolean;
	page_link: ChatSourceLink | null;
	graph_link: { vid: string; kind: string; id: string } | null;
	crop_url: string | null;
	/** Evidence engine only. */
	evidence_kind?: 'drawing_view' | 'page_image' | 'vision_observation' | 'table_row' | 'text' | string | null;
	basis?: 'drawing_shows' | 'text_states' | 'inferred' | null;
	channels?: string[] | null;
	thumb_url?: string | null;
	image_url?: string | null;
	handle?: string | null;
	status?: string | null;
};

/** An explicit drawing request (meta.drawing, backend eidos.rag.drawing_lookup): the decision and the exact page
 * images to show. status not_verified = nothing is presented as the drawing. */
export type ChatDrawing = {
	request_id: string;
	status: 'verified' | 'ambiguous' | 'not_verified';
	entity: string;
	evidence_type?: string | null;
	pages: {
		n: number;
		page_id: string;
		page_number: number;
		version_id: string | null;
		image_url: string;
		title: string | null;
		level: string | null;
	}[];
};

/** One step of the Evidence agent (SSE `step`, also stored in meta.evidence.steps). */
export type ChatStep = { n: number; tool: string; summary: string };

export type ChatMessageMeta = {
	intent?: string | null;
	latency_ms?: number | null;
	uncertain?: boolean | null;
	error?: string | null;
	question_used?: string | null;
	verification?: Verification | null;
	pending_files?: PendingFile[] | null;
	engine?: ChatEngine | null;
	/** The Evidence engine failed and the Standard engine answered (reason). */
	engine_fallback?: string | null;
	/** Explicit drawing request: the verified drawing (both engines). */
	drawing?: ChatDrawing | null;
	evidence?: {
		mode?: string | null;
		steps?: ChatStep[] | null;
		gate_ok?: boolean | null;
		turns?: number | null;
		forced_final?: boolean | null;
		insufficient_evidence?: boolean | null;
	} | null;
	[k: string]: unknown;
};

export type Verification = {
	verdict: 'supported' | 'partial' | 'unsupported' | 'skipped';
	notes?: string | null;
	model?: string | null;
};

/** `start.pending_files`: the contract does not fix the item shape, so both strings and objects are accepted. */
export type PendingFile =
	| string
	| { version_id?: string; filename?: string; status?: string; state?: string; pct?: number | null };

export type ChatMessage = {
	id: string;
	role: 'user' | 'assistant';
	content: string;
	sources: ChatSource[] | null;
	meta: ChatMessageMeta | null;
	created_at: string;
	/** User messages: the files sent with it. */
	attachments?: ChatAttachment[];
};

export type ChatDetail = ChatSession & { messages: ChatMessage[] };

const enc = encodeURIComponent;

/** `project_id`: a project id, or 'none' for chats outside any project; omit for every chat. */
export const listChats = (q?: string, archived = false, project_id?: string) =>
	request<ChatSession[]>(`/api/chats${qs({ q: q?.trim() || undefined, archived, project_id })}`);

export const createChat = (
	body: {
		title?: string;
		scope_version_id?: string | null;
		project_id?: string | null;
		engine?: ChatEngine;
	} = {}
) => request<ChatSession>('/api/chats', { method: 'POST', body: JSON.stringify(body) });

export const getChat = (id: string) => request<ChatDetail>(`/api/chats/${enc(id)}`);

export const updateChat = (
	id: string,
	patch: {
		title?: string;
		pinned?: boolean;
		archived?: boolean;
		locked?: boolean;
		scope_version_id?: string | null;
		/** "Move to project" (not listed in the contract's PATCH body). */
		project_id?: string | null;
		engine?: ChatEngine;
	}
) => request<ChatSession>(`/api/chats/${enc(id)}`, { method: 'PATCH', body: JSON.stringify(patch) });

export const deleteChat = (id: string) =>
	request<void>(`/api/chats/${enc(id)}`, { method: 'DELETE' });

// ------------------------------------------------------------------------------------------- workbooks
/** Spreadsheets dropped in a chat: matched by content to workbooks the BOQ Copilot already processed and linked
 * with their stored context; unmatched files are reported (never processed automatically). */
export const uploadChatWorkbooks = (chatId: string, files: File[], onProgress?: (fraction: number) => void) =>
	postMultipart<WorkbookLinkResult>(`/api/chats/${enc(chatId)}/workbooks`, uploadForm(files, {}), onProgress);

export const linkChatWorkbook = (chatId: string, workbookId: string) =>
	request<WorkbookLinkResult>(`/api/chats/${enc(chatId)}/workbooks/link`, {
		method: 'POST',
		body: JSON.stringify({ workbook_id: workbookId })
	});

export const unlinkChatWorkbook = (chatId: string, workbookId: string) =>
	request<void>(`/api/chats/${enc(chatId)}/workbooks/${enc(workbookId)}`, { method: 'DELETE' });

// ------------------------------------------------------------------------------------------- attachments
export type AttachmentUploadResult = { attachments: ChatAttachment[]; runs: Run[] };

/** Upload files into a chat: registers them, attaches them, links them to the chat's project, starts runs. */
export const uploadChatAttachments = (
	chatId: string,
	files: File[],
	opts: { combine_images?: boolean } = {},
	onProgress?: (fraction: number) => void
) =>
	postMultipart<AttachmentUploadResult>(
		`/api/chats/${enc(chatId)}/attachments`,
		uploadForm(files, { combine_images: opts.combine_images }),
		onProgress
	);

/** Attach documents that are already in the library (no upload, no new run). */
export const linkChatAttachments = (chatId: string, versionIds: string[]) =>
	request<AttachmentUploadResult>(`/api/chats/${enc(chatId)}/attachments/link`, {
		method: 'POST',
		body: JSON.stringify({ version_ids: versionIds })
	});

export const deleteChatAttachment = (chatId: string, attachmentId: string) =>
	request<void>(`/api/chats/${enc(chatId)}/attachments/${enc(attachmentId)}`, { method: 'DELETE' });

// ------------------------------------------------------------------------------------------- streaming
export type ChatStreamHandlers = {
	start?: (d: {
		user_message_id: string;
		assistant_message_id: string;
		pending_files?: PendingFile[] | null;
	}) => void;
	/** Evidence engine: one event per agent step, before the deltas. */
	step?: (d: ChatStep) => void;
	delta?: (d: { text: string }) => void;
	sources?: (d: { sources: ChatSource[] }) => void;
	verification?: (d: Verification) => void;
	done?: (d: { message: ChatMessage | null; title: string | null }) => void;
	error?: (d: { detail: string }) => void;
};

/** Parse a text/event-stream body and dispatch `event:` blocks to the handlers. */
const consumeSse = async (res: Response, h: ChatStreamHandlers) => {
	if (!res.body) throw new EidosApiError(res.status, 'Empty response');
	const reader = res.body.getReader();
	const decoder = new TextDecoder();
	let buf = '';
	const dispatch = (block: string) => {
		let event = 'message';
		const data: string[] = [];
		for (const raw of block.split('\n')) {
			const line = raw.endsWith('\r') ? raw.slice(0, -1) : raw;
			if (!line || line.startsWith(':')) continue;
			const i = line.indexOf(':');
			const field = i < 0 ? line : line.slice(0, i);
			const value = i < 0 ? '' : line.slice(i + 1).replace(/^ /, '');
			if (field === 'event') event = value;
			else if (field === 'data') data.push(value);
		}
		if (!data.length) return;
		let payload: unknown;
		try {
			payload = JSON.parse(data.join('\n'));
		} catch {
			payload = { text: data.join('\n') };
		}
		const fn = (h as Record<string, ((d: unknown) => void) | undefined>)[event];
		fn?.(payload);
	};
	for (;;) {
		const { value, done } = await reader.read();
		if (done) break;
		buf += decoder.decode(value, { stream: true });
		buf = buf.replace(/\r\n/g, '\n');
		let cut: number;
		while ((cut = buf.indexOf('\n\n')) >= 0) {
			dispatch(buf.slice(0, cut));
			buf = buf.slice(cut + 2);
		}
	}
	buf += decoder.decode();
	if (buf.trim()) dispatch(buf);
};

const stream = async (path: string, body: unknown, h: ChatStreamHandlers, signal?: AbortSignal) => {
	const base = getEidosApiBase();
	let res: Response;
	try {
		res = await fetch(`${base}${path}`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
			body: JSON.stringify(body ?? {}),
			signal
		});
	} catch (e) {
		if ((e as Error).name === 'AbortError') throw e;
		throw new EidosApiError(0, `Cannot reach the Eidos API at ${base}`);
	}
	if (!res.ok) {
		let msg = `${res.status} ${res.statusText}`;
		try {
			msg = detailOf(await res.json(), msg);
		} catch {
			/* not JSON */
		}
		throw new EidosApiError(res.status, msg);
	}
	await consumeSse(res, h);
};

/** Ask a question in a chat; the answer streams to the handlers. Abort with `signal` (Stop button). */
export const sendChatMessage = (
	chatId: string,
	/** engine: this message only (None/absent = the chat's engine). The chat view always sends it. */
	body: { content: string; scope_version_id?: string | null; use_llm?: boolean; engine?: ChatEngine },
	h: ChatStreamHandlers,
	signal?: AbortSignal
) => stream(`/api/chats/${enc(chatId)}/messages`, body, h, signal);

/** Re-answer an assistant message (the stream replaces it). `body.engine`: this answer only. */
export const regenerateChatMessage = (
	chatId: string,
	messageId: string,
	h: ChatStreamHandlers,
	signal?: AbortSignal,
	body: { engine?: ChatEngine; scope_version_id?: string | null } = {}
) => stream(`/api/chats/${enc(chatId)}/messages/${enc(messageId)}/regenerate`, body, h, signal);

/** "Delete all chats" (Settings). Default: chats not in a project; includeProjects: every chat. Audited. */
export const deleteAllChats = (includeProjects = false) =>
	request<{ deleted: number }>(
		`/api/chats?confirm=true${includeProjects ? '&include_projects=true' : ''}`,
		{ method: 'DELETE' }
	);

// ------------------------------------------------------------------------------------------- evidence engine
export type EvidenceIndexResult = {
	runs: Run[];
	conflicts: { version_id: string; detail: string }[];
};

/** "Build visual index": starts the `evidence` run (visual index, domains, knowledge base) for the chat's
 * processed documents. 409 when every document already has an open run. */
export const startEvidenceIndex = (chatId: string) =>
	request<EvidenceIndexResult>(`/api/chats/${enc(chatId)}/evidence-index`, { method: 'POST' });

export type EvidenceCoverage = {
	document_version_id: string;
	pages_total: number;
	visual?: { units?: number; pages_with_page_image?: number } | null;
	[k: string]: unknown;
};

/** Evidence coverage of one version; null when the endpoint is not available (404) or fails. */
export const getEvidenceCoverage = async (vid: string): Promise<EvidenceCoverage | null> => {
	try {
		return await request<EvidenceCoverage>(`/api/versions/${enc(vid)}/evidence-coverage?max_list=0`);
	} catch {
		return null;
	}
};
