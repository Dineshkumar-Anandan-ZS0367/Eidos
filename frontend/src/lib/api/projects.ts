// Projects (docs/WORKSPACE_CONTRACTS.md, Agent P): a name, instructions used in answers, files and chats.
import { postMultipart, request, uploadForm, type UploadOptions } from './index';
import type { ChatSession } from './chat';
import type { Run } from './runs';

export type Project = {
	id: string;
	name: string;
	description?: string | null;
	instructions?: string | null;
	color?: string | null;
	icon?: string | null;
	archived?: boolean;
	files_count?: number;
	chats_count?: number;
	created_at?: string | null;
	updated_at?: string | null;
};

export type ProjectFile = {
	version_id: string;
	filename: string;
	pages: number | null;
	status: string;
	frozen_at: string | null;
	run: Run | null;
	added_at: string | null;
	source: 'upload' | 'chat' | 'link' | string;
};

export type ProjectDetail = Project & { files: ProjectFile[]; chats: ChatSession[] };

export type ProjectInput = {
	name?: string;
	description?: string | null;
	instructions?: string | null;
	color?: string | null;
	icon?: string | null;
	archived?: boolean;
};

export type ProjectUploadResult = {
	files: { version_id: string; filename: string; pages?: number; duplicate?: boolean }[];
	runs: Run[];
};

const enc = encodeURIComponent;

export const listProjects = () => request<Project[]>('/api/projects');
export const createProject = (body: ProjectInput & { name: string }) =>
	request<Project>('/api/projects', { method: 'POST', body: JSON.stringify(body) });
export const getProject = (id: string) => request<ProjectDetail>(`/api/projects/${enc(id)}`);
export const updateProject = (id: string, patch: ProjectInput) =>
	request<Project>(`/api/projects/${enc(id)}`, { method: 'PATCH', body: JSON.stringify(patch) });
export const deleteProject = (id: string) =>
	request<void>(`/api/projects/${enc(id)}`, { method: 'DELETE' });

export const listProjectFiles = (id: string) =>
	request<ProjectFile[]>(`/api/projects/${enc(id)}/files`);

/** Same multipart fields as POST /api/documents; starts a run per file (process defaults to full). */
export const uploadProjectFiles = (
	id: string,
	files: File[],
	opts: UploadOptions = {},
	onProgress?: (fraction: number) => void
) =>
	postMultipart<ProjectUploadResult>(
		`/api/projects/${enc(id)}/files`,
		uploadForm(files, { ...opts, process: opts.process ?? 'full' }),
		onProgress
	);

/** Add library documents to the project (source "link"; no run is started). */
export const linkProjectFiles = (id: string, versionIds: string[]) =>
	request<{ files: ProjectFile[] }>(`/api/projects/${enc(id)}/files/link`, {
		method: 'POST',
		body: JSON.stringify({ version_ids: versionIds })
	});

/** Only unlinks the file from the project; the document stays in the library. */
export const unlinkProjectFile = (id: string, vid: string) =>
	request<void>(`/api/projects/${enc(id)}/files/${enc(vid)}`, { method: 'DELETE' });

/** Project icons are short emoji or one letter; `projectIcon` picks a fallback. */
export const projectIcon = (p: Pick<Project, 'icon' | 'name'> | null | undefined) =>
	(p?.icon && p.icon.trim()) || (p?.name?.trim()?.[0]?.toUpperCase() ?? '•');
