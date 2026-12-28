<script lang="ts" module>
	/** One evidence item as the trace links it: its "E<n>" label target, page and the queries that found it. */
	export type TraceEvidence = { doc: string | null; page: number | null; href: string | null; queryIds: string[] };
</script>

<script lang="ts">
	// Why an answer has its status (docs/Accuracy-Enrich/copilot-evidence.md Parts 10.2/10.3): the spec answer
	// status, the applicability decision, calculation errors, the sufficiency decision of the adjudicator, the
	// 9 confidence factors (with the acceptance thresholds of the domain) and the query plan the orchestrator ran
	// (each query: intent, text, retrieval modes, what it found; evidence found by it links to the evidence list).
	// Used by the cell diagnosis (Workbook tab) and the evidence drawer (Results tab).
	import type {
		AcceptanceInfo,
		ConfidenceFactors,
		OrchestrationTrace,
		QueryTrace,
		SufficiencyInfo,
		ViewerStyle
	} from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import { RETRIEVAL_LABEL } from './util';
	import { configCss, humanize } from './viewerUtil';
	import {
		CONFIDENCE_FACTORS,
		INTENT_LABEL,
		SOURCE_LABEL,
		actionMeta,
		factorLabel,
		factorTone,
		specStatusLabel,
		sufficiencyMeta
	} from './answerTrace';

	let {
		specStatus = null,
		specStatusLabel: labelIn = null,
		styles,
		factors = null,
		acceptance = null,
		calculationErrors = null,
		sufficiency = null,
		applicability = null,
		validation = null,
		traceLoading = false,
		traceError = '',
		evidence = [],
		onEvidence = null,
		idPrefix = 'at'
	}: {
		specStatus?: string | null;
		specStatusLabel?: string | null;
		/** spec status styles (answerTrace.specStatusStyles) */
		styles: Record<string, ViewerStyle>;
		factors?: ConfidenceFactors | null;
		acceptance?: AcceptanceInfo | null;
		calculationErrors?: string[] | null;
		sufficiency?: SufficiencyInfo | null;
		applicability?: { action?: string | null; reason?: string | null; source?: string | null; rule?: string | null } | null;
		/** the answer's validation (GET /answers/{id}): orchestration, full sufficiency (follow-ups, round) */
		validation?: Record<string, unknown> | null;
		traceLoading?: boolean;
		traceError?: string;
		/** evidence in the order of the "E<n>" labels of the host */
		evidence?: TraceEvidence[];
		onEvidence?: ((i: number) => void) | null;
		idPrefix?: string;
	} = $props();

	const obj = (v: unknown): Record<string, unknown> | null =>
		v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null;

	const orch = $derived(obj(validation?.orchestration) as OrchestrationTrace | null);
	const queries = $derived<QueryTrace[]>(Array.isArray(orch?.queries) ? orch!.queries : []);
	// the diagnosis carries {decision, reason, missing}; the answer adds follow_up + round
	const suff = $derived.by((): SufficiencyInfo | null => {
		const full = obj(validation?.sufficiency) as SufficiencyInfo | null;
		if (!sufficiency && !full) return null;
		return { ...(full ?? {}), ...(sufficiency ?? {}), follow_up: full?.follow_up ?? sufficiency?.follow_up ?? [], round: full?.round ?? sufficiency?.round ?? null };
	});
	const factorRows = $derived.by(() => {
		const f = factors ?? (obj(validation?.confidence_factors) as ConfidenceFactors | null);
		if (!f) return [];
		const known = CONFIDENCE_FACTORS.map((x) => ({ ...x, v: f[x.key] }));
		const extra = Object.keys(f)
			.filter((k) => !CONFIDENCE_FACTORS.some((x) => x.key === k))
			.map((k) => ({ key: k, label: factorLabel(k), hint: '', lower: false, v: f[k] }));
		return [...known, ...extra].filter((x) => x.v !== undefined);
	});
	const acc = $derived(acceptance ?? (obj(validation?.acceptance) as AcceptanceInfo | null));
	const st = $derived(specStatus ?? ((validation?.spec_status as string | undefined) || null));
	const stLabel = $derived(labelIn || (st ? specStatusLabel(styles, st) : ''));
	const app = $derived(applicability?.action ? applicability : null);

	const pct = (v: number) => `${Math.round(Math.max(0, Math.min(1, v)) * 100)}%`;
	const evFor = (qid: string) => evidence.map((e, i) => (e.queryIds.includes(qid) ? i : -1)).filter((i) => i >= 0);
	const norm = (s: string | null | undefined) => (s ?? '').replace(/\s+/g, '').toUpperCase();
	/** A page the query found, linked through an evidence item on the same document and page when there is one. */
	const topHref = (t: { doc?: string | null; page?: number | null }) => {
		if (!t.doc || !t.page) return null;
		const hit = evidence.find((e) => e.href && e.page === t.page && norm(e.doc) === norm(t.doc));
		return hit?.href ?? null;
	};
	const sectionTitle = 'mb-1.5 text-xs font-medium tracking-wide text-base-500 uppercase';
	const chip = 'rounded-full px-1.5 text-[10px] font-medium';
