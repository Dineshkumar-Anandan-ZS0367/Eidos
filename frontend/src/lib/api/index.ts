// Eidos API client (docs/FRONTEND_CONTRACTS.md). The single place that knows Eidos URLs and payload shapes.
// Base URL: localStorage['eidos.apiUrl'] if set (Settings); otherwise the app's own origin. The app is always
// served either by the Eidos API itself (make api, any port) or by Vite dev, which proxies /api to the API.
import { writable } from 'svelte/store';
import type { Run } from './runs';

// ------------------------------------------------------------------------------------------- base URL
export const EIDOS_API_URL_KEY = 'eidos.apiUrl';

export const defaultEidosApiBase = (): string => {
	if (typeof location === 'undefined') return 'http://localhost:8600';
	return location.origin;
};

const readStoredBase = (): string => {
	try {
		return (localStorage.getItem(EIDOS_API_URL_KEY) ?? '').trim();
	} catch {
		return '';
	}
};

const clean = (u: string) => u.trim().replace(/\/+$/, '');

/** Reactive copy of the effective base URL (for the settings popover and anything that shows it). */
export const eidosApiBase = writable<string>(clean(readStoredBase() || defaultEidosApiBase()));

export const getEidosApiBase = (): string => clean(readStoredBase() || defaultEidosApiBase());

/** Persist a custom base URL; an empty value goes back to the default. */
export const setEidosApiBase = (url: string | null): string => {
	try {
		if (url && url.trim()) localStorage.setItem(EIDOS_API_URL_KEY, clean(url));
		else localStorage.removeItem(EIDOS_API_URL_KEY);
	} catch {
		/* storage unavailable: the default stays in use */
	}
	const base = getEidosApiBase();
	eidosApiBase.set(base);
	return base;
};

/** URLs returned by the API may be relative ("/api/pages/…"); make them absolute against the API base. */
export const resolveEidosUrl = (u: string | null | undefined): string | null => {
	if (!u) return null;
	if (/^(https?:|data:|blob:)/i.test(u)) return u;
	return `${getEidosApiBase()}${u.startsWith('/') ? '' : '/'}${u}`;
};

// ------------------------------------------------------------------------------------------- errors
export class EidosApiError extends Error {
	status: number;
	constructor(status: number, message: string) {
		super(message);
		this.status = status;
		this.name = 'EidosApiError';
	}
}

export const detailOf = (j: unknown, fallback: string): string => {
	if (j && typeof j === 'object' && 'detail' in j) {
		const d = (j as { detail: unknown }).detail;
		if (typeof d === 'string') return d;
		if (Array.isArray(d))
			return d
				.map((x) => (x && typeof x === 'object' && 'msg' in x ? String(x.msg) : JSON.stringify(x)))
				.join('; ');
		return JSON.stringify(d);
	}
	return fallback;
};

