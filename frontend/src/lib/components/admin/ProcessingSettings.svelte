<script lang="ts">
	// Processing switches (stored in the generic processing profile): vision extraction, cross-model
	// confirmation for extraction and chat, LLM answers, workers and Docling concurrency; Evidence RAG: visual index
	// (ColQwen) and the default chat engine; Agent memory: the profile `memory` block (only changed fields are sent).
	import { onMount } from 'svelte';
	import {
		getAdminSettings,
		getDoclingPresets,
		saveAdminSettings,
		type AdminSettings,
		type AdminSettingsUpdate,
		type DoclingPreset,
		type MemorySettings
	} from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import Switch from '$lib/components/ui/Switch.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';

	let orig = $state<AdminSettings | null>(null);
	let form = $state<AdminSettings | null>(null);
	let error = $state('');
	let saving = $state(false);
	let presets = $state<DoclingPreset[]>([]);

	const clone = (s: AdminSettings): AdminSettings => ({
		...s,
		visual_indexing: s.visual_indexing ?? true,
		default_chat_engine: s.default_chat_engine ?? 'toc',
		evidence_pipeline: s.evidence_pipeline ?? 'v1',
		cross_model_confirmation: { ...(s.cross_model_confirmation ?? { extraction: false, chat: false }) },
		memory: s.memory
			? { ...s.memory, conversation: { ...s.memory.conversation }, copilot: { ...s.memory.copilot } }
			: undefined
	});

	/** Only the memory fields that differ from the saved ones (undefined when none). */
	const memoryChanges = (now?: MemorySettings, was?: MemorySettings): AdminSettingsUpdate['memory'] => {
		if (!now || !was) return undefined;
		const out: NonNullable<AdminSettingsUpdate['memory']> = {};
		for (const k of ['enabled', 'agent_proposals', 'auto_activate_from_hitl'] as const)
			if (now[k] !== was[k]) out[k] = now[k];
		for (const k of ['max_entry_chars', 'max_chars_per_scope', 'max_proposals_per_answer'] as const) {
			const v = Math.max(k === 'max_proposals_per_answer' ? 0 : 1, Math.round(Number(now[k]) || 0));
			if (v !== Number(was[k])) out[k] = v;
		}
		if (now.conversation.enabled !== was.conversation.enabled)
			out.conversation = { enabled: now.conversation.enabled };
		const cp: NonNullable<NonNullable<AdminSettingsUpdate['memory']>['copilot']> = {};
		for (const k of MEMORY_COPILOT) if (now.copilot[k] !== was.copilot[k]) cp[k] = now.copilot[k];
		if (Object.keys(cp).length) out.copilot = cp;
		return Object.keys(out).length ? out : undefined;
	};

	const MEMORY_COPILOT = ['plan_hints', 'learn_from_schema', 'learn_from_corrections', 'learn_from_aliases'] as const;
	const MEMORY_SWITCHES: { key: 'enabled' | 'agent_proposals' | 'auto_activate_from_hitl'; label: string; hint: string }[] = [
		{
			key: 'enabled',
			label: 'Agent memory',
			hint: 'Agents read the active notes (how to find and read things in these documents and workbooks). Notes are never evidence: every answer is still cited from the documents.'
		},
		{
			key: 'agent_proposals',
			label: 'Agents may propose notes',
			hint: 'The Evidence agent can suggest notes. They wait in Admin → Memory as Proposed until approved.'
		},
		{
			key: 'auto_activate_from_hitl',
			label: 'Activate notes from human decisions',
			hint: 'Notes learned from approved schemas, corrections and aliases go active at once. Off: they wait for review.'
		}
	];
	const MEMORY_COPILOT_LABEL: Record<(typeof MEMORY_COPILOT)[number], { label: string; hint: string }> = {
		plan_hints: { label: 'Copilot: use memory when planning', hint: 'The query planner sees the workbook and document notes.' },
		learn_from_schema: { label: 'Copilot: learn from approved schemas', hint: 'One note per sheet of an approved workbook schema.' },
		learn_from_corrections: { label: 'Copilot: learn from corrections', hint: 'Why a value was corrected or rejected (never the value).' },
		learn_from_aliases: { label: 'Copilot: learn from aliases', hint: 'Location names confirmed or edited in schema review.' }
	};
	const MEMORY_LIMITS: { key: 'max_entry_chars' | 'max_chars_per_scope' | 'max_proposals_per_answer'; label: string; hint: string }[] = [
		{ key: 'max_entry_chars', label: 'Longest note (characters)', hint: 'Longer notes are refused.' },
		{
			key: 'max_chars_per_scope',
			label: 'Memory per scope (characters)',
			hint: 'Read into the agent prompt; topics beyond it go to files the agent opens when relevant.'
		},
		{ key: 'max_proposals_per_answer', label: 'Proposals per answer', hint: 'Notes the agent may propose in one answer.' }
	];

	onMount(async () => {
		try {
			getDoclingPresets()
				.then((r) => (presets = r.presets ?? []))
				.catch(() => (presets = []));
			const s = await getAdminSettings();
			orig = clone(s);
			form = clone(s);
		} catch (e) {
			error = (e as Error).message;
		}
	});

	const changed = $derived(!!form && !!orig && JSON.stringify(form) !== JSON.stringify(orig));

	const save = async () => {
		if (!form) return;
		saving = true;
		try {
			const num = (v: unknown) => (v === null || v === undefined || v === '' ? undefined : Math.max(1, Number(v) || 1));
			const body: AdminSettingsUpdate = {
				...form,
				memory: memoryChanges(form.memory, orig?.memory),
				workers: Number(form.workers) || 1,
				docling_concurrency: Number(form.docling_concurrency) || 1,
				vision_concurrency: num(form.vision_concurrency),
				verifier_concurrency: num(form.verifier_concurrency),
				reasoning_concurrency: num(form.reasoning_concurrency),
				visual_embedding_concurrency: num(form.visual_embedding_concurrency),
				classifier_concurrency: num(form.classifier_concurrency)
			};
			const s = (await saveAdminSettings(body)) ?? form;
			orig = clone(s);
			form = clone(s);
			toast.success('Processing settings saved. New runs use them.');
		} catch (e) {
			toast.error(`Save: ${(e as Error).message}`);
		} finally {
			saving = false;
		}
	};

	const row = 'flex items-center gap-4 py-4';