</script>

<!-- answer status -->
{#if st || app || calculationErrors?.length}
	<section aria-labelledby="{idPrefix}-status" class="space-y-2">
		<h3 id="{idPrefix}-status" class={sectionTitle}>Answer status</h3>
		<div class="flex flex-wrap items-center gap-2">
			{#if st}
				<span class="rounded-full px-2.5 py-0.5 text-sm font-medium" style={configCss(styles[st], 'swatch')} title="Spec answer status ({st})">{stLabel}</span>
			{/if}
			{#if app}
				{@const m = actionMeta(app.action)}
				<span class="inline-flex items-center gap-1.5 text-xs text-base-600 dark:text-base-300" title={m.hint}>
					<span class="inline-flex h-4 min-w-4 items-center justify-center rounded px-0.5 text-[10px] font-semibold ring-1 ring-inset {m.cls}" aria-hidden="true">{m.code}</span>
					Applicability: <span class="font-medium text-base-800 dark:text-base-100">{m.label}</span>
					{#if app.source}<span class="text-base-400">· {SOURCE_LABEL[app.source] ?? humanize(app.source)}</span>{/if}
				</span>
			{/if}
		</div>
		{#if app?.reason}<div class="text-xs text-base-500">{app.reason}</div>{/if}
		{#if calculationErrors?.length}
			<ul class="space-y-1 rounded-xl bg-red-500/10 px-3 py-2 text-xs text-red-800 dark:text-red-200" aria-label="Calculation errors">
				{#each calculationErrors as e, i (i)}<li class="flex gap-1.5"><Icon name="x-circle" class="mt-px size-3.5 shrink-0" />{e}</li>{/each}
			</ul>
		{/if}
	</section>
{/if}

<!-- sufficiency -->
{#if suff?.decision}
	{@const m = sufficiencyMeta(suff.decision)}
	<section aria-labelledby="{idPrefix}-suff" class="space-y-1.5">
		<h3 id="{idPrefix}-suff" class={sectionTitle}>Evidence sufficiency</h3>
		<div class="flex flex-wrap items-center gap-2 text-sm">
			<span class="rounded-full px-2 py-0.5 text-xs font-medium {m.cls}" title={m.hint}>{m.label}</span>
			{#if orch?.rounds || suff.round}
				<span class="text-xs text-base-500">{orch?.rounds ?? suff.round} follow-up round{(orch?.rounds ?? suff.round) === 1 ? '' : 's'}</span>
			{/if}
		</div>
		{#if suff.reason}<p class="text-xs text-base-700 dark:text-base-300">{suff.reason}</p>{/if}
		{#if suff.missing?.length}
			<div class="flex flex-wrap items-center gap-1 text-xs">
				<span class="text-base-500">Missing:</span>
				{#each suff.missing as f (f)}<span class="rounded-md bg-amber-500/15 px-1.5 text-amber-900 dark:text-amber-100">{humanize(f)}</span>{/each}
			</div>
		{/if}
		{#if suff.follow_up?.length}
			<div class="text-xs text-base-500">Follow-up asked: {suff.follow_up.map((q) => q.id || q.text).filter(Boolean).join(', ')}</div>
		{/if}
	</section>
{/if}

<!-- confidence factors -->
{#if factorRows.length}
	<section aria-labelledby="{idPrefix}-cf">
		<h3 id="{idPrefix}-cf" class={sectionTitle}>Confidence factors</h3>
		<ul class="space-y-1">
			{#each factorRows as f (f.key)}
				{@const min = acc?.min_factors?.[f.key]}
				<li class="grid grid-cols-[9.5rem_1fr_2.5rem] items-center gap-2 text-xs" title="{f.label}: {f.hint}{typeof min === 'number' ? ` Acceptance minimum: ${pct(min)}.` : ''}">
					<span class="truncate text-base-600 dark:text-base-300">{f.label}{#if f.lower}<span class="text-base-400" aria-label="lower is better"> ↓</span>{/if}</span>
					{#if typeof f.v === 'number'}
						<span class="relative h-2 overflow-hidden rounded-full bg-base-100 dark:bg-base-800" role="meter" aria-label={f.label} aria-valuemin={0} aria-valuemax={1} aria-valuenow={f.v}>
							<span class="absolute inset-y-0 left-0 rounded-full {factorTone(f.v, f.lower)}" style="width:{pct(f.v)}"></span>
							{#if typeof min === 'number'}<span class="absolute inset-y-0 w-px bg-base-900 dark:bg-base-0" style="left:{pct(min)}" aria-hidden="true"></span>{/if}
						</span>
						<span class="text-right text-base-700 tabular-nums dark:text-base-200">{pct(f.v)}</span>
					{:else}
						<span class="h-2 rounded-full border border-dashed border-base-200 dark:border-base-750" aria-hidden="true"></span>
						<span class="text-right text-base-400" title="Not applicable to this answer">n/a</span>
					{/if}
				</li>
			{/each}
		</ul>
		{#if acc && typeof acc.min_confidence === 'number'}
			<div class="mt-1.5 text-[11px] text-base-500" title={acc.source ?? ''}>
				Accepted from {pct(acc.min_confidence)} confidence{acc.domain ? ` (${acc.domain})` : ''}{Object.keys(acc.min_factors ?? {}).length ? '; factor minimums are marked on the bars' : ''}. ↓ = lower is better.
			</div>
		{/if}
	</section>
{/if}

<!-- query plan -->
{#if traceLoading || traceError || queries.length}
	<section aria-labelledby="{idPrefix}-qp">
		<h3 id="{idPrefix}-qp" class={sectionTitle}>
			Query plan{#if queries.length} ({queries.length}){/if}
		</h3>
		{#if traceLoading && !queries.length}
			<div class="py-2"><Spinner className="size-4" /></div>
		{:else if traceError && !queries.length}
			<div class="text-xs text-base-500">{traceError}</div>
		{/if}
		{#if queries.length}
			<ol class="space-y-2">
				{#each queries as q, qi (`${q.id}#${qi}`)}
					{@const evs = evFor(q.id)}
					<li class="rounded-xl border px-2.5 py-2 text-xs {q.skipped || q.error ? 'border-dashed border-base-300 opacity-80 dark:border-base-700' : 'border-base-200 dark:border-base-750'}">
						<div class="flex flex-wrap items-center gap-1">
							<span class="rounded-md bg-base-100 px-1.5 font-mono text-[10px] font-medium dark:bg-base-800">{q.id}</span>
							{#if q.intent}<span class="{chip} {q.intent === 'follow_up' ? 'bg-amber-500/15 text-amber-800 dark:text-amber-200' : 'bg-base-100 text-base-700 dark:bg-base-800 dark:text-base-200'}">{INTENT_LABEL[q.intent] ?? humanize(q.intent)}</span>{/if}
							{#if q.round}<span class="text-[10px] text-base-400">round {q.round}</span>{/if}
							<span class="ml-auto text-[10px] text-base-500 tabular-nums">
								{#if q.skipped}skipped: {q.skipped}{:else if q.error}<span class="text-red-600 dark:text-red-400">failed</span>{:else}{q.n ?? 0} found{q.cached ? ' · cached' : ''}{/if}
							</span>
						</div>
						{#if q.text}<div class="mt-1 text-base-800 dark:text-base-100">{q.text}</div>{/if}
						{#if q.error}<div class="mt-0.5 text-red-700 dark:text-red-300">{q.error}</div>{/if}
						{#if q.retrieval?.length}
							<div class="mt-1 flex flex-wrap gap-1">
								{#each q.retrieval as m (m)}<span class="{chip} bg-sky-500/15 text-sky-700 dark:text-sky-300">{RETRIEVAL_LABEL[m] ?? humanize(m)}</span>{/each}
							</div>
						{/if}
						{#if q.top?.length}
							<div class="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-base-500">
								<span>Pages:</span>
								{#each q.top as t, j (j)}
									{@const href = topHref(t)}
									{@const txt = `${t.doc ?? 'document'}${t.page ? ` p.${t.page}` : ''}`}
									{#if href}
										<a class="inline-flex items-center gap-0.5 text-sky-700 underline-offset-2 hover:underline dark:text-sky-300" {href} target="_blank" rel="noopener" title="Open this page in the page viewer">{txt}<Icon name="external" class="size-3" /></a>
									{:else}
										<span title={t.kind ? humanize(t.kind) : ''}>{txt}</span>
									{/if}
								{/each}
							</div>
						{/if}
						{#if evs.length}
							<div class="mt-1 flex flex-wrap items-center gap-1 text-base-500">
								<span>Kept evidence:</span>
								{#each evs as i (i)}
									{#if onEvidence}
										<button class="rounded-md bg-base-100 px-1.5 text-[11px] hover:bg-base-150 dark:bg-base-800 dark:hover:bg-base-750" aria-label="Show evidence E{i + 1}, found by {q.id}" onclick={() => onEvidence?.(i)}>E{i + 1}</button>
									{:else if evidence[i]?.href}
										<a class="rounded-md bg-base-100 px-1.5 text-[11px] hover:bg-base-150 dark:bg-base-800" href={evidence[i].href} target="_blank" rel="noopener">E{i + 1}</a>
									{:else}
										<span class="rounded-md bg-base-100 px-1.5 text-[11px] dark:bg-base-800">E{i + 1}</span>
									{/if}
								{/each}
							</div>
						{/if}
					</li>
				{/each}
			</ol>
			{#if orch?.budget && Object.values(orch.budget).some((v) => v !== null && v !== undefined)}
				<div class="mt-1.5 text-[11px] text-base-500">
					Budget left: {Object.entries(orch.budget)
						.filter(([, v]) => v !== null && v !== undefined)
						.map(([k, v]) => `${k.length <= 3 ? k.toUpperCase() : humanize(k)} ${v}`)
						.join(' · ')}
				</div>
			{/if}
			<div class="mt-1 text-[11px] text-base-400">Pages without a link were retrieved but no evidence item of the answer sits on them.</div>
		{/if}
	</section>
{/if}