export async function request<T>(path: string, init: RequestInit = {}, baseOverride?: string): Promise<T> {
	const base = baseOverride ? clean(baseOverride) : getEidosApiBase();
	const headers: Record<string, string> = { Accept: 'application/json' };
	if (init.body && !(init.body instanceof FormData)) headers['Content-Type'] = 'application/json';
	let res: Response;
	try {
		res = await fetch(`${base}${path}`, {
			...init,
			headers: { ...headers, ...((init.headers as Record<string, string>) ?? {}) }
		});
	} catch {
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
	if (res.status === 204) return undefined as T;
	const text = await res.text();
	return (text ? JSON.parse(text) : undefined) as T;
}

export const qs = (params: Record<string, string | number | boolean | null | undefined>): string => {
	const sp = new URLSearchParams();
	for (const [k, v] of Object.entries(params)) {
		if (v !== null && v !== undefined && v !== '') sp.set(k, String(v));
	}
	const s = sp.toString();
	return s ? `?${s}` : '';
};

const enc = encodeURIComponent;

// ------------------------------------------------------------------------------------------- meta
export type StageDef = { name: string; order: number; label: string };

export type EidosConfig = {
	streamlit_url: string;
	webui_url: string;
	stages: StageDef[];
	presets: Record<string, string[]>; // full / toc / extract
	upload: { accept: string[]; max_mb: number };
	/** The assistant persona's name (default "Roddy"; .env EIDOS_ASSISTANT_NAME). */
	assistant_name?: string;
};

export type EidosHealth = {
	ok: boolean;
	db: boolean;
	qdrant: boolean;
	docling: { url: string; ok: boolean };
	version: string;
};

/** `base` lets the settings popover test a URL before saving it. */
export const getHealth = (base?: string) => request<EidosHealth>('/api/health', {}, base);
export const getConfig = () => request<EidosConfig>('/api/config');

export const DEFAULT_ACCEPT = ['.pdf', '.png', '.jpg', '.jpeg', '.tif', '.tiff'];

// ------------------------------------------------------------------------------------------- documents
export type JobState = 'running' | 'done' | 'failed' | 'cancelled';

export type DocProgress = {
	done_stages: number;
	total_stages: number;
	current_stage: string | null;
	failed_stages: string[];
	pct: number;
};

export type DocumentRow = {
	version_id: string;
	document_id: string;
	filename: string;
	title: string | null;
	pages: number | null;
	status: string;
	created_at: string;
	progress: DocProgress | null;
	job: { id: string; state: JobState } | null;
	/** Latest pipeline run (WORKSPACE_CONTRACTS, Agent R). */
	run?: Run | null;
	/** Set when a run froze this version (input locked). */
	frozen_at?: string | null;
};

export type StageState = 'pending' | 'running' | 'done' | 'failed' | 'stale';

export type StageRow = {
	name: string;
	order: number;
	label: string;
	state: StageState;
	counts: Record<string, unknown> | null;
	seconds: number | null;
	pages_done: number | null;
	pages_failed: number | null;
	message: string | null;
};

export type Coverage = {
	complete: number;
	partial: number;
	failed: number;
	words_total: number;
	residual_words: number;
};

export type DocumentDetail = {
	version_id: string;
	filename: string;
	title: string | null;
	pages: number | null;
	status: string;
	created_at: string;
	stages: StageRow[];
	coverage: Coverage | null;
	review_open: number;
	graph: { stored_edges: number; structural_edges: number } | null;
	job: Job | null;
	run?: Run | null;
	frozen_at?: string | null;
};

export type ProcessChoice = 'none' | 'toc' | 'full';

export type UploadOptions = {
	combine_images?: boolean;
	title?: string;
	process?: ProcessChoice;
	page_offset?: number;
};

export type UploadResult = {
	documents: { version_id: string; filename: string; pages: number; duplicate: boolean }[];
	jobs: { id: string; version_id: string }[];
};

export type ProcessPreset = 'full' | 'toc' | 'extract' | 'retry' | 'evidence';

export type ProcessRequest = {
	preset?: ProcessPreset;
	stages?: string[];
	pages?: string;
	force?: boolean;
	workers?: number;
};

export const listDocuments = () => request<DocumentRow[]>('/api/documents');
export const getDocument = (vid: string) => request<DocumentDetail>(`/api/documents/${enc(vid)}`);
export const deleteDocument = (vid: string) =>
	request<void>(`/api/documents/${enc(vid)}`, { method: 'DELETE' });
export const processDocument = (vid: string, body: ProcessRequest) =>
	request<{ job_id: string }>(`/api/documents/${enc(vid)}/process`, {
		method: 'POST',
		body: JSON.stringify(body)
	});

/**
 * POST a multipart form with upload progress (XMLHttpRequest: fetch has no upload progress).
 * onProgress gets a 0..1 fraction of bytes sent. Used by documents, project files and chat attachments.
 */
export const postMultipart = <T>(
	path: string,
	form: FormData,
	onProgress?: (fraction: number) => void
): { promise: Promise<T>; abort: () => void } => {
	const base = getEidosApiBase();
	const xhr = new XMLHttpRequest();
	const promise = new Promise<T>((resolve, reject) => {
		xhr.open('POST', `${base}${path}`);
		xhr.setRequestHeader('Accept', 'application/json');
		xhr.upload.onprogress = (e) => {
			if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
		};
		xhr.onload = () => {
			let body: unknown = null;
			try {
				body = xhr.responseText ? JSON.parse(xhr.responseText) : null;
			} catch {
				body = null;
			}
			if (xhr.status >= 200 && xhr.status < 300) {
				onProgress?.(1);
				resolve(body as T);
			} else {
				reject(
					new EidosApiError(
						xhr.status,
						detailOf(body, `${xhr.status} ${xhr.statusText || 'Upload failed'}`)
					)
				);
			}
		};
		xhr.onerror = () => reject(new EidosApiError(0, `Cannot reach the Eidos API at ${base}`));
		xhr.onabort = () => reject(new EidosApiError(0, 'Upload cancelled'));
		xhr.send(form);
	});
	return { promise, abort: () => xhr.abort() };
};

/** The multipart fields shared by POST /api/documents, project files and chat attachments. */
export const uploadForm = (files: File[], opts: UploadOptions = {}): FormData => {
	const form = new FormData();
	for (const f of files) form.append('files', f, f.name);
	form.append('combine_images', opts.combine_images ? 'true' : 'false');
	if (opts.title && opts.title.trim()) form.append('title', opts.title.trim());
	if (opts.process) form.append('process', opts.process);
	if (opts.page_offset) form.append('page_offset', String(opts.page_offset));
	return form;
};

export const uploadDocuments = (
	files: File[],
	opts: UploadOptions,
	onProgress?: (fraction: number) => void
) =>
	postMultipart<UploadResult>(
		'/api/documents',
		uploadForm(files, { ...opts, process: opts.process ?? 'full' }),
		onProgress
	);

// ------------------------------------------------------------------------------------------- jobs
export type Job = {
	id: string;
	version_id: string | null;
	label: string | null;
	state: JobState;
	started_at: string | null;
	finished_at: string | null;
	exit_code: number | null;
	command: string | null;
	log_tail?: string[];
};

/** Newest first. Accepts a bare list or {jobs: [...]} from the API. */
export const listJobs = async (versionId?: string): Promise<Job[]> => {
	const r = await request<Job[] | { jobs: Job[] }>(`/api/jobs${qs({ version_id: versionId })}`);
	return Array.isArray(r) ? r : (r?.jobs ?? []);
};
export const getJob = (id: string) => request<Job>(`/api/jobs/${enc(id)}`);
export const cancelJob = (id: string) =>
	request<{ ok: boolean }>(`/api/jobs/${enc(id)}/cancel`, { method: 'POST' });

// ------------------------------------------------------------------------------------------- pages
/** Normalised, top-left origin. */
export type BBox = { x0: number; y0: number; x1: number; y1: number };

export type PageSummary = {
	page_id: string;
	page_number: number;
	printed_label: string | null;
	family: string | null;
	toc_title: string | null;
	thumb_url: string | null;
};

export type PageRegion = {
	id: string;
	region_type: string;
	region_subtype: string | null;
	label: string | null;
	bbox: BBox | null;
	parent_id: string | null;
};

export type PageDetail = {
	page_id: string;
	version_id: string;
	page_number: number;
	printed_label: string | null;
	width: number | null;
	height: number | null;
	family: string | null;
	toc_path: { id: string; title: string | null; doc_number: string | null }[];
	regions: PageRegion[];
};

export const listPages = (vid: string, offset = 0, limit = 60) =>
	request<PageSummary[]>(`/api/documents/${enc(vid)}/pages${qs({ offset, limit })}`);
export const getPage = (pageId: string) => request<PageDetail>(`/api/pages/${enc(pageId)}`);

export const pageImageUrl = (pageId: string, maxSide = 1600) =>
	`${getEidosApiBase()}/api/pages/${enc(pageId)}/image${qs({ max_side: maxSide })}`;

export const pageCropUrl = (pageId: string, bbox: BBox, maxSide = 700) =>
	`${getEidosApiBase()}/api/pages/${enc(pageId)}/crop${qs({
		x0: bbox.x0,
		y0: bbox.y0,
		x1: bbox.x1,
		y1: bbox.y1,
		max_side: maxSide
	})}`;

/** page_number -> page summary. Page numbers are 1-based and normally contiguous, so try offset = n-1 first. */
export const findPageByNumber = async (
	vid: string,
	pageNumber: number
): Promise<PageSummary | null> => {
	const direct = await listPages(vid, Math.max(0, pageNumber - 1), 1);
	if (direct?.[0]?.page_number === pageNumber) return direct[0];
	const around = await listPages(vid, Math.max(0, pageNumber - 31), 60);
	const hit = around.find((p) => p.page_number === pageNumber);
	if (hit) return hit;
	// last resort: walk the list (small documents, or numbering with gaps)
	for (let off = 0; off < 100000; off += 200) {
		const chunk = await listPages(vid, off, 200);
		const h = chunk.find((p) => p.page_number === pageNumber);
		if (h) return h;
		if (chunk.length < 200) break;
	}
	return null;
};

// ------------------------------------------------------------------------------------------- graph
export type KgNode = {
	id: string;
	kind: string;
	group: string;
	name: string;
	full_name?: string | null;
	detail?: string | null;
	page_number?: number | null;
	page_id?: string | null;
	bbox?: BBox | null;
	// "+N more" stub fields (client side, see components/eidos/graph/kg.ts)
	parent?: string;
	rel_type?: string;
	dir?: 'in' | 'out';
	offset?: number;
	[k: string]: unknown;
};

export type KgEdge = {
	id: string;
	source: string;
	target: string;
	rel_type: string;
	tier: string | null;
	status: string | null;
	confidence: number | null;
	origin: string | null;
	family: string | null;
};

export type KgMore = {
	rel_type: string;
	dir: 'in' | 'out';
	remaining: number;
	offset: number;
	other_kind: string | null;
};

export type KgResult = { nodes: KgNode[]; edges: KgEdge[]; more: KgMore[] };

export type KgSearchHit = {
	kind: string;
	id: string;
	label: string;
	detail: string | null;
	page_number: number | null;
};

export type KgExpandRequest = {
	node_id: string;
	kind: string;
	mode: 'primary' | 'group';
	rel_type?: string;
	dir?: 'in' | 'out';
	limit?: number;
	offset?: number;
	families?: string[];
};

export type KgRelation = {
	rel_type: string;
	dir: 'in' | 'out';
	family: string;
	other_kind: string;
	total: number;
};

export type KgNodeCard = KgNode & {
	fields: Record<string, unknown>;
	text: string | null;
	relations: KgRelation[];
	image_uri?: string | null;
	image_url?: string | null;
	crop_url?: string | null;
};

export type KgEvidence = {
	evidence_id: string | null;
	evidence_type: string;
	bbox_normalized: BBox | null;
	source_text: string | null;
	source_crop_uri?: string | null;
	rule: string | null;
	page_id: string | null;
	page_number: number | null;
	crop_url?: string | null;
	image_url?: string | null;
};

export type KgEdgeDetail = {
	id: string;
	rel_type: string;
	src_kind: string;
	src_id: string;
	tgt_kind: string;
	tgt_id: string;
	method: string | null;
	tier: string | null;
	confidence: number | null;
	status: string | null;
	stage: string | null;
	qualifier: string | null;
	attributes: Record<string, unknown> | null;
	also_seen: unknown[] | null;
	origin: string | null;
	src: { kind: string; id: string; label?: string; page_number?: number | null };
	tgt: { kind: string; id: string; label?: string; page_number?: number | null };
	evidence: KgEvidence[];
};

export const graphStart = (vid: string) => request<KgResult>(`/api/graph/${enc(vid)}/start`);
export const graphSearch = (vid: string, q: string) =>
	request<KgSearchHit[]>(`/api/graph/${enc(vid)}/search${qs({ q })}`);
export const graphExpand = (vid: string, body: KgExpandRequest) =>
	request<KgResult>(`/api/graph/${enc(vid)}/expand`, {
		method: 'POST',
		body: JSON.stringify(body)
	});
export const graphNode = (vid: string, kind: string, id: string) =>
	request<KgNodeCard>(`/api/graph/${enc(vid)}/node/${enc(kind)}/${enc(id)}`);
export const graphEdge = (edgeId: string) =>
	request<KgEdgeDetail | null>(`/api/graph/edge/${enc(edgeId)}`);
export const graphFamilies = () => request<Record<string, string[]>>('/api/graph/families');

/** Best image for a node card: the API's crop_url, else a crop computed from page_id + bbox, else the page. */
export const nodeCardImage = (card: KgNodeCard): string | null => {
	if (card.crop_url) return resolveEidosUrl(card.crop_url);
	if (card.page_id && card.bbox) return pageCropUrl(card.page_id, card.bbox, 700);
	if (card.image_url) return resolveEidosUrl(card.image_url);
	if (card.kind === 'page' && card.id) return pageImageUrl(card.id, 700);
	return null;
};

export const evidenceImage = (ev: KgEvidence): string | null => {
	if (ev.crop_url) return resolveEidosUrl(ev.crop_url);
	if (ev.page_id && ev.bbox_normalized) return pageCropUrl(ev.page_id, ev.bbox_normalized, 600);
	return null;
};

// ------------------------------------------------------------------------------------------- app links
/** In-app link to the page viewer, with an optional highlighted box. */
export const pageViewerHref = (
	vid: string,
	page: number,
	bbox?: BBox | null,
	label?: string | null
): string => {
	const p: Record<string, string | number> = { vid, page };
	if (bbox) Object.assign(p, { x0: bbox.x0, y0: bbox.y0, x1: bbox.x1, y1: bbox.y1 });
	if (label) p.label = label;
	return `/eidos/page${qs(p)}`;
};

export const graphHref = (vid: string, kind?: string, id?: string) =>
	`/eidos/graph${qs({ vid, kind, id })}`;

/** New chat scoped to one document. */
export const chatHref = (vid: string) => `/?scope=${enc(vid)}`;

/** Processing screen of one document version. */
export const libraryHref = (vid: string) => `/library/${enc(vid)}`;

export * from './chat';
export * from './projects';
export * from './runs';
export * from './admin';
export * from './copilot';
export * from './usage';