</script>

{#if error}
	<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
{:else if !form}
	<div class="py-16"><Spinner className="size-5" /></div>
{:else}
	<section class="divide-y divide-base-100 rounded-3xl border border-base-200 px-5 dark:divide-base-850 dark:border-base-800">
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Vision extraction</div>
				<div class="text-xs text-base-500">Send diagram crops to the vision model to read components and connections.</div>
			</div>
			<Switch bind:checked={form.vision_extraction} label="Vision extraction" />
		</div>
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Docling VLM pipeline (Granite Docling)</div>
				<div class="text-xs text-base-500">
					Pages go through Docling's VLM pipeline (legends, notes, small or rotated tables). Falls back to
					the standard pipeline if the model fails. The model must be installed on the Docling server.
				</div>
				{#if form.docling_vlm_pipeline}
					<div class="mt-2 flex flex-wrap items-center gap-2">
						{#if presets.length}
							<select
								class="w-72 rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-base-400 dark:border-base-750"
								bind:value={form.docling_vlm_preset}
								title="VLM presets offered by your Docling server"
							>
								{#if form.docling_vlm_preset && !presets.some((p) => p.id === form?.docling_vlm_preset)}
									<option value={form.docling_vlm_preset}>{form.docling_vlm_preset}</option>
								{/if}
								{#each presets as p (p.id)}
									<option value={p.id} title={p.description ?? ''}>{p.name} ({p.id})</option>
								{/each}
							</select>
						{:else}
							<input
								class="w-64 rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-base-400 dark:border-base-750"
								placeholder="granite_docling_v2_500m"
								bind:value={form.docling_vlm_preset}
								title="VLM preset id on the Docling server (Docling server not reachable for the list)"
							/>
						{/if}
						<select
							class="rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-base-400 dark:border-base-750"
							bind:value={form.docling_vlm_scope}
							title="Which pages use the VLM pipeline"
						>
							<option value="drawings">Drawing pages only (recommended)</option>
							<option value="all">All pages (slower)</option>
						</select>
					</div>
				{/if}
			</div>
			<Switch bind:checked={form.docling_vlm_pipeline} label="Granite Docling VLM" />
		</div>
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Cross-model confirmation: extraction</div>
				<div class="text-xs text-base-500">A second model checks the components and connections read from drawings.</div>
			</div>
			<Switch bind:checked={form.cross_model_confirmation.extraction} label="Confirm extraction" />
		</div>
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Cross-model confirmation: chat</div>
				<div class="text-xs text-base-500">A second model checks each answer against its sources (the Supported badge).</div>
			</div>
			<Switch bind:checked={form.cross_model_confirmation.chat} label="Confirm chat answers" />
		</div>
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Chat answers use the LLM</div>
				<div class="text-xs text-base-500">Off: answers are assembled from the retrieved sources without a language model.</div>
			</div>
			<Switch bind:checked={form.chat_use_llm} label="Chat uses LLM" />
		</div>
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Visual index (ColQwen)</div>
				<div class="text-xs text-base-500">
					Index page images and drawing views for visual search when an Evidence index is built. Needs the
					Visual embedding model enabled in Models; page images are sent to that server.
				</div>
			</div>
			<Switch bind:checked={form.visual_indexing} label="Visual index" />
		</div>
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Default chat engine</div>
				<div class="text-xs text-base-500">
					Engine of new chats. Standard routes questions through the table of contents; Evidence also searches
					drawings and page images and shows its steps. Each chat can switch.
				</div>
			</div>
			<select
				class="rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-base-400 dark:border-base-750"
				bind:value={form.default_chat_engine}
			>
				<option value="toc">Standard</option>
				<option value="evidence">Evidence</option>
			</select>
		</div>
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Evidence pipeline</div>
				<div class="text-xs text-base-500">
					v1: the agent searches step by step. v2: the question is split into sub-questions, each searched in
					every source, then merged with conflicts and gaps before the agent answers.
				</div>
			</div>
			<select
				class="rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-base-400 dark:border-base-750"
				bind:value={form.evidence_pipeline}
			>
				<option value="v1">v1</option>
				<option value="v2">v2</option>
			</select>
		</div>
		<div class={row}>
			<div class="flex-1">
				<div class="text-sm font-medium">Workers</div>
				<div class="text-xs text-base-500">Pages processed in parallel by a run.</div>
			</div>
			<input
				class="w-24 rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-right text-sm outline-none focus:border-base-400 dark:border-base-750"
				inputmode="numeric"
				bind:value={form.workers}
			/>
		</div>
	</section>

	<section class="mt-6 divide-y divide-base-100 rounded-3xl border border-base-200 px-5 dark:divide-base-850 dark:border-base-800">
		<div class="py-4">
			<div class="text-sm font-medium">Parallel API calls</div>
			<div class="text-xs text-base-500">
				How many requests each model receives at the same time. Pages, drawing views and tiles are all analysed
				in parallel up to these limits. Raise them while the model server keeps up (watch its GPU memory and
				latency); new runs use the new values.
			</div>
		</div>
		{#each [
			{ key: 'vision_concurrency', label: 'Vision model', hint: 'Diagram / view analysis (the slowest step on drawing pages).' },
			{ key: 'verifier_concurrency', label: 'Cross-model confirmation', hint: 'Second-model checks of extractions and answers.' },
			{ key: 'reasoning_concurrency', label: 'Reasoning model', hint: 'Chat answers and summaries.' },
			{ key: 'visual_embedding_concurrency', label: 'Visual embedding (ColQwen)', hint: 'Page images and drawing views embedded at once (3 to 6 s each).' },
			{ key: 'classifier_concurrency', label: 'Domain classifier', hint: 'Classification calls for units the rules leave open.' },
			{ key: 'docling_concurrency', label: 'Docling (incl. Granite VLM)', hint: "Page batches sent to Docling Serve at once; match the server's DOCLING_WORKERS." }
		] as f (f.key)}
			<div class={row}>
				<div class="flex-1">
					<div class="text-sm font-medium">{f.label}</div>
					<div class="text-xs text-base-500">{f.hint}</div>
				</div>
				<input
					class="w-24 rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-right text-sm outline-none focus:border-base-400 dark:border-base-750"
					inputmode="numeric"
					bind:value={(form as Record<string, unknown>)[f.key]}
				/>
			</div>
		{/each}
	</section>
	{#if form.memory}
		<section class="mt-6 divide-y divide-base-100 rounded-3xl border border-base-200 px-5 dark:divide-base-850 dark:border-base-800">
			<div class="py-4">
				<div class="text-sm font-medium">Agent memory</div>
				<div class="text-xs text-base-500">
					Short notes on how to find or read things (numbering schemes, where tables sit, what an abbreviation
					means). Review them in <a class="underline" href="/admin?tab=memory">Admin → Memory</a>.
				</div>
			</div>
			{#each MEMORY_SWITCHES as f (f.key)}
				<div class={row}>
					<div class="flex-1">
						<div class="text-sm font-medium">{f.label}</div>
						<div class="text-xs text-base-500">{f.hint}</div>
					</div>
					<Switch bind:checked={form.memory[f.key]} label={f.label} />
				</div>
			{/each}
			<div class={row}>
				<div class="flex-1">
					<div class="text-sm font-medium">Conversation memory</div>
					<div class="text-xs text-base-500">
						Evidence chats keep a running summary so follow-up questions ("and its rating?") resolve to what was cited before.
					</div>
				</div>
				<Switch bind:checked={form.memory.conversation.enabled} label="Conversation memory" />
			</div>
			{#each MEMORY_COPILOT as k (k)}
				<div class={row}>
					<div class="flex-1">
						<div class="text-sm font-medium">{MEMORY_COPILOT_LABEL[k].label}</div>
						<div class="text-xs text-base-500">{MEMORY_COPILOT_LABEL[k].hint}</div>
					</div>
					<Switch bind:checked={form.memory.copilot[k]} label={MEMORY_COPILOT_LABEL[k].label} />
				</div>
			{/each}
			{#each MEMORY_LIMITS as f (f.key)}
				<div class={row}>
					<div class="flex-1">
						<div class="text-sm font-medium">{f.label}</div>
						<div class="text-xs text-base-500">{f.hint}</div>
					</div>
					<input
						class="w-24 rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-right text-sm outline-none focus:border-base-400 dark:border-base-750"
						inputmode="numeric"
						bind:value={form.memory[f.key]}
					/>
				</div>
			{/each}
		</section>
	{/if}
	<div class="mt-4 flex items-center justify-end gap-3">
		{#if changed}<span class="text-xs text-base-500">Unsaved changes</span>{/if}
		<button
			class="rounded-full border border-base-200 px-4 py-1.5 text-sm hover:bg-base-50 disabled:opacity-30 dark:border-base-750 dark:hover:bg-base-800"
			disabled={!changed}
			onclick={() => orig && (form = clone(orig))}>Reset</button
		>
		<button
			class="rounded-full bg-base-900 px-4 py-1.5 text-sm text-white transition hover:opacity-85 disabled:opacity-30 dark:bg-base-0 dark:text-base-900"
			disabled={!changed || saving}
			onclick={save}>{saving ? 'Saving…' : 'Save'}</button
		>
	</div>
{/if}
