<script lang="ts">
	// Admin → Memory: the notes agents read (how to find or read things; never evidence, never a value).
	// Filter by scope, status and text; approve / reject / disable / enable / edit (with a comment) each note; the
	// history drawer shows every version. "Add note" writes an admin note (active at once); "Preview what the agent
	// reads" renders exactly the /memories files an agent gets for a document and/or workbook.
	import { onMount } from 'svelte';
	import { listDocuments, listWorkbooks, type DocumentRow, type Workbook } from '$lib/api';
	import {
		MEMORY_SCOPE_LABEL,
		MEMORY_SOURCE_LABEL,
		createMemory,
		listMemory,
		listMemoryScopes,
		previewMemory,
		reviewMemory,
		type MemoryAction,
		type MemoryEntry,
		type MemoryPreview,
		type MemoryScope,
		type MemoryScopeKind,
		type MemoryStatus
	} from '$lib/api/memory';
	import { toast } from '$lib/stores/toast';
	import StatusBadge from '$lib/components/eidos/StatusBadge.svelte';
	import Modal from '$lib/components/ui/Modal.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import MemoryHistoryDrawer from './MemoryHistoryDrawer.svelte';
	import { ACTIONS_FOR, ACTION_LABEL, EDITABLE, STATUS_TONE } from './memory';

	const PAGE = 100;
	const STATUSES: { id: '' | MemoryStatus; label: string }[] = [
		{ id: '', label: 'All' },
		{ id: 'proposed', label: 'Proposed' },
		{ id: 'active', label: 'Active' },
		{ id: 'disabled', label: 'Disabled' },
		{ id: 'rejected', label: 'Rejected' }
	];
	const NOTE_KINDS: Exclude<MemoryScopeKind, 'thread'>[] = ['pack', 'template', 'user', 'global'];

	const field =
		'rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-base-400 dark:border-base-750';
	const pill =
		'rounded-full border border-base-200 px-2.5 py-0.5 text-xs transition hover:bg-base-50 disabled:opacity-30 dark:border-base-750 dark:hover:bg-base-800';
	const btn =
		'rounded-full border border-base-200 px-4 py-1.5 text-sm hover:bg-base-50 disabled:opacity-30 dark:border-base-750 dark:hover:bg-base-800';
	const btnPrimary =
		'rounded-full bg-base-900 px-4 py-1.5 text-sm text-white transition hover:opacity-85 disabled:opacity-30 dark:bg-base-0 dark:text-base-900';

	// ---------------------------------------------------------------------------------------- list + filters
	let rows = $state<MemoryEntry[]>([]);
	let total = $state(0);
	let scopes = $state<MemoryScope[]>([]);
	let scopeSel = $state(''); // '' | 'kind:<kind>' | '<kind>|<key>'
	let status = $state<'' | MemoryStatus>('');
	let q = $state('');
	let loading = $state(false);
	let error = $state('');
	let busy = $state<string | null>(null);
	let timer: ReturnType<typeof setTimeout> | null = null;

	const proposed = $derived(scopes.reduce((n, s) => n + (s.counts?.proposed ?? 0), 0));
	const kindsPresent = $derived(NOTE_KINDS.filter((k) => scopes.some((s) => s.kind === k)));

	const filterParams = () => {
		if (scopeSel.startsWith('kind:')) return { scope_kind: scopeSel.slice(5) };
		if (scopeSel) {
			const i = scopeSel.indexOf('|');
			return { scope_kind: scopeSel.slice(0, i), scope_key: scopeSel.slice(i + 1) };
		}
		return {};
	};

	const loadScopes = async () => {
		try {
			scopes = await listMemoryScopes();
		} catch {
			/* the list below reports the error */
		}
	};

	const load = async (append = false) => {
		loading = true;
		error = '';
		try {
			const got = await listMemory({
				...filterParams(),
				status: status || undefined,
				q: q.trim() || undefined,
				limit: PAGE,
				offset: append ? rows.length : 0
			});
			rows = append ? [...rows, ...got.items] : got.items;
			total = got.total;
		} catch (e) {
			error = (e as Error).message;
		} finally {
			loading = false;
		}
	};

	const refresh = () => Promise.all([load(), loadScopes()]);
	onMount(() => {
		refresh();
	});

	const replaceRow = (e: MemoryEntry) => {
		rows = rows.map((r) => (r.id === e.id ? e : r));
		if (history?.id === e.id) history = e;
	};

	// ---------------------------------------------------------------------------------------- row actions
	let editing = $state<string | null>(null);
	let eContent = $state('');
	let eTopic = $state('');
	let eComment = $state('');
	let history = $state<MemoryEntry | null>(null);

	const act = async (r: MemoryEntry, action: MemoryAction, extra: { comment?: string; content?: string; topic?: string } = {}) => {
		busy = `${r.id}:${action}`;
		try {
			const e = await reviewMemory(r.id, { action, ...extra });
			replaceRow(e);
			if (action === 'edit') editing = null;
			toast.success(`${ACTION_LABEL[action]}: ${e.topic}`);
			loadScopes();
		} catch (e) {
			toast.error(`${ACTION_LABEL[action]}: ${(e as Error).message}`);
		} finally {
			busy = null;
		}
	};

	const startEdit = (r: MemoryEntry) => {
		editing = r.id;
		eContent = r.content;
		eTopic = r.topic;
		eComment = '';
	};

	// ---------------------------------------------------------------------------------------- pickers
	let docs = $state<DocumentRow[] | null>(null);
	let workbooks = $state<Workbook[] | null>(null);
	/** One row per document (its newest version), for the pack scope and the preview. */
	const documents = $derived.by(() => {
		const seen = new Map<string, DocumentRow>();
		for (const d of docs ?? []) {
			const prev = seen.get(d.document_id);
			if (!prev || (d.created_at ?? '') > (prev.created_at ?? '')) seen.set(d.document_id, d);
		}
		return [...seen.values()].sort((a, b) => (a.title || a.filename).localeCompare(b.title || b.filename));
	});
	const templateScopes = $derived(scopes.filter((s) => s.kind === 'template'));

	const loadPickers = () => {
		if (!docs)
			listDocuments()
				.then((d) => (docs = d ?? []))
				.catch(() => (docs = []));
		if (!workbooks)
			listWorkbooks()
				.then((w) => (workbooks = w ?? []))
				.catch(() => (workbooks = []));
	};

	// ---------------------------------------------------------------------------------------- add note
	let showAdd = $state(false);
	let nKind = $state<Exclude<MemoryScopeKind, 'thread'>>('global');
	let nTarget = $state(''); // pack: document_id; template: 'wb:<id>' | 'sig:<signature>'; user: user key
	let nTopic = $state('');
	let nContent = $state('');
	let saving = $state(false);

	const openAdd = () => {
		loadPickers();
		nKind = 'global';
		nTarget = '';
		nTopic = '';
		nContent = '';
		showAdd = true;
	};

	const canAdd = $derived(!!nContent.trim() && (nKind === 'global' || !!nTarget.trim()));

	const addNote = async () => {
		saving = true;
		try {
			const target = nTarget.trim();
			const scope =
				nKind === 'template'
					? target.startsWith('wb:')
						? { workbook_id: target.slice(3) }
						: { scope_key: target.slice(4) }
					: nKind === 'global'
						? {}
						: { scope_key: target };
			const e = await createMemory({ scope_kind: nKind, ...scope, topic: nTopic.trim() || undefined, content: nContent });
			toast.success(`Note added to ${e.scope_label ?? MEMORY_SCOPE_LABEL[e.scope_kind]}`);
			showAdd = false;
			await refresh();
		} catch (e) {
			toast.error(`Add note: ${(e as Error).message}`);
		} finally {
			saving = false;
		}
	};

	// ---------------------------------------------------------------------------------------- preview
	let showPreview = $state(false);
	let pVersion = $state('');
	let pWorkbook = $state('');
	let pUser = $state('');
	let preview = $state<MemoryPreview | null>(null);
	let previewing = $state(false);
	let previewError = $state('');

	const openPreview = () => {
		loadPickers();
		preview = null;
		previewError = '';
		showPreview = true;
	};

	const runPreview = async () => {
		previewing = true;
		previewError = '';
		try {
			preview = await previewMemory({
				version_id: pVersion ? [pVersion] : undefined,
				workbook_id: pWorkbook.startsWith('wb:') ? pWorkbook.slice(3) : undefined,
				header_signature: pWorkbook.startsWith('sig:') ? pWorkbook.slice(4) : undefined,
				user: pUser.trim() || undefined
			});
		} catch (e) {
			previewError = (e as Error).message;
		} finally {
			previewing = false;
		}
	};

	const when = (s: string | null) => (s ? new Date(s).toLocaleString() : '');
	const sourceLabel = (r: MemoryEntry) => MEMORY_SOURCE_LABEL[r.source?.kind ?? ''] ?? r.source?.kind ?? '—';
