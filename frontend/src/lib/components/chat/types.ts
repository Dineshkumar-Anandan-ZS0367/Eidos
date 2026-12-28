import type { ChatAttachment, ChatEngine, ChatMessage, ChatStep, PendingFile } from '$lib/api';

/** A message as shown in the chat view (adds client-side streaming state). */
export type UiMessage = ChatMessage & {
	key: string;
	streaming?: boolean;
	stopped?: boolean;
	errorText?: string | null;
	/** Files sent with a user message (shown as cards above the bubble). */
	attachments?: ChatAttachment[];
	/** From the `start` event: files in scope that are still processing. */
	pendingFiles?: PendingFile[] | null;
	/** Evidence engine: agent steps streamed with the answer (`step` events). */
	steps?: ChatStep[];
	/** The engine this message was sent with (shown until meta.engine confirms who answered). */
	requestedEngine?: ChatEngine;
};

/** A file in the composer: staged (new chat, not uploaded yet), uploading, attached, or failed. */
export type ComposerItem = {
	key: string;
	name: string;
	size?: number;
	kind: 'pdf' | 'image';
	phase: 'staged' | 'uploading' | 'attached' | 'error';
	/** Upload progress, 0..1. */
	progress?: number;
	file?: File;
	attachment?: ChatAttachment;
	/** A library document to attach (no upload). */
	versionId?: string;
	error?: string;
};

export const IMAGE_EXT = ['.png', '.jpg', '.jpeg', '.tif', '.tiff'];
export const extOf = (name: string) => {
	const i = name.lastIndexOf('.');
	return i >= 0 ? name.slice(i).toLowerCase() : '';
};
export const kindOf = (name: string): 'pdf' | 'image' =>
	IMAGE_EXT.includes(extOf(name)) ? 'image' : 'pdf';

let seq = 0;
export const itemKey = () => `f${Date.now().toString(36)}${++seq}`;
