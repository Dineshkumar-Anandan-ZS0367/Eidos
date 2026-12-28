<script lang="ts">
	// One message. User: raised blue bubble with its file cards above. Assistant: a porcelain bubble with the badge
	// of the engine that answered (meta.engine), a "files still processing" notice, agent steps, the markdown
	// answer, verification, sources (physical cards) and copy / regenerate / sources actions.
	import { renderMarkdown } from '$lib/utils/markdown';
	import { toast } from '$lib/stores/toast';
	import type { PendingFile } from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';
	import TactileButton from '$lib/components/skeuo/TactileButton.svelte';
	import SourceCards from './SourceCards.svelte';
	import AttachmentCards from './AttachmentCards.svelte';
	import VerificationBadge from './VerificationBadge.svelte';
	import DrawingPreview from './DrawingPreview.svelte';
	import type { UiMessage } from './types';

	let {
		message,
		canRegenerate = false,
		onRegenerate
	}: { message: UiMessage; canRegenerate?: boolean; onRegenerate?: () => void } = $props();

	const html = $derived(message.role === 'assistant' ? renderMarkdown(message.content) : '');
	const meta = $derived(message.meta ?? {});
	const pending = $derived<PendingFile[]>(message.pendingFiles ?? meta.pending_files ?? []);
	const pendingNames = $derived(
		pending.map((p) => (typeof p === 'string' ? p : p.filename || p.version_id?.slice(0, 8) || 'file'))
	);
	const sources = $derived(message.sources ?? []);
	// Evidence engine: the agent's steps (live from `step` events, else stored in meta.evidence.steps)
	const steps = $derived(message.steps?.length ? message.steps : (meta.evidence?.steps ?? []));
	let showSteps = $state(false);
	let showSources = $state(false);
	let copied = $state(false);

	const copy = async () => {
		try {
			await navigator.clipboard.writeText(message.content);
			copied = true;
			setTimeout(() => (copied = false), 1500);
		} catch {
			toast.error('Copy failed');
		}
	};

	// which engine answered: meta.engine (server) once known, else the engine the message was sent with
	const answeredBy = $derived<'toc' | 'evidence' | null>(
		(meta.engine as 'toc' | 'evidence' | null | undefined) ?? message.requestedEngine ?? null
	);
	const confirmed = $derived(!!meta.engine);
	const mismatch = $derived(
		!!meta.engine && !!message.requestedEngine && meta.engine !== message.requestedEngine && !meta.engine_fallback
	);
	const ENGINE = {
		toc: { label: 'Standard', icon: 'search', cls: 'sk-badge--cool' },
		evidence: { label: 'Evidence', icon: 'layers', cls: 'sk-badge--warm' }
	} as const;
</script>