</script>

<!-- filters -->
<div class="mb-3 flex flex-wrap items-center gap-2">
	<div class="flex flex-wrap gap-1">
		{#each STATUSES as s (s.id)}
			<button
				class="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs transition {status === s.id
					? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
					: 'bg-base-100 text-base-700 hover:bg-base-150 dark:bg-base-800 dark:text-base-200'}"
				onclick={() => {
					status = s.id;
					load();
				}}
				>{s.label}
				{#if s.id === 'proposed' && proposed}
					<StatusBadge label={String(proposed)} tone={STATUS_TONE.proposed} />
				{/if}</button
			>
		{/each}
	</div>
	<select
		class="{field} max-w-60"
		bind:value={scopeSel}
		onchange={() => load()}
		aria-label="Scope"
	>
		<option value="">All scopes</option>
		{#each kindsPresent as k (k)}
			<optgroup label={MEMORY_SCOPE_LABEL[k]}>
				<option value="kind:{k}">All · {MEMORY_SCOPE_LABEL[k]}</option>
				{#each scopes.filter((s) => s.kind === k) as s (s.key)}
					<option value="{s.kind}|{s.key}">{s.label ?? s.key}{s.counts?.proposed ? ` (${s.counts.proposed} proposed)` : ''}</option>
				{/each}
			</optgroup>
		{/each}
	</select>
	<input
		class="{field} w-56"
		placeholder="Search notes and topics…"
		bind:value={q}
		oninput={() => {
			if (timer) clearTimeout(timer);
			timer = setTimeout(() => load(), 300);
		}}
	/>
	<div class="ml-auto flex gap-2">
		<button class={btn} onclick={openPreview}>Preview what the agent reads</button>
		<button class={btnPrimary} onclick={openAdd}>Add note</button>
	</div>
</div>
<p class="mb-3 text-xs text-base-500">
	Memory says where and how to look (numbering schemes, where tables sit, abbreviations, earlier mistakes). Agents
	never cite it and never answer a value from it: every answer still comes from cited document evidence.
</p>

{#if error}
	<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
{:else if !rows.length && loading}
	<div class="py-16"><Spinner className="size-5" /></div>
{:else if !rows.length}
	<div class="py-12 text-center text-sm text-base-500">No memory notes match.</div>
{:else}
	<div class="overflow-x-auto rounded-2xl border border-base-150 dark:border-base-800">
		<table class="w-full text-left text-sm">
			<thead class="border-b border-base-150 text-xs text-base-500 dark:border-base-800">
				<tr>
					<th class="px-3 py-2 font-medium">Scope</th>
					<th class="px-3 py-2 font-medium">Topic</th>
					<th class="px-3 py-2 font-medium">Note</th>
					<th class="px-3 py-2 font-medium">Source</th>
					<th class="px-3 py-2 text-right font-medium">Hits</th>
					<th class="px-3 py-2 font-medium">Status</th>
					<th class="px-3 py-2 font-medium">Updated</th>
				</tr>
			</thead>
			<tbody class="divide-y divide-base-100 dark:divide-base-800">
				{#each rows as r (r.id)}
					<tr class="align-top">
						<td class="max-w-40 px-3 py-2.5">
							<div class="text-xs text-base-500">{MEMORY_SCOPE_LABEL[r.scope_kind] ?? r.scope_kind}</div>
							<div class="truncate text-xs" title={r.scope_key}>{r.scope_label ?? r.scope_key}</div>
						</td>
						<td class="px-3 py-2.5 font-mono text-xs">{r.topic}</td>
						<td class="min-w-64 px-3 py-2.5">
							{#if editing === r.id}
								<div class="space-y-2">
									<textarea class="{field} w-full" rows="3" bind:value={eContent} aria-label="Note"></textarea>
									<div class="flex flex-wrap gap-2">
										<input class="{field} w-36 text-xs" bind:value={eTopic} placeholder="Topic" aria-label="Topic" />
										<input class="{field} min-w-40 flex-1 text-xs" bind:value={eComment} placeholder="Comment (why)" aria-label="Comment" />
									</div>
									<div class="flex gap-2">
										<button
											class={pill}
											disabled={!eContent.trim() || busy === `${r.id}:edit`}
											onclick={() =>
												act(r, 'edit', {
													content: eContent,
													topic: eTopic.trim() || undefined,
													comment: eComment.trim() || undefined
												})}>{busy === `${r.id}:edit` ? 'Saving…' : 'Save'}</button
										>
										<button class={pill} onclick={() => (editing = null)}>Cancel</button>
									</div>
								</div>
							{:else}
								<div class="whitespace-pre-wrap">{r.content}</div>
								{#if r.review_comment}<div class="mt-0.5 text-xs text-base-500">“{r.review_comment}”</div>{/if}
								<div class="mt-1.5 flex flex-wrap gap-1">
									{#each ACTIONS_FOR[r.status] ?? [] as a (a)}
										<button class={pill} disabled={!!busy} onclick={() => act(r, a)}
											>{busy === `${r.id}:${a}` ? '…' : ACTION_LABEL[a]}</button
										>
									{/each}
									{#if EDITABLE.includes(r.status)}
										<button class={pill} disabled={!!busy} onclick={() => startEdit(r)}>Edit</button>
									{/if}
									<button class={pill} onclick={() => (history = r)}>History</button>
								</div>
							{/if}
						</td>
						<td class="px-3 py-2.5 text-xs whitespace-nowrap">{sourceLabel(r)}</td>
						<td class="px-3 py-2.5 text-right text-xs tabular-nums">{r.hits}</td>
						<td class="px-3 py-2.5"><StatusBadge label={r.status} tone={STATUS_TONE[r.status] ?? 'gray'} /></td>
						<td class="px-3 py-2.5 text-xs whitespace-nowrap text-base-500">{when(r.updated_at ?? r.created_at)}</td>
					</tr>
				{/each}
			</tbody>
		</table>
	</div>
	<div class="mt-3 flex items-center justify-between text-xs text-base-500">
		<span>{rows.length} of {total}</span>
		{#if rows.length < total}
			<button class={btn} disabled={loading} onclick={() => load(true)}>{loading ? 'Loading…' : 'Load more'}</button>
		{/if}
	</div>
{/if}

{#if history}
	<MemoryHistoryDrawer entry={history} onClose={() => (history = null)} />
{/if}

<!-- add note -->
<Modal bind:show={showAdd} title="Add a memory note">
	<div class="space-y-3 text-sm">
		<label class="block">
			<span class="mb-1 block text-xs text-base-500">Scope</span>
			<select class="{field} w-full" bind:value={nKind} onchange={() => (nTarget = '')}>
				{#each NOTE_KINDS as k (k)}
					<option value={k}>{MEMORY_SCOPE_LABEL[k]}</option>
				{/each}
			</select>
		</label>
		{#if nKind === 'pack'}
			<label class="block">
				<span class="mb-1 block text-xs text-base-500">Document</span>
				<select class="{field} w-full" bind:value={nTarget}>
					<option value="">{docs ? 'Choose a document…' : 'Loading…'}</option>
					{#each documents as d (d.document_id)}
						<option value={d.document_id}>{d.title || d.filename}</option>
					{/each}
				</select>
			</label>
		{:else if nKind === 'template'}
			<label class="block">
				<span class="mb-1 block text-xs text-base-500">Workbook template (same header layout)</span>
				<select class="{field} w-full" bind:value={nTarget}>
					<option value="">{workbooks ? 'Choose a workbook…' : 'Loading…'}</option>
					{#if templateScopes.length}
						<optgroup label="Templates with notes">
							{#each templateScopes as s (s.key)}
								<option value="sig:{s.key}">{s.label ?? s.key}</option>
							{/each}
						</optgroup>
					{/if}
					{#if workbooks?.length}
						<optgroup label="Workbooks">
							{#each workbooks as w (w.id)}
								<option value="wb:{w.id}">{w.filename}</option>
							{/each}
						</optgroup>
					{/if}
				</select>
			</label>
		{:else if nKind === 'user'}
			<label class="block">
				<span class="mb-1 block text-xs text-base-500">User</span>
				<input class="{field} w-full" bind:value={nTarget} placeholder="User key" />
			</label>
		{/if}
		<label class="block">
			<span class="mb-1 block text-xs text-base-500">Topic</span>
			<input class="{field} w-full" bind:value={nTopic} placeholder="e.g. numbering, layout, abbreviations" />
		</label>
		<label class="block">
			<span class="mb-1 block text-xs text-base-500">Note</span>
			<textarea
				class="{field} w-full"
				rows="4"
				bind:value={nContent}
				placeholder="How to find or read something, e.g. “tank fabrication drawings are numbered 020-T-1xxx”"
			></textarea>
		</label>
		<p class="text-xs text-base-500">Admin notes are active at once. Agents read them as hints, never as evidence.</p>
	</div>
	{#snippet footer()}
		<button class={btn} onclick={() => (showAdd = false)}>Cancel</button>
		<button class={btnPrimary} disabled={!canAdd || saving} onclick={addNote}>{saving ? 'Adding…' : 'Add note'}</button>
	{/snippet}
</Modal>

<!-- preview -->
<Modal bind:show={showPreview} title="What the agent reads" size="max-w-3xl">
	<div class="space-y-3 text-sm">
		<div class="flex flex-wrap items-end gap-2">
			<label class="min-w-48 flex-1">
				<span class="mb-1 block text-xs text-base-500">Document</span>
				<select class="{field} w-full" bind:value={pVersion}>
					<option value="">No document</option>
					{#each documents as d (d.document_id)}
						<option value={d.version_id}>{d.title || d.filename}</option>
					{/each}
				</select>
			</label>
			<label class="min-w-48 flex-1">
				<span class="mb-1 block text-xs text-base-500">Workbook</span>
				<select class="{field} w-full" bind:value={pWorkbook}>
					<option value="">No workbook</option>
					{#if templateScopes.length}
						<optgroup label="Templates with notes">
							{#each templateScopes as s (s.key)}
								<option value="sig:{s.key}">{s.label ?? s.key}</option>
							{/each}
						</optgroup>
					{/if}
					{#if workbooks?.length}
						<optgroup label="Workbooks">
							{#each workbooks as w (w.id)}
								<option value="wb:{w.id}">{w.filename}</option>
							{/each}
						</optgroup>
					{/if}
				</select>
			</label>
			<label class="w-36">
				<span class="mb-1 block text-xs text-base-500">User (optional)</span>
				<input class="{field} w-full" bind:value={pUser} placeholder="User key" />
			</label>
			<button class={btnPrimary} disabled={previewing} onclick={runPreview}>{previewing ? 'Rendering…' : 'Preview'}</button>
		</div>

		{#if previewError}
			<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{previewError}</div>
		{:else if preview}
			{#if !preview.enabled}
				<div class="rounded-2xl bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">
					Agent memory is off (Admin → Processing): agents read nothing right now. This is what they would read
					once it is on.
				</div>
			{/if}
			<div class="flex flex-wrap gap-1 text-xs">
				{#each preview.scopes as s (`${s.kind}|${s.key}`)}
					<span class="rounded-full bg-base-100 px-2 py-0.5 dark:bg-base-800"
						>{MEMORY_SCOPE_LABEL[s.kind] ?? s.kind}: {s.label ?? s.key}</span
					>
				{/each}
				<span class="ml-auto font-mono text-base-500" title="Memory version (part of cache keys)">version {preview.version}</span>
			</div>
			{#each Object.entries(preview.files) as [path, text] (path)}
				<div>
					<div class="mb-1 font-mono text-xs text-base-500">{path}</div>
					<pre class="overflow-x-auto rounded-xl bg-base-50 p-3 text-xs whitespace-pre-wrap break-words dark:bg-base-900">{text}</pre>
				</div>
			{:else}
				<div class="py-6 text-center text-xs text-base-500">No active notes apply: the agent reads no memory here.</div>
			{/each}
		{/if}
	</div>
</Modal>
