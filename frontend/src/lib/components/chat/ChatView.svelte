<script lang="ts">
	// One chat session: history, smooth streaming answers (SSE), Stop (Esc), Copy, Regenerate, sources,
	// verification, file attachments ("+" menu, paste, drag and drop) with live run rings.
	import { onDestroy, tick, untrack } from 'svelte';
	import { get } from 'svelte/store';
	import { goto } from '$app/navigation';
	import {
		isTerminal,
		deleteChat,
		deleteChatAttachment,
		EidosApiError,
		getChat,
		getEvidenceCoverage,
		linkChatAttachments,
		listProjectFiles,
		projectIcon,
		regenerateChatMessage,
		sendChatMessage,
		startEvidenceIndex,
		updateChat,
		uploadChatAttachments,
		uploadChatWorkbooks,
		unlinkChatWorkbook,
		type ChatAttachment,
		type ChatWorkbook,
		type ChatDetail,
		type ChatEngine,
		type ChatStreamHandlers,
		type DocumentRow
	} from '$lib/api';
	import { dropChatRow, patchChatRow, pendingFirstMessage, refreshChats } from '$lib/stores/chats';
	import { confirmAction } from '$lib/stores/confirm';
	import { projects, refreshProjectChats, refreshProjects } from '$lib/stores/projects';
	import { runCache, watchRuns } from '$lib/stores/runs';
	import { searchOpen } from '$lib/stores/ui';
	import { toast } from '$lib/stores/toast';
	import { loadEidosConfig } from '$lib/components/eidos/util';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Menu from '$lib/components/ui/Menu.svelte';
	import MenuItem from '$lib/components/ui/MenuItem.svelte';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import SegmentedToggle from '$lib/components/skeuo/SegmentedToggle.svelte';
	import TactileButton from '$lib/components/skeuo/TactileButton.svelte';
	import Composer from './Composer.svelte';
	import Message from './Message.svelte';
	import ModelBadge from './ModelBadge.svelte';
	import DropZone from './DropZone.svelte';
	import LibraryPicker from './LibraryPicker.svelte';
	import AttachmentCards from './AttachmentCards.svelte';
	import { createTypewriter } from './typewriter';
	import { isSpreadsheet } from './files';
	import { itemKey, kindOf, type ComposerItem, type UiMessage } from './types';

	let { id }: { id: string } = $props();

	let session = $state<ChatDetail | null>(null);
	// header "…" menu: rename / pin / delete this chat (same actions as the sidebar row)
	let chatMenu = $state(false);
	let renamingHeader = $state(false);
	let headerTitle = $state('');
	const renameFromHeader = async () => {
		const t = headerTitle.trim();
		renamingHeader = false;
		if (!session || !t || t === session.title) return;
		try {
			await updateChat(session.id, { title: t });
			session = { ...session, title: t };
			patchChatRow(session.id, { title: t });
			if (session.project_id) refreshProjectChats(session.project_id);
		} catch (e) {
			toast.error(`Rename: ${(e as Error).message}`);
		}
	};
	const togglePinFromHeader = async () => {
		if (!session) return;
		const pinned = !session.pinned;
		try {
			await updateChat(session.id, { pinned });
			session = { ...session, pinned };
			patchChatRow(session.id, { pinned });
		} catch (e) {
			toast.error(`Pin: ${(e as Error).message}`);
		}
	};
	const deleteFromHeader = async () => {
		if (!session) return;
		const s0 = session;
		const ok = await confirmAction({
			title: 'Delete chat?',
			message: `“${s0.title || 'New chat'}” and its messages will be deleted. This is recorded in the audit log.`,
			confirmLabel: 'Delete'
		});
		if (!ok) return;
		try {
			await deleteChat(s0.id);
			dropChatRow(s0.id);
			if (s0.project_id) {
				refreshProjectChats(s0.project_id);
				refreshProjects();
			}
			toast.success('Chat deleted');
			goto(s0.project_id ? `/p/${s0.project_id}` : '/');
		} catch (e) {
			toast.error(`Delete: ${(e as Error).message}`);
		}
	};
	let messages = $state<UiMessage[]>([]);
	let items = $state<ComposerItem[]>([]);
	let loading = $state(true);
	let loadError = $state('');
	let streaming = $state(false);
	let pickerOpen = $state(false);
	/** The library picker either sets the chat's scope (header chip) or attaches documents ("+" menu). */
	let pickerMode = $state<'scope' | 'attach'>('attach');
	let filesMenu = $state(false);
	let controller: AbortController | null = null;
	let scroller = $state<HTMLDivElement>();
	let stick = $state(true);
	let uploads: Promise<void>[] = [];
	let keySeq = 0;
	const newKey = () => `m${++keySeq}`;

	const attachmentItem = (a: ChatAttachment): ComposerItem => ({
		key: itemKey(),
		name: a.filename,
		kind: kindOf(a.filename),
		phase: 'attached',
		attachment: a
	});

	// ------------------------------------------------------------------------------------------ loading
	const load = async (chatId: string) => {
		controller?.abort();
		streaming = false;
		loading = true;
		loadError = '';
		session = null;
		messages = [];
		items = [];
		loadEidosConfig();
		try {
			const d = await getChat(chatId);
			if (chatId !== id) return;
			session = keepPendingEngine(d);
			const atts = d.attachments ?? [];
			const byMessage = new Map<string, ChatAttachment[]>();
			for (const a of atts)
				if (a.message_id) byMessage.set(a.message_id, [...(byMessage.get(a.message_id) ?? []), a]);
			messages = (d.messages ?? []).map((m) => ({
				...m,
				key: m.id || newKey(),
				attachments:
					m.role === 'user' ? (m.attachments?.length ? m.attachments : (byMessage.get(m.id) ?? [])) : undefined
			}));
			// files attached before the first question wait in the composer
			if (!messages.length) items = atts.filter((a) => !a.message_id).map(attachmentItem);
			watchRuns(atts.map((a) => a.run));
		} catch (e) {
			loadError =
				e instanceof EidosApiError && e.status === 404
					? 'This chat no longer exists.'
					: (e as Error).message;
		} finally {
			loading = false;
		}
		stick = true;
		scrollDown(true);
		const pending = get(pendingFirstMessage);
		if (session && pending && pending.chatId === chatId) {
			pendingFirstMessage.set(null);
			if (pending.files?.length) addFiles(pending.files);
			for (const v of pending.versionIds ?? []) attachLibrary(v.vid, v.name);
			if (pending.content || pending.files?.length || pending.versionIds?.length) send(pending.content ?? '');
		}
	};

	$effect(() => {
		const chatId = id;
		untrack(() => load(chatId));
	});

	onDestroy(() => controller?.abort());

	// When an attached file finishes processing, the API posts a "ready" note in the chat (on read):
	// re-read the messages once per run that reaches a final state while this chat is open.
	const terminalSeen = new Set<string>();
	const refreshMessages = async () => {
		const chatId = id;
		try {
			const d = await getChat(chatId);
			if (chatId !== id || streaming) return;
			session = keepPendingEngine(d);
			const byMessage = new Map<string, ChatAttachment[]>();
			for (const a of d.attachments ?? [])
				if (a.message_id) byMessage.set(a.message_id, [...(byMessage.get(a.message_id) ?? []), a]);
			messages = (d.messages ?? []).map((m) => ({
				...m,
				key: m.id || newKey(),
				attachments:
					m.role === 'user' ? (m.attachments?.length ? m.attachments : (byMessage.get(m.id) ?? [])) : undefined
			}));
			scrollDown();
		} catch {
			/* keep what is shown */
		}
	};
	$effect(() => {
		const cache = $runCache;
		const atts = session?.attachments ?? [];
		untrack(() => {
			let finished = false;
			for (const a of atts) {
				const rid = a.run?.id;
				const st = rid ? cache[rid]?.state : undefined;
				if (!rid || !st || terminalSeen.has(rid)) continue;
				if (isTerminal(st)) {
					terminalSeen.add(rid);
					if (a.run && !isTerminal(a.run.state)) finished = true; // it was still running when loaded
				}
			}
			if (finished && !streaming) refreshMessages();
		});
	});

	// ------------------------------------------------------------------------------------------ scrolling
	const scrollDown = async (force = false, smooth = false) => {
		await tick();
		if (scroller && (stick || force))
			scroller.scrollTo({ top: scroller.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
	};

	$effect(() => {
		// follow the answer while it streams in
		const last = messages[messages.length - 1];
		void last?.content;
		void last?.sources;
		void messages.length;
		untrack(() => scrollDown());
	});

	// ------------------------------------------------------------------------------------------ files
	// Spreadsheets are not documents to process: they are matched to the BOQ Copilot workbook with the same content
	// and linked with its stored rows / answers / evidence (an assistant note says what was found).
	const addWorkbooks = (files: File[]) => {
		const chatId = id;
		uploadChatWorkbooks(chatId, files)
			.promise.then((res) => {
				if (chatId !== id) return;
				const n = res?.workbooks?.length ?? 0;
				if (n) toast.success(`${n === 1 ? 'Processed workbook' : `${n} processed workbooks`} linked: nothing re-processed`);
				for (const u of res?.unmatched ?? []) toast.error(`${u.filename}: not processed by the BOQ Copilot`);
				refreshMessages();
			})
			.catch((e) => toast.error(`Workbook: ${(e as Error).message}`));
	};

	const unlinkWorkbook = async (w: ChatWorkbook) => {
		try {
			await unlinkChatWorkbook(id, w.workbook_id);
			if (session) session.workbooks = (session.workbooks ?? []).filter((x) => x.workbook_id !== w.workbook_id);
			toast.info(`${w.filename} is no longer used in this chat`);
		} catch (e) {
			toast.error(`Unlink: ${(e as Error).message}`);
		}
	};

	const addFiles = (all: File[]) => {
		if (!all.length || !session) return;
		const sheets = all.filter((f) => isSpreadsheet(f.name));
		if (sheets.length) addWorkbooks(sheets);
		const files = all.filter((f) => !isSpreadsheet(f.name));
		if (!files.length) return;
		const keys = files.map(() => itemKey());
		items.push(
			...files.map((f, i) => ({
				key: keys[i],
				name: f.name,
				size: f.size,
				kind: kindOf(f.name),
				phase: 'uploading' as const,
				progress: 0,
				file: f
			}))
		);
		const mine = () => items.filter((x) => keys.includes(x.key));
		const job = uploadChatAttachments(id, files, {}, (fr) => {
			for (const it of mine()) it.progress = fr;
		});
		const p = job.promise
			.then((res) => {
				const atts = res?.attachments ?? [];
				const refs = mine();
				refs.forEach((it, i) => {
					const a = atts.find((x) => x.filename === it.name) ?? atts[i];
					if (a) {
						it.attachment = a;
						it.name = a.filename;
						it.phase = 'attached';
					} else {
						it.phase = 'error';
						it.error = 'Not attached';
					}
				});
				if (session) session.attachments = [...(session.attachments ?? []), ...atts];
				watchRuns([...(res?.runs ?? []), ...atts.map((a) => a.run)]);
				if (session?.project_id) refreshProjects();
			})
			.catch((e) => {
				for (const it of mine()) {
					it.phase = 'error';
					it.error = (e as Error).message;
				}
				toast.error(`Upload: ${(e as Error).message}`);
			});
		uploads.push(p);
		p.finally(() => (uploads = uploads.filter((x) => x !== p)));
	};

	const attachLibrary = (vid: string, name: string) => {
		if (!session) return;
		if (items.some((x) => x.attachment?.version_id === vid || x.versionId === vid)) return;
		const key = itemKey();
		items.push({ key, name, kind: kindOf(name), phase: 'uploading', progress: 1, versionId: vid });
		const p = linkChatAttachments(id, [vid])
			.then((res) => {
				const it = items.find((x) => x.key === key);
				const a = res?.attachments?.find((x) => x.version_id === vid) ?? res?.attachments?.[0];
				if (it && a) {
					it.attachment = a;
					it.name = a.filename;
					it.phase = 'attached';
				}
				if (session && a && !(session.attachments ?? []).some((x) => x.id === a.id))
					session.attachments = [...(session.attachments ?? []), a];
				watchRuns([...(res?.runs ?? []), ...(res?.attachments ?? []).map((x) => x.run)]);
			})
			.catch((e) => {
				const it = items.find((x) => x.key === key);
				if (it) {
					it.phase = 'error';
					it.error = (e as Error).message;
				}
				toast.error(`Attach: ${(e as Error).message}`);
			});
		uploads.push(p);
		p.finally(() => (uploads = uploads.filter((x) => x !== p)));
	};

	const removeItem = async (it: ComposerItem) => {
		if (it.phase === 'uploading') return;
		items = items.filter((x) => x.key !== it.key);
		const a = it.attachment;
		if (!a) return;
		try {
			await deleteChatAttachment(id, a.id);
			if (session) session.attachments = (session.attachments ?? []).filter((x) => x.id !== a.id);
		} catch (e) {
			toast.error(`Remove: ${(e as Error).message}`);
			items.push(it);
		}
	};

	// ------------------------------------------------------------------------------------------ streaming
	const handlers = (
		user: UiMessage | null,
		asst: UiMessage,
		tw: ReturnType<typeof createTypewriter>
	): ChatStreamHandlers => ({
		start: (d) => {
			if (user && d.user_message_id) user.id = d.user_message_id;
			if (d.assistant_message_id) asst.id = d.assistant_message_id;
			if (d.pending_files?.length) asst.pendingFiles = d.pending_files;
		},
		step: (d) => {
			asst.steps = [...(asst.steps ?? []), d];
		},
		delta: (d) => tw.push(d.text ?? ''),
		sources: (d) => {
			asst.sources = d.sources ?? [];
		},
		verification: (d) => {
			asst.meta = { ...(asst.meta ?? {}), verification: d };
		},
		done: (d) => {
			if (d.message) {
				const keepSources = asst.sources;
				const keepMeta = asst.meta;
				const { content, ...rest } = d.message;
				Object.assign(asst, rest);
				asst.meta = { ...(keepMeta ?? {}), ...(rest.meta ?? {}) };
				if (!asst.sources?.length && keepSources?.length) asst.sources = keepSources;
				if (typeof content === 'string' && content) tw.set(content);
			}
			if (d.title && session) {
				session.title = d.title;
				patchChatRow(id, { title: d.title });
			}
		},
		error: (d) => {
			asst.errorText = d.detail || 'The answer failed.';
		}
	});

	const run = async (
		fn: (signal: AbortSignal, tw: ReturnType<typeof createTypewriter>) => Promise<void>,
		asst: UiMessage
	) => {
		controller = new AbortController();
		streaming = true;
		const tw = createTypewriter(
			(s) => (asst.content = s),
			() => (asst.streaming = false)
		);
		try {
			await fn(controller.signal, tw);
			tw.end();
		} catch (e) {
			if ((e as Error).name === 'AbortError') asst.stopped = true;
			else asst.errorText = (e as Error).message;
			tw.end();
			tw.flush();
		} finally {
			streaming = false;
			controller = null;
			refreshChats();
			if (session?.project_id) refreshProjectChats(session.project_id);
		}
	};

	const send = async (content: string) => {
		if (streaming || !session) return;
		if (uploads.length) await Promise.all(uploads);
		const sent = items.filter((i) => i.phase === 'attached' && i.attachment).map((i) => i.attachment!);
		items = items.filter((i) => i.phase === 'uploading');
		// files without a question are sent too: the assistant acknowledges them (upload_ack)
		if (!content && !sent.length) return;
		stick = true;
		const now = new Date().toISOString();
		messages.push({
			key: newKey(),
			id: '',
			role: 'user',
			content,
			sources: null,
			meta: null,
			created_at: now,
			attachments: sent
		});
		const user = messages[messages.length - 1];
		// the engine shown in the header answers this message (sent explicitly, not left to the chat's stored engine)
		const sentEngine = engine;
		messages.push({
			key: newKey(),
			id: '',
			role: 'assistant',
			content: '',
			sources: null,
			meta: null,
			created_at: now,
			streaming: true,
			requestedEngine: sentEngine
		});
		const asst = messages[messages.length - 1];
		const chatId = id;
		await run(
			(signal, tw) =>
				sendChatMessage(
					chatId,
					{ content, scope_version_id: session?.scope_version_id ?? null, engine: sentEngine },
					handlers(user, asst, tw),
					signal
				),
			asst
		);
	};

	const regenerate = async (asst: UiMessage) => {
		if (streaming || !asst.id) return;
		asst.content = '';
		asst.sources = null;
		asst.meta = null;
		asst.errorText = null;
		asst.pendingFiles = null;
		asst.steps = [];
		asst.stopped = false;
		asst.streaming = true;
		const sentEngine = engine;
		asst.requestedEngine = sentEngine;
		const chatId = id;
		await run(
			(signal, tw) =>
				regenerateChatMessage(chatId, asst.id, handlers(null, asst, tw), signal, { engine: sentEngine }),
			asst
		);
	};

	const stop = () => controller?.abort();

	const changeScope = async (d: DocumentRow | null) => {
		if (!session) return;
		const vid = d?.version_id ?? null;
		const old = { id: session.scope_version_id, name: session.scope_name };
		session.scope_version_id = vid;
		session.scope_name = d ? d.title || d.filename : null;
		try {
			const s = await updateChat(id, { scope_version_id: vid });
			if (session && s?.scope_name !== undefined) session.scope_name = s.scope_name;
			patchChatRow(id, { scope_version_id: vid, scope_name: session?.scope_name ?? null });
		} catch (e) {
			if (session) {
				session.scope_version_id = old.id;
				session.scope_name = old.name;
			}
			toast.error(`Scope: ${(e as Error).message}`);
		}
	};

	// ------------------------------------------------------------------------------------------ engine
	// The toggle shows the engine the SERVER confirmed: the PATCH response must echo it, otherwise the change is
	// rolled back with a toast (an API that ignores the field - e.g. a process started before engines existed -
	// used to answer 200 and silently keep `toc`). A re-read of the chat (load / refresh after a file finished)
	// that races an in-flight change keeps the pending value instead of snapping back. The toggle is never
	// disabled: during an answer a change applies from the next question (each message sends its engine).
	const ENGINE_LABEL: Record<ChatEngine, string> = { toc: 'Standard', evidence: 'Evidence' };
	const engine = $derived<ChatEngine>(session?.engine ?? 'toc');
	let engineSaving = $state(false);
	let pendingEngine: ChatEngine | null = null;
	let engineSeq = 0;
	let announce = $state('');
	const keepPendingEngine = (d: ChatDetail): ChatDetail =>
		pendingEngine ? { ...d, engine: pendingEngine } : d;
	const changeEngine = async (next: ChatEngine) => {
		if (!session || next === engine) return;
		const seq = ++engineSeq;
		const old: ChatEngine = session.engine ?? 'toc';
		session.engine = next;
		pendingEngine = next;
		engineSaving = true;
		try {
			const saved = await updateChat(id, { engine: next });
			if (seq !== engineSeq) return;
			const confirmed = saved?.engine;
			if (confirmed !== next)
				throw new Error(
					confirmed
						? `the server kept the ${ENGINE_LABEL[confirmed] ?? confirmed} engine`
						: 'the server did not confirm the change (is the Eidos API up to date? restart it)'
				);
			pendingEngine = null;
			if (session) session.engine = confirmed;
			patchChatRow(id, { engine: confirmed });
			announce = `${ENGINE_LABEL[confirmed]} engine selected${streaming ? '; it answers from your next question' : ''}.`;
			if (streaming) toast.info(`${ENGINE_LABEL[confirmed]} engine answers from your next question.`);
		} catch (e) {
			if (seq !== engineSeq) return;
			pendingEngine = null;
			if (session) session.engine = old;
			announce = `Engine not changed: still ${ENGINE_LABEL[old]}.`;
			toast.error(`Engine not changed: ${(e as Error).message}`);
		} finally {
			if (seq === engineSeq) engineSaving = false;
		}
	};

	// "Build visual index": shown for Evidence chats whose documents have no visual index yet (coverage 0).
	let visualMissing = $state(false);
	let indexing = $state(false);
	const coverageVersions = $derived(
		session?.scope_version_id
			? [session.scope_version_id]
			: (session?.attachments ?? [])
					.filter((a) => a.status === 'ready' || a.status === 'needs_review')
					.map((a) => a.version_id)
	);
	$effect(() => {
		const direct = coverageVersions;
		const on = engine === 'evidence';
		const chatId = id;
		const projectId = session?.project_id ?? null;
		untrack(async () => {
			visualMissing = false;
			if (!on) return;
			let vids = direct;
			if (!vids.length && projectId) {
				// a project chat without its own files searches the project's processed files
				const files = await listProjectFiles(projectId).catch(() => []);
				vids = files.filter((f) => f.status === 'ready' || f.status === 'needs_review').map((f) => f.version_id);
			}
			if (chatId !== id || !vids.length) return;
			const covs = (await Promise.all(vids.map((v) => getEvidenceCoverage(v)))).filter((c) => c !== null);
			if (chatId !== id) return;
			visualMissing = covs.length > 0 && covs.every((c) => !(c.visual?.units ?? 0));
		});
	});
	const buildVisualIndex = async () => {
		if (!session || indexing) return;
		indexing = true;
		try {
			const r = await startEvidenceIndex(session.id);
			watchRuns(r.runs ?? []);
			toast.success(
				`Visual index started for ${r.runs.length} document${r.runs.length === 1 ? '' : 's'}. Answers use what is indexed so far.`
			);
			visualMissing = false;
		} catch (e) {
			toast.error(`Visual index: ${(e as Error).message}`);
		} finally {
			indexing = false;
		}
	};

	const lastAssistantIndex = $derived(messages.findLastIndex((m) => m.role === 'assistant'));
	const project = $derived(
		session?.project_id ? ($projects.find((p) => p.id === session?.project_id) ?? null) : null
	);
	const attachments = $derived(session?.attachments ?? []);
	const scopeChip = $derived(
		session?.scope_version_id
			? (session.scope_name ?? 'One document')
			: attachments.length
				? session?.project_id
					? 'Chat and project files'
					: 'Files in this chat'
				: session?.project_id
					? 'Project files'
					: 'All documents'
	);

	const anyOverlayOpen = () =>
		$searchOpen ||
		pickerOpen ||
		!!document.querySelector('[role="dialog"],[role="alertdialog"],[role="menu"]');
</script>

<svelte:head><title>{session?.title || 'Chat'} · Eidos</title></svelte:head>

<svelte:window
	onkeydown={(e) => {
		if (e.key === 'Escape' && streaming && !anyOverlayOpen()) {
			e.preventDefault();
			stop();
		}
	}}
/>

<LibraryPicker
	bind:show={pickerOpen}
	title={pickerMode === 'scope' ? 'Answer from' : 'Add from library'}
	allowAll={pickerMode === 'scope'}
	selected={pickerMode === 'scope' ? (session?.scope_version_id ?? null) : null}
	onPick={(d) => {
		if (pickerMode === 'scope') changeScope(d);
		else if (d) attachLibrary(d.version_id, d.title || d.filename);
	}}
/>

<DropZone
	onFiles={addFiles}
	disabled={!session}
	spreadsheets
	hint="PDFs, images, or BOQ workbooks (.xlsx) already processed by the Copilot"
	class="flex h-full min-h-0 flex-col"
>
	<PageHeader>
		<div class="flex min-w-0 items-center gap-1 text-[15px]">
			{#if session?.project_id}
				<a
					href={`/p/${session.project_id}`}
					class="sk-focusable sk-muted flex min-w-0 shrink items-center gap-1.5 rounded-lg px-2 py-1 transition hover:text-[var(--sk-ink)]"
				>
					<span class="text-sm" aria-hidden="true">{projectIcon(project ?? { name: session.project_name ?? '' })}</span>
					<span class="truncate">{project?.name ?? session.project_name ?? 'Project'}</span>
				</a>
				<Icon name="chevron-right" class="sk-muted size-3.5 shrink-0" />
			{/if}
			{#if renamingHeader}
				<!-- svelte-ignore a11y_autofocus -->
				<input
					class="sk-field min-w-0 text-[15px] outline-none"
					aria-label="Chat title"
					bind:value={headerTitle}
					autofocus
					onkeydown={(e) => {
						if (e.key === 'Enter') renameFromHeader();
						if (e.key === 'Escape') renamingHeader = false;
					}}
					onblur={renameFromHeader}
				/>
			{:else}
				<h1 class="sk-ink truncate px-1 text-[15px] font-semibold">
					{session?.title || (loading ? '' : 'New chat')}
				</h1>
			{/if}
		</div>
		{#snippet actions()}
			<ModelBadge />
			{#if session}
				{#if attachments.length}
					<Menu bind:open={filesMenu} width="w-72">
						{#snippet trigger(toggle)}
							<button
								class="sk-chip"
								onclick={toggle}
								title="Files in this chat"
								aria-label="{attachments.length} {attachments.length === 1 ? 'file' : 'files'} in this chat"
							>
								<Icon name="paperclip" class="size-3.5" />
								<span class="max-sm:sr-only">{attachments.length} {attachments.length === 1 ? 'file' : 'files'}</span>
								<span class="sm:hidden" aria-hidden="true">{attachments.length}</span>
							</button>
						{/snippet}
						{#snippet children()}
							<div class="px-2 pt-1 pb-2 text-xs text-base-500">Files in this chat</div>
							<div class="max-h-80 overflow-y-auto">
								<AttachmentCards {attachments} />
							</div>
						{/snippet}
					</Menu>
				{/if}
				<button
					class="sk-chip hidden max-w-[14rem] md:inline-flex"
					title="Which documents answers come from (click to change)"
					disabled={streaming}
					onclick={() => {
						pickerMode = 'scope';
						pickerOpen = true;
					}}
				>
					<Icon name={session.scope_version_id ? 'document' : 'layers'} class="size-3.5 shrink-0" />
					<span class="truncate"><span class="sr-only">Answer from: </span>{scopeChip}</span>
				</button>
				<SegmentedToggle
					label="Answer engine"
					value={engine}
					busy={engineSaving}
					compactLabels
					options={[
						{
							value: 'toc',
							label: 'Standard',
							icon: 'search',
							tone: 'cool',
							hint: 'Standard: fast document search'
						},
						{
							value: 'evidence',
							label: 'Evidence',
							icon: 'layers',
							tone: 'warm',
							hint: 'Evidence: agent over drawings, graph and text with cited claims'
						}
					]}
					onChange={(v) => changeEngine(v)}
				/>
				<Menu bind:open={chatMenu} width="w-48">
					{#snippet trigger(toggle)}
						<TactileButton variant="ghost" round size="sm" icon="more" label="Chat actions" onclick={toggle} />
					{/snippet}
					{#snippet children(close)}
						<MenuItem
							icon="edit"
							label="Rename"
							onclick={() => {
								close();
								headerTitle = session?.title ?? '';
								renamingHeader = true;
							}}
						/>
						<MenuItem
							icon="pin"
							label={session?.pinned ? 'Unpin' : 'Pin'}
							onclick={() => {
								close();
								togglePinFromHeader();
							}}
						/>
						<div class="my-1 h-px bg-base-100 dark:bg-base-750"></div>
						<MenuItem
							icon="trash"
							label="Delete"
							danger
							onclick={() => {
								close();
								deleteFromHeader();
							}}
						/>
					{/snippet}
				</Menu>
			{/if}
		{/snippet}
	</PageHeader>
	<div class="sr-only" aria-live="polite">{announce}</div>

	<div
		bind:this={scroller}
		class="min-h-0 flex-1 overflow-y-auto"
		onscroll={() => {
			if (scroller)
				stick = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 80;
		}}
	>
		<div class="mx-auto w-full max-w-3xl space-y-7 px-3 pt-5 pb-10 sm:px-4" role="log" aria-label="Messages" aria-busy={streaming}>
			{#if loading}
				<div class="py-16"><Spinner className="size-5" /></div>
			{:else if loadError}
				<div class="sk-card mx-auto max-w-md space-y-3 p-6 text-center">
					<div class="flex items-center justify-center gap-2 text-sm text-[var(--sk-bad)]">
						<Icon name="alert" class="size-4" />{loadError}
					</div>
					<TactileButton variant="primary" onclick={() => goto('/')}>Start a new chat</TactileButton>
				</div>
			{:else if !messages.length}
				<div class="sk-spring-in py-16 text-center">
					<div
						class="sk-raised mx-auto mb-5 flex size-16 items-center justify-center rounded-[22px] {engine === 'evidence'
							? 'text-[var(--sk-warm)]'
							: 'text-[var(--sk-cool)]'}"
						aria-hidden="true"
					>
						<Icon name={engine === 'evidence' ? 'layers' : 'search'} class="size-7" strokeWidth={1.8} />
					</div>
					<div class="sk-ink text-2xl font-semibold tracking-tight">
						{items.length ? 'Your files are on their way' : 'Ask a question to begin'}
					</div>
					<div class="sk-muted mt-2 text-sm">
						{items.length
							? 'They are processed in the background. You can ask now; answers use the files that are ready.'
							: `Answers come from the processed documents and cite their sources. Engine: ${ENGINE_LABEL[engine]}.`}
					</div>
				</div>
			{/if}
			{#each messages as m, i (m.key)}
				<Message
					message={m}
					canRegenerate={i === lastAssistantIndex && !!m.id && !streaming}
					onRegenerate={() => regenerate(m)}
				/>
			{/each}
		</div>
	</div>

	<div class="relative mx-auto w-full max-w-3xl px-3 pb-3 sm:px-4">
		{#if !stick && messages.length}
			<div class="absolute -top-14 left-1/2 -translate-x-1/2">
				<TactileButton
					round
					icon="chevron-down"
					label="Scroll to the bottom"
					onclick={() => {
						stick = true;
						scrollDown(true, true);
					}}
				/>
			</div>
		{/if}
		{#if visualMissing && engine === 'evidence'}
			<div class="sk-card mb-2 flex flex-wrap items-center gap-2 px-3.5 py-2 text-sm" role="status">
				<Icon name="image" class="size-4 shrink-0 text-[var(--sk-warm)]" />
				<span class="sk-ink-2 min-w-0 flex-1"
					>No visual index yet for these documents: Evidence answers use text and the graph only.</span
				>
				<TactileButton size="sm" variant="warm" disabled={indexing} onclick={buildVisualIndex}
					>{indexing ? 'Starting…' : 'Build visual index'}</TactileButton
				>
			</div>
		{/if}
		{#if session?.workbooks?.length}
			<div class="mb-2 flex flex-wrap items-center gap-1.5 text-xs" aria-label="BOQ workbooks used in this chat">
				{#each session.workbooks as w (w.workbook_id)}
					<span
						class="sk-chip"
						title="{w.rows} rows · {w.answers} stored answers · {w.evidence} evidence records{w.missing?.length
							? ` · not available: ${w.missing.join('; ')}`
							: ''}"
					>
						<Icon name="grid" class="size-3.5" />{w.filename}
						<span class="sk-muted">· {w.answers} answers</span>
						<button
							class="sk-focusable ml-0.5 rounded"
							aria-label="Stop using {w.filename} in this chat"
							onclick={() => unlinkWorkbook(w)}><Icon name="x" class="size-3" /></button
						>
					</span>
				{/each}
			</div>
		{/if}
		<Composer
			{streaming}
			spreadsheets
			allowFilesOnly
			disabled={!session}
			autofocus
			{items}
			scopeLabel={session?.scope_version_id ? (session.scope_name ?? 'One document') : null}
			onSend={send}
			onStop={stop}
			onFiles={addFiles}
			onRemoveItem={removeItem}
			onLibrary={() => {
				pickerMode = 'attach';
				pickerOpen = true;
			}}
			onClearScope={() => changeScope(null)}
		/>
		<div class="sk-muted mt-2 text-center text-xs">
			<span class="inline-flex items-center gap-1"
				><Icon name={engine === 'evidence' ? 'layers' : 'search'} class="size-3" />{ENGINE_LABEL[engine]} engine</span
			>
			· Answers come from the processed documents. Check the sources.
		</div>
	</div>
</DropZone>