{#if message.role === 'user'}
	<div class="sk-spring-in flex flex-col items-end gap-2">
		{#if message.attachments?.length}
			<AttachmentCards attachments={message.attachments} />
		{/if}
		{#if message.content}
			<div
				class="sk-bubble-user max-w-[85%] px-4 py-2.5 text-[15px] leading-7 whitespace-pre-wrap break-words sm:px-5"
			>
				<span class="sr-only">You: </span>{message.content}
			</div>
		{/if}
	</div>
{:else}
	<div class="group sk-spring-in">
		<div class="sk-bubble-assistant px-4 py-3.5 sm:px-5">
			<div class="mb-2 flex flex-wrap items-center gap-1.5">
				<span class="sr-only">Assistant answer.</span>
				{#if answeredBy}
					{@const e = ENGINE[answeredBy] ?? ENGINE.toc}
					<span
						class="sk-badge {e.cls}"
						title={confirmed
							? `Answered by the ${e.label} engine`
							: `Sent to the ${e.label} engine (waiting for the answer)`}
					>
						<Icon name={e.icon} class="size-3" strokeWidth={2.2} />
						{e.label}{confirmed ? '' : '…'}
						<span class="sr-only">engine</span>
					</span>
				{/if}
				{#if meta.engine_fallback}
					<span class="sk-badge sk-badge--warn" title={meta.engine_fallback}
						><Icon name="alert" class="size-3" />Fallback</span
					>
				{/if}
			</div>
			{#if pendingNames.length}
				<div class="sk-inset mb-3 flex items-start gap-2 rounded-2xl px-3.5 py-2.5 text-sm" role="status">
					<Icon name="clock" class="mt-0.5 size-4 shrink-0 text-[var(--sk-warn)]" />
					<span class="sk-ink-2">
						{pendingNames.length === 1 ? '1 file is' : `${pendingNames.length} files are`} still processing:
						<span class="font-medium">{pendingNames.join(', ')}</span>. This answer uses only the files that
						are ready.
					</span>
				</div>
			{/if}

			{#if steps.length && !(message.streaming && !message.content)}
				<div class="mb-2">
					<button
						class="sk-focusable sk-muted flex min-h-8 items-center gap-1 rounded-lg text-xs hover:text-[var(--sk-ink)]"
						aria-expanded={showSteps}
						onclick={() => (showSteps = !showSteps)}
					>
						<Icon name={showSteps ? 'chevron-down' : 'chevron-right'} class="size-3.5" />
						Evidence agent · {steps.length} step{steps.length === 1 ? '' : 's'}
					</button>
					{#if showSteps}
						<ol class="sk-inset fade-in mt-1.5 space-y-1 rounded-xl px-3 py-2 text-xs">
							{#each steps as st, i (`${st.n}|${i}`)}
								<li class="sk-ink-2 flex gap-2">
									<span class="sk-num sk-muted w-4 shrink-0 text-right">{st.n ?? i + 1}</span>
									<span class="min-w-0"
										><span class="font-mono text-[10.5px] text-[var(--sk-warm-ink)]">{st.tool}</span>
										{st.summary}</span
									>
								</li>
							{/each}
						</ol>
					{/if}
				</div>
			{/if}

			{#if message.streaming && !message.content}
				<div class="sk-muted flex min-h-7 items-center gap-2 text-[15px]" role="status">
					<span class="sk-led sk-led--{answeredBy === 'evidence' ? 'warm' : 'info'} sk-led--pulse" aria-hidden="true"
					></span>
					<span class="truncate"
						>{steps.length ? steps[steps.length - 1].summary : 'Searching the documents…'}</span
					>
				</div>
			{:else}
				<div class="markdown sk-ink text-[15px] leading-7 {message.streaming ? 'stream-caret-last' : ''}">
					<!-- sanitised by DOMPurify in renderMarkdown -->
					{@html html}
				</div>
				{#if meta.drawing && !message.streaming}
					<DrawingPreview drawing={meta.drawing} />
				{/if}
			{/if}

			{#if message.errorText || meta.error}
				<div
					class="mt-2 flex items-start gap-2 rounded-2xl px-3.5 py-2.5 text-sm"
					style="background: var(--sk-bad-soft); color: var(--sk-bad)"
					role="alert"
				>
					<Icon name="x-circle" class="mt-0.5 size-4 shrink-0" />
					{message.errorText || meta.error}
				</div>
			{/if}
			{#if meta.engine_fallback}
				<div class="sk-muted mt-2 text-xs" title={meta.engine_fallback}>
					The Evidence engine was not available; this answer comes from the Standard engine.
				</div>
			{:else if mismatch}
				<div class="sk-muted mt-2 text-xs">
					Sent to the {ENGINE[message.requestedEngine ?? 'toc'].label} engine, answered by the
					{ENGINE[(meta.engine as 'toc' | 'evidence') ?? 'toc']?.label ?? meta.engine} engine.
				</div>
			{/if}
			{#if message.stopped}
				<div class="sk-muted mt-1 text-xs">Stopped.</div>
			{/if}
		</div>

		{#if !message.streaming}
			{#if showSources}
				<SourceCards {sources} open showHeader={false} />
			{/if}

			<div class="mt-2 flex flex-wrap items-center gap-1 pl-1">
				<TactileButton variant="ghost" round size="sm" icon={copied ? 'check' : 'copy'} label={copied ? 'Copied' : 'Copy'} onclick={copy} />
				{#if canRegenerate}
					<TactileButton variant="ghost" round size="sm" icon="refresh" label="Regenerate" onclick={() => onRegenerate?.()} />
				{/if}
				{#if sources.length}
					<button class="sk-chip ml-1" aria-expanded={showSources} aria-pressed={showSources} onclick={() => (showSources = !showSources)}>
						<Icon name="document" class="size-3.5" />
						Sources · {sources.length}
					</button>
				{/if}
				{#if meta.verification}
					<span class="ml-1"><VerificationBadge v={meta.verification} /></span>
				{/if}
				{#if meta.uncertain && sources.length}
					<span class="sk-badge sk-badge--warn ml-1"
						><Icon name="alert" class="size-3" />Partly based on unconfirmed links</span
					>
				{/if}
				{#if typeof meta.latency_ms === 'number'}
					<span class="sk-num sk-muted ml-1.5 text-[11px]" title="Answer time"
						><span class="sr-only">Answer time </span>{(meta.latency_ms / 1000).toFixed(1)} s</span
					>
				{/if}
			</div>
		{/if}
	</div>
{/if}
