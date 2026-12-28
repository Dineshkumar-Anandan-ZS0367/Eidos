<script lang="ts">
	// /usage — Usage dashboard as an instrument cluster (docs/USAGE_CONTRACTS.md): AI usage, analytics, retrieval,
	// agent consumption, pipeline. Filters: date range (presets or custom) and document. Values the server does
	// not record yet are shown as "not tracked yet", never as 0. Charts are inline SVG with a table view.
	import { onMount } from 'svelte';
	import {
		getUsageSeries,
		getUsageSummary,
		listDocuments,
		type DocumentRow,
		type ModelAgg,
		type UsageFilter,
		type UsageMetric,
		type UsageSeries,
		type UsageSummary
	} from '$lib/api';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import {
		BarList,
		Gauge,
		Led,
		Odometer,
		Panel,
		SegmentedToggle,
		TactileButton,
		TimeChart
	} from '$lib/components/skeuo';

	// ------------------------------------------------------------------------------------------ filters
	type Preset = '1' | '7' | '30' | '90' | 'custom';
	const iso = (d: Date) =>
		`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
	const daysAgo = (n: number) => {
		const d = new Date();
		d.setDate(d.getDate() - n);
		return iso(d);
	};
	let preset = $state<Preset>('30');
	let from = $state(daysAgo(29));
	let to = $state(iso(new Date()));
	let versionId = $state<string>('');
	let docs = $state<DocumentRow[]>([]);

	const applyPreset = (p: Preset) => {
		preset = p;
		if (p !== 'custom') {
			from = daysAgo(Number(p) - 1);
			to = iso(new Date());
			load();
		}
	};

	// ------------------------------------------------------------------------------------------ data
	let summary = $state<UsageSummary | null>(null);
	let series = $state<Partial<Record<UsageMetric, UsageSeries>>>({});
	let loading = $state(true);
	let error = $state('');
	let seq = 0;
	const METRICS: UsageMetric[] = ['questions', 'latency', 'llm_calls', 'tokens', 'retrieval', 'agent_steps', 'pipeline'];

	const load = async () => {
		const mine = ++seq;
		loading = true;
		error = '';
		const f: UsageFilter = { from, to, version_id: versionId || null };
		const bucket = from === to ? 'hour' : 'day';
		try {
			const [s, ...ts] = await Promise.all([
				getUsageSummary(f),
				...METRICS.map((m) => getUsageSeries(m, f, bucket).catch(() => null))
			]);
			if (mine !== seq) return;
			summary = s;
			series = Object.fromEntries(METRICS.map((m, i) => [m, ts[i] ?? undefined]));
		} catch (e) {
			if (mine === seq) error = (e as Error).message;
		} finally {
			if (mine === seq) loading = false;
		}
	};

	onMount(() => {
		load();
		listDocuments()
			.then((d) => (docs = d ?? []))
			.catch(() => {});
	});

	// ------------------------------------------------------------------------------------------ formatting
	const num = (v: number | null | undefined) =>
		v === null || v === undefined ? '—' : v.toLocaleString(undefined, { maximumFractionDigits: 1 });
	const compact = (v: number) =>
		Math.abs(v) >= 1e6
			? `${(v / 1e6).toFixed(1)}M`
			: Math.abs(v) >= 1e4
				? `${(v / 1e3).toFixed(1)}k`
				: v.toLocaleString(undefined, { maximumFractionDigits: 1 });
	const secs = (ms: number | null | undefined) =>
		ms === null || ms === undefined ? '—' : ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
	const pct = (r: number | null | undefined, none = '—') =>
		r === null || r === undefined ? none : `${Math.round(r * 100)}%`;
	const nice = (v: number) => {
		if (!(v > 0)) return 1;
		const p = 10 ** Math.floor(Math.log10(v));
		const m = v / p;
		return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p;
	};

	const ROLE_LABEL: Record<string, string> = {
		reasoning: 'Reasoning LLM',
		vision: 'Vision model',
		verifier: 'Verifier',
		classifier: 'Domain classifier',
		visual_embedding: 'ColQwen (visual embeddings)',
		embedding: 'Text embedding',
		unknown: 'Unattributed'
	};
	const ROLE_COLOR: Record<string, string> = {
		reasoning: 'var(--sk-series-1)',
		vision: 'var(--sk-series-2)',
		verifier: 'var(--sk-series-3)',
		classifier: 'var(--sk-series-4)',
		visual_embedding: 'var(--sk-series-7)',
		embedding: 'var(--sk-series-6)',
		unknown: 'var(--sk-series-8)'
	};
	const ENGINE_COLOR = { toc: 'var(--sk-series-1)', evidence: 'var(--sk-series-2)' };
	const ENGINE_NAME = { toc: 'Standard', evidence: 'Evidence' };
	const CHANNEL_LABEL: Record<string, string> = {
		lexical: 'Lexical (full text + table rows)',
		text: 'Text (semantic)',
		identifier: 'Identifier / entity / TOC',
		visual: 'Visual (ColQwen)',
		graph: 'Graph neighbours',
		sheet_title: 'Sheet-title match'
	};
	const CHANNEL_COLOR: Record<string, string> = {
		lexical: 'var(--sk-series-1)',
		text: 'var(--sk-series-3)',
		identifier: 'var(--sk-series-4)',
		visual: 'var(--sk-series-2)',
		graph: 'var(--sk-series-7)',
		sheet_title: 'var(--sk-series-5)'
	};
	const TOKEN_COLOR = { prompt: 'var(--sk-series-1)', completion: 'var(--sk-series-2)' };
	const STATE_LED = (s: string): 'ok' | 'warn' | 'bad' | 'info' | 'off' =>
		s === 'completed'
			? 'ok'
			: s === 'failed' || s === 'killed'
				? 'bad'
				: s === 'running' || s === 'queued'
					? 'info'
					: s === 'paused' || s === 'pausing'
						? 'warn'
						: 'off';
	const hitLed = (r: number | null): 'ok' | 'warn' | 'bad' | 'off' =>
		r === null ? 'off' : r >= 0.6 ? 'ok' : r >= 0.3 ? 'warn' : 'bad';
	const hitWord = (r: number | null) =>
		r === null ? 'no calls' : r >= 0.6 ? 'healthy' : r >= 0.3 ? 'low' : 'poor';

	const ai = $derived(summary?.ai);
	const an = $derived(summary?.analytics);
	const rt = $derived(summary?.retrieval);
	const ag = $derived(summary?.agents);
	const pl = $derived(summary?.pipeline);
	const tokensTracked = $derived(!!ai?.totals?.tokens_tracked);
	const errRate = $derived(ai?.totals?.calls ? ai.totals.errors / ai.totals.calls : null);
	const latMax = $derived(nice(Math.max(10000, (an?.latency?.p95_ms ?? 0) * 1.2)));
	const modelLatMax = $derived(nice(Math.max(5000, (ai?.totals?.p95_ms ?? 0) * 1.2)));
	const stepsMax = $derived(nice(Math.max(12, (ag?.steps_per_answer?.max ?? 0) * 1.1)));
	const splitTotal = $derived((an?.engine_split.toc ?? 0) + (an?.engine_split.evidence ?? 0));
	const roleRow = (r: ModelAgg) =>
		r.tokens_tracked
			? `${compact(r.prompt_tokens ?? 0)} in · ${compact(r.completion_tokens ?? 0)} out`
			: r.calls
				? 'tokens not reported'
				: '—';
	const docName = $derived(
		versionId ? (docs.find((d) => d.version_id === versionId)?.title ?? docs.find((d) => d.version_id === versionId)?.filename ?? 'One document') : 'All documents'
	);

	const sections = [
		{ id: 'ai', label: 'AI usage', icon: 'cpu' },
		{ id: 'analytics', label: 'Analytics', icon: 'chat' },
		{ id: 'retrieval', label: 'Retrieval', icon: 'search' },
		{ id: 'agents', label: 'Agents', icon: 'layers' },
		{ id: 'pipeline', label: 'Pipeline', icon: 'activity' }
	] as const;
</script>

<svelte:head><title>Usage · Eidos</title></svelte:head>

{#snippet notTracked(text = 'not tracked yet')}
	<span class="sk-muted inline-flex items-center gap-1.5 text-xs italic"><Led status="off" />{text}</span>
{/snippet}

{#snippet sectionError(msg: string)}
	<div class="sk-inset flex items-center gap-2 rounded-xl px-3 py-2 text-sm" role="alert">
		<Icon name="alert" class="size-4 text-[var(--sk-bad)]" />
		<span class="sk-ink-2">This section could not be read: {msg}</span>
	</div>
{/snippet}

{#snippet chartBlock(m: UsageMetric, title: string, opts: { mode?: 'stack' | 'line'; colors?: Record<string, string>; names?: Record<string, string>; unit?: string; format?: (v: number) => string })}
	{@const s = series[m]}
	<div class="sk-card p-3 sm:p-4">
		<h3 class="sk-ink mb-2 text-sm font-semibold">{title}</h3>
		{#if !s}
			{@render notTracked('no data')}
		{:else if !s.tracked}
			{@render notTracked()}
		{:else}
			<TimeChart
				buckets={s.buckets}
				series={s.series}
				bucketKind={s.bucket}
				label={title}
				mode={opts.mode ?? 'stack'}
				colors={opts.colors}
				names={opts.names}
				unit={opts.unit}
				format={opts.format}
			/>
		{/if}
	</div>
{/snippet}

<div class="flex h-full min-h-0 flex-col">
	<PageHeader>
		<h1 class="sk-ink flex items-center gap-2 px-1 text-[15px] font-semibold">
			<Icon name="gauge" class="size-[18px]" />Usage
		</h1>
		{#snippet actions()}
			<TactileButton size="sm" icon="refresh" label="Refresh" disabled={loading} onclick={load}
				><span class="max-sm:sr-only">Refresh</span></TactileButton
			>
		{/snippet}
	</PageHeader>

	<div class="min-h-0 flex-1 overflow-y-auto">
		<div class="mx-auto w-full max-w-6xl space-y-5 px-3 pt-4 pb-16 sm:px-5">
			<!-- filters -->
			<form
				class="sk-card flex flex-wrap items-end gap-3 p-3 sm:p-4"
				aria-label="Filters"
				onsubmit={(e) => {
					e.preventDefault();
					preset = 'custom';
					load();
				}}
			>
				<div class="flex flex-col gap-1">
					<span class="sk-engrave" id="range-label">Period</span>
					<SegmentedToggle
						label="Period"
						value={preset}
						options={[
							{ value: '1', label: 'Today' },
							{ value: '7', label: '7 days' },
							{ value: '30', label: '30 days' },
							{ value: '90', label: '90 days' }
						]}
						onChange={(v) => applyPreset(v as Preset)}
					/>
				</div>
				<label class="flex flex-col gap-1">
					<span class="sk-engrave">From</span>
					<input class="sk-field sk-num text-sm" type="date" bind:value={from} max={to} onchange={() => (preset = 'custom')} />
				</label>
				<label class="flex flex-col gap-1">
					<span class="sk-engrave">To</span>
					<input class="sk-field sk-num text-sm" type="date" bind:value={to} min={from} onchange={() => (preset = 'custom')} />
				</label>
				<label class="flex min-w-[12rem] flex-1 flex-col gap-1">
					<span class="sk-engrave">Document</span>
					<select class="sk-field text-sm" bind:value={versionId} onchange={load}>
						<option value="">All documents</option>
						{#each docs as d (d.version_id)}
							<option value={d.version_id}>{d.title || d.filename}</option>
						{/each}
					</select>
				</label>
				<TactileButton type="submit" variant="primary" icon="filter" disabled={loading}>Apply</TactileButton>
			</form>

			<!-- section jump bar + telemetry status -->
			<div class="flex flex-wrap items-center gap-2">
				<nav aria-label="Dashboard sections" class="flex flex-wrap gap-1.5">
					{#each sections as s (s.id)}
						<a class="sk-chip" href="#{s.id}"><Icon name={s.icon} class="size-3.5" />{s.label}</a>
					{/each}
				</nav>
				<div class="sk-muted ml-auto text-xs" role="status" aria-live="polite">
					{#if loading}
						<span class="inline-flex items-center gap-1.5"><Spinner className="size-3" />Reading…</span>
					{:else if summary}
						{#if summary.tracking?.usage_events}
							<Led
								status={summary.tracking.first_event_at ? 'ok' : 'warn'}
								label={summary.tracking.first_event_at
									? `Telemetry recording since ${new Date(summary.tracking.first_event_at).toLocaleDateString()}`
									: 'Telemetry ready; nothing recorded yet'}
							/>
						{:else}
							<Led status="bad" label={summary.tracking?.note ?? 'Telemetry table missing'} />
						{/if}
						· {docName}
					{/if}
				</div>
			</div>

			{#if error}
				<div class="sk-card flex items-center gap-2 p-4 text-sm" role="alert">
					<Icon name="x-circle" class="size-4 text-[var(--sk-bad)]" />
					<span class="sk-ink-2">Usage could not be loaded: {error}</span>
					<TactileButton size="sm" class="ml-auto" onclick={load}>Retry</TactileButton>
				</div>
			{/if}

			{#if summary}
				<!-- 1. AI usage -------------------------------------------------------------------------------- -->
				<Panel
					id="ai"
					title="AI usage"
					icon="cpu"
					description="Every model call: reasoning, vision, verifier, classifier, ColQwen and text embeddings. Tokens are recorded when the model server reports them."
				>
					{#snippet status()}
						{#if ai?.tracked}<Led status="ok" label="Recording" />{:else}<Led status="off" label="Not tracked yet" />{/if}
					{/snippet}
					{#if ai?.error}
						{@render sectionError(ai.error)}
					{:else if ai}
						<div class="grid grid-cols-2 gap-4 px-2 md:grid-cols-4">
							<Odometer label="Model calls" value={ai.totals?.calls ?? null} />
							<Odometer label="Prompt tokens" value={tokensTracked ? ai.totals?.prompt_tokens : null} />
							<Odometer label="Completion tokens" value={tokensTracked ? ai.totals?.completion_tokens : null} />
							<Odometer label="Errors" value={ai.totals?.errors ?? null} />
						</div>
						<div class="mt-5 flex flex-wrap justify-center gap-4 sm:justify-around">
							<Gauge label="Latency p50" value={ai.totals?.p50_ms ?? null} max={modelLatMax} unit="ms" format={compact} zones={[{ from: 0.7, to: 1, tone: 'warn' }]} untrackedText="no calls" />
							<Gauge label="Latency p95" value={ai.totals?.p95_ms ?? null} max={modelLatMax} unit="ms" format={compact} zones={[{ from: 0.7, to: 1, tone: 'warn' }]} untrackedText="no calls" />
							<Gauge
								label="Error rate"
								value={errRate === null ? null : errRate * 100}
								max={20}
								unit="%"
								zones={[{ from: 0, to: 0.1, tone: 'ok' }, { from: 0.1, to: 0.25, tone: 'warn' }, { from: 0.25, to: 1, tone: 'bad' }]}
								untrackedText="no calls"
							/>
						</div>
						<div class="mt-5 grid gap-4 lg:grid-cols-2">
							<div class="sk-card overflow-x-auto p-3 sm:p-4">
								<h3 class="sk-ink mb-2 text-sm font-semibold">By model role</h3>
								<table class="w-full min-w-[26rem] text-left text-[13px]">
									<thead class="sk-muted text-[11px] uppercase tracking-wide">
										<tr>
											<th scope="col" class="py-1 pr-2 font-semibold">Role</th>
											<th scope="col" class="px-2 py-1 text-right font-semibold">Calls</th>
											<th scope="col" class="px-2 py-1 text-right font-semibold">Tokens</th>
											<th scope="col" class="px-2 py-1 text-right font-semibold">p50 / p95</th>
										</tr>
									</thead>
									<tbody>
										{#each ai.by_role as r (r.role)}
											<tr class="border-t border-sk-line">
												<th scope="row" class="py-1.5 pr-2 font-medium">
													<span class="inline-flex items-center gap-2"
														><span class="inline-block size-2.5 rounded-[3px]" style="background: {ROLE_COLOR[r.role ?? 'unknown'] ?? 'var(--sk-series-8)'}"></span
														>{ROLE_LABEL[r.role ?? 'unknown'] ?? r.role}</span
													>
												</th>
												<td class="sk-num px-2 py-1.5 text-right"
													>{r.calls}{#if r.errors}<span class="text-[var(--sk-bad)]"> ({r.errors} failed)</span>{/if}</td
												>
												<td class="sk-num sk-ink-2 px-2 py-1.5 text-right">{roleRow(r)}</td>
												<td class="sk-num sk-ink-2 px-2 py-1.5 text-right">{secs(r.p50_ms)} / {secs(r.p95_ms)}</td>
											</tr>
										{/each}
									</tbody>
								</table>
							</div>
							<div class="sk-card p-3 sm:p-4">
								<h3 class="sk-ink mb-3 text-sm font-semibold">By model name (calls)</h3>
								<BarList
									label="Calls by model"
									rows={ai.by_model.slice(0, 10).map((m) => ({
										label: m.model ?? '?',
										value: m.calls,
										color: ROLE_COLOR[m.role ?? 'unknown'],
										hint: `${ROLE_LABEL[m.role ?? 'unknown'] ?? m.role} · ${m.provider ?? ''}`,
										sub: m.tokens_tracked ? `${compact((m.prompt_tokens ?? 0) + (m.completion_tokens ?? 0))} tok` : undefined
									}))}
									empty="No model calls recorded in this period."
								/>
								{#if ai.by_source.length}
									<div class="sk-muted mt-3 flex flex-wrap gap-1.5 text-xs">
										{#each ai.by_source as s (s.source)}
											<span class="sk-badge">{s.source}: {s.calls}</span>
										{/each}
									</div>
								{/if}
							</div>
						</div>
						<div class="mt-4 grid gap-4 lg:grid-cols-2">
							{@render chartBlock('llm_calls', 'Model calls over time, by role', { colors: ROLE_COLOR, names: ROLE_LABEL })}
							{@render chartBlock('tokens', 'Tokens over time', { colors: TOKEN_COLOR, names: { prompt: 'Prompt', completion: 'Completion' }, format: compact })}
						</div>
					{/if}
				</Panel>

				<!-- 2. Analytics --------------------------------------------------------------------------------- -->
				<Panel
					id="analytics"
					title="Analytics usage"
					icon="chat"
					description="Questions answered in chats: which engine answered, how fast, and how often the evidence was insufficient."
				>
					{#if an?.error}
						{@render sectionError(an.error)}
					{:else if an}
						<div class="grid grid-cols-2 gap-4 px-2 md:grid-cols-4">
							<Odometer label="Questions" value={an.questions} />
							<Odometer label="Answers" value={an.answers} />
							<Odometer label="Chats" value={an.chats} />
							<Odometer label="Failed answers" value={an.errors} />
						</div>
						<!-- engine split: a physical two-colour meter with labels and counts -->
						<div class="mt-5 px-2">
							<div class="sk-engrave mb-1.5">Engine split</div>
							<div
								class="sk-inset flex h-7 overflow-hidden rounded-full p-1"
								role="img"
								aria-label="Engine split: Standard {an.engine_split.toc}, Evidence {an.engine_split.evidence}"
							>
								{#if splitTotal}
									{#each ['toc', 'evidence'] as const as e (e)}
										{#if an.engine_split[e]}
											<span
												class="flex h-full items-center justify-center rounded-full text-[11px] font-bold text-white"
												style="width: {(an.engine_split[e] / splitTotal) * 100}%; background: linear-gradient(180deg, color-mix(in oklab, {ENGINE_COLOR[e]} 80%, white), {ENGINE_COLOR[e]}); margin-right: 2px; text-shadow: 0 1px 1px rgb(0 0 0 / .35)"
												>{Math.round((an.engine_split[e] / splitTotal) * 100)}%</span
											>
										{/if}
									{/each}
								{/if}
							</div>
							<div class="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-xs">
								<span class="sk-ink-2 inline-flex items-center gap-1.5"
									><Icon name="search" class="size-3.5" />Standard · {an.engine_split.toc}</span
								>
								<span class="sk-ink-2 inline-flex items-center gap-1.5"
									><Icon name="layers" class="size-3.5" />Evidence · {an.engine_split.evidence}</span
								>
							</div>
						</div>
						<div class="mt-5 flex flex-wrap justify-center gap-4 sm:justify-around">
							<Gauge label="Answer time p50" value={an.latency.p50_ms} max={latMax} unit="ms" format={compact} untrackedText="no answers" />
							<Gauge label="Answer time p95" value={an.latency.p95_ms} max={latMax} unit="ms" format={compact} untrackedText="no answers" />
							<Gauge
								label="Insufficient evidence"
								value={an.insufficient_rate === null ? null : an.insufficient_rate * 100}
								max={100}
								unit="%"
								zones={[{ from: 0, to: 0.2, tone: 'ok' }, { from: 0.2, to: 0.5, tone: 'warn' }, { from: 0.5, to: 1, tone: 'bad' }]}
								note="Evidence: agent abstained · Standard: no sources"
								untrackedText="no answers"
							/>
						</div>
						<div class="mt-5 grid gap-4 md:grid-cols-2">
							{#each ['toc', 'evidence'] as const as e (e)}
								{@const st = an.by_engine[e]}
								<div class="sk-card p-3 sm:p-4">
									<h3 class="sk-ink mb-2 flex items-center gap-2 text-sm font-semibold">
										<span class="sk-badge {e === 'toc' ? 'sk-badge--cool' : 'sk-badge--warm'}"
											><Icon name={e === 'toc' ? 'search' : 'layers'} class="size-3" />{ENGINE_NAME[e]}</span
										>
										engine
									</h3>
									<dl class="grid grid-cols-2 gap-x-4 gap-y-1.5 text-[13px]">
										<dt class="sk-muted">Answers</dt><dd class="sk-num text-right font-semibold">{st.answers}</dd>
										<dt class="sk-muted">p50 / p95</dt><dd class="sk-num text-right">{secs(st.p50_ms)} / {secs(st.p95_ms)}</dd>
										<dt class="sk-muted" title={st.insufficient_basis}>Insufficient</dt>
										<dd class="sk-num text-right">{st.insufficient} ({pct(st.insufficient_rate)})</dd>
										<dt class="sk-muted">Errors</dt><dd class="sk-num text-right">{st.errors}</dd>
										{#if e === 'evidence'}
											<dt class="sk-muted">Fell back to Standard</dt><dd class="sk-num text-right">{st.fallbacks}</dd>
										{/if}
									</dl>
								</div>
							{/each}
						</div>
						<div class="mt-4 grid gap-4 lg:grid-cols-2">
							{@render chartBlock('questions', 'Questions per day, by engine', { colors: ENGINE_COLOR, names: ENGINE_NAME })}
							{@render chartBlock('latency', 'Answer time p50, by engine', { mode: 'line', colors: ENGINE_COLOR, names: ENGINE_NAME, unit: 'ms', format: compact })}
						</div>
						<div class="mt-4 grid gap-4 lg:grid-cols-2">
							<div class="sk-card p-3 sm:p-4">
								<h3 class="sk-ink mb-3 text-sm font-semibold">Top cited documents</h3>
								<BarList
									label="Citations by document"
									rows={an.top_documents.map((d) => ({ label: d.title, value: d.citations, sub: `${d.answers} answers`, color: 'var(--sk-series-3)' }))}
									empty="No citations in this period."
								/>
							</div>
							<div class="sk-card p-3 sm:p-4">
								<h3 class="sk-ink mb-3 text-sm font-semibold">Answer scopes</h3>
								<BarList
									label="Answers by scope"
									rows={an.top_scopes.map((s) => ({
										label: { explicit: 'One document', files: 'Chat / project files', all: 'All documents', pending: 'Files still processing' }[s.scope] ?? s.scope,
										value: s.answers,
										color: 'var(--sk-series-7)'
									}))}
									empty="No answers in this period."
								/>
								{#if Object.keys(an.verification).length}
									<div class="mt-3 flex flex-wrap gap-1.5 text-xs">
										{#each Object.entries(an.verification) as [k, v] (k)}
											<span class="sk-badge {k === 'supported' ? 'sk-badge--ok' : k === 'unsupported' ? 'sk-badge--bad' : k === 'partial' ? 'sk-badge--warn' : ''}"
												>Verification {k}: {v}</span
											>
										{/each}
									</div>
								{/if}
							</div>
						</div>
					{/if}
				</Panel>

				<!-- 3. Retrieval --------------------------------------------------------------------------------- -->
				<Panel
					id="retrieval"
					title="Retrieval"
					icon="search"
					description="Search channel runs and how often each returned something; Copilot plan and retrieval caches."
				>
					{#if rt?.error}
						{@render sectionError(rt.error)}
					{:else if rt}
						<div class="sk-card overflow-x-auto p-3 sm:p-4">
							<table class="w-full min-w-[34rem] text-left text-[13px]">
								<caption class="sk-ink mb-2 text-left text-sm font-semibold">Channels</caption>
								<thead class="sk-muted text-[11px] uppercase tracking-wide">
									<tr>
										<th scope="col" class="py-1 pr-2 font-semibold">Channel</th>
										<th scope="col" class="px-2 py-1 text-right font-semibold">Runs</th>
										<th scope="col" class="px-2 py-1 text-right font-semibold">With results</th>
										<th scope="col" class="px-2 py-1 text-right font-semibold">Results</th>
										<th scope="col" class="px-2 py-1 font-semibold">Hit rate</th>
									</tr>
								</thead>
								<tbody>
									{#each rt.channels as c (c.channel)}
										<tr class="border-t border-sk-line">
											<th scope="row" class="py-1.5 pr-2 font-medium">
												<span class="inline-flex items-center gap-2"
													><span class="inline-block size-2.5 rounded-[3px]" style="background: {CHANNEL_COLOR[c.channel] ?? 'var(--sk-series-8)'}"></span
													>{CHANNEL_LABEL[c.channel] ?? c.channel}</span
												>
												{#if c.basis}<span class="sk-muted block text-[11px] font-normal">from {c.basis}</span>{/if}
											</th>
											{#if c.tracked}
												<td class="sk-num px-2 py-1.5 text-right">{c.calls}</td>
												<td class="sk-num px-2 py-1.5 text-right">{c.nonempty}</td>
												<td class="sk-num px-2 py-1.5 text-right">{compact(c.results)}</td>
												<td class="px-2 py-1.5"
													><Led
														status={hitLed(c.hit_rate)}
														label={c.calls ? `${pct(c.hit_rate)} · ${hitWord(c.hit_rate)}` : 'no calls'}
													/></td
												>
											{:else}
												<td colspan="4" class="px-2 py-1.5">{@render notTracked()}</td>
											{/if}
										</tr>
									{/each}
								</tbody>
							</table>
							{#if !rt.tracked}<p class="sk-muted mt-2 text-xs">Per-channel runs are not tracked yet (usage_events missing).</p>{/if}
						</div>
						<div class="mt-4 grid gap-4 lg:grid-cols-2">
							{@render chartBlock('retrieval', 'Channel runs over time', { colors: CHANNEL_COLOR, names: CHANNEL_LABEL })}
							<div class="sk-card p-3 sm:p-4">
								<h3 class="sk-ink mb-1 text-sm font-semibold">BOQ Copilot caches</h3>
								<p class="sk-muted mb-2 text-xs">
									Plan cache: lifetime reuse (hits ÷ (hits + entries)). Retrieval cache: lookups recorded by the Copilot.
								</p>
								<div class="flex flex-wrap justify-around gap-3">
									<Gauge
										size={150}
										label="Plan cache hit rate"
										value={rt.copilot_cache.plan_cache.hit_rate === null ? null : rt.copilot_cache.plan_cache.hit_rate * 100}
										max={100}
										unit="%"
										note="{rt.copilot_cache.plan_cache.entries} plans · {rt.copilot_cache.plan_cache.hits} reuses · {rt.copilot_cache.plan_cache.approved} approved"
										untrackedText="no plans yet"
									/>
									<Gauge
										size={150}
										label="Retrieval cache hit rate"
										value={rt.copilot_cache.retrieval_cache.hit_rate === null ? null : rt.copilot_cache.retrieval_cache.hit_rate * 100}
										max={100}
										unit="%"
										note="{rt.copilot_cache.retrieval_cache.entries} cached result sets"
									/>
								</div>
							</div>
						</div>
						{#if rt.query_log_signals.length}
							<div class="sk-card mt-4 p-3 sm:p-4">
								<h3 class="sk-ink mb-1 text-sm font-semibold">Standard engine signals (query log)</h3>
								<p class="sk-muted mb-3 text-xs">Searches whose signal returned results, from the query log (also before telemetry existed).</p>
								<BarList
									label="Standard engine signals"
									rows={rt.query_log_signals.map((s) => ({
										label: s.signal.replace(/_/g, ' '),
										value: s.nonempty,
										sub: `of ${s.searches} searches`,
										color: 'var(--sk-series-1)'
									}))}
								/>
							</div>
						{/if}
					{/if}
				</Panel>

				<!-- 4. Agents ------------------------------------------------------------------------------------ -->
				<Panel
					id="agents"
					title="Agent consumption"
					icon="layers"
					description="Evidence-agent work per answer (steps, tools, vision checks, tokens) and BOQ Copilot runs."
				>
					{#if ag?.error}
						{@render sectionError(ag.error)}
					{:else if ag}
						<div class="grid grid-cols-2 gap-4 px-2 md:grid-cols-4">
							<Odometer label="Evidence answers" value={ag.evidence_answers} />
							<Odometer label="Vision inspections" value={ag.vision_inspections} />
							<Odometer label="Forced final answers" value={ag.forced_final} />
							<Odometer label="Copilot requirements" value={ag.copilot.requirements_processed} />
						</div>
						<div class="mt-5 flex flex-wrap justify-center gap-4 sm:justify-around">
							<Gauge label="Steps per answer (avg)" value={ag.steps_per_answer.avg} max={stepsMax} untrackedText="no Evidence answers" note={ag.steps_per_answer.p95 !== null ? `p95 ${num(ag.steps_per_answer.p95)} · max ${num(ag.steps_per_answer.max)}` : ''} />
							{#each ['evidence', 'toc'] as const as e (e)}
								{@const t = ag.tokens_per_answer?.find((x) => x.engine === e)}
								<Gauge
									label="Tokens / {ENGINE_NAME[e]} answer"
									value={t && t.prompt_tokens !== null ? (t.prompt_tokens ?? 0) + (t.completion_tokens ?? 0) : null}
									max={nice(Math.max(4000, ((t?.prompt_tokens ?? 0) + (t?.completion_tokens ?? 0)) * 1.3))}
									format={compact}
									note={t ? `${num(t.llm_calls)} model calls per answer` : ''}
								/>
							{/each}
						</div>
						<div class="mt-5 grid gap-4 lg:grid-cols-2">
							<div class="sk-card p-3 sm:p-4">
								<h3 class="sk-ink mb-3 text-sm font-semibold">Agent tools used</h3>
								<BarList
									label="Agent tool usage"
									rows={ag.tools.slice(0, 12).map((t) => ({ label: t.tool, value: t.count, color: t.tool === 'inspect_visual' ? 'var(--sk-series-2)' : 'var(--sk-series-7)' }))}
									empty="No Evidence-agent steps in this period."
								/>
							</div>
							{@render chartBlock('agent_steps', 'Agent steps over time, by kind', {})}
						</div>
						<div class="sk-card mt-4 p-3 sm:p-4">
							<h3 class="sk-ink mb-3 flex items-center gap-2 text-sm font-semibold"><Icon name="grid" class="size-4" />BOQ Copilot runs</h3>
							<div class="flex flex-wrap gap-x-6 gap-y-3">
								<Odometer size="sm" label="Runs" value={ag.copilot.runs} />
								<Odometer size="sm" label="Requirements done" value={ag.copilot.requirements_processed} />
								<Odometer size="sm" label="Requirements failed" value={ag.copilot.requirements_failed} />
								<div class="flex flex-col gap-1.5 text-[13px]">
									{#each ag.copilot.by_state as s (s.state)}
										<Led status={STATE_LED(s.state)} label="{s.state} · {s.runs}" />
									{:else}
										<span class="sk-muted text-xs">No Copilot runs in this period.</span>
									{/each}
								</div>
								<div class="min-w-[10rem] flex-1 text-xs">
									<div class="sk-engrave mb-1">Copilot model usage</div>
									{#if ag.copilot.usage.length}
										{#each ag.copilot.usage as u (u.kind)}
											<div class="sk-ink-2">{u.kind}: {u.events}{u.prompt_tokens !== null ? ` · ${compact(u.prompt_tokens)} in / ${compact(u.completion_tokens ?? 0)} out` : ''}</div>
										{/each}
									{:else}
										{@render notTracked('not tracked yet (Copilot hooks pending)')}
									{/if}
								</div>
							</div>
						</div>
					{/if}
				</Panel>

				<!-- 5. Pipeline ---------------------------------------------------------------------------------- -->
				<Panel
					id="pipeline"
					title="Pipeline / processing"
					icon="activity"
					description="Document processing runs, pages processed, stage durations and the visual index."
				>
					{#if pl?.error}
						{@render sectionError(pl.error)}
					{:else if pl}
						<div class="grid grid-cols-2 gap-4 px-2 md:grid-cols-4">
							<Odometer label="Runs" value={pl.runs} />
							<Odometer label="Pages processed" value={pl.pages_processed} />
							<Odometer label="Visual index units" value={pl.visual_units_total} />
							<div class="flex flex-col gap-1.5 text-[13px]">
								<span class="sk-engrave">Run states</span>
								{#each pl.by_state as s (s.state)}
									<Led status={STATE_LED(s.state)} label="{s.state} · {s.runs}" />
								{:else}
									<span class="sk-muted text-xs">No runs in this period.</span>
								{/each}
							</div>
						</div>
						<div class="mt-5 grid gap-4 lg:grid-cols-2">
							<div class="sk-card p-3 sm:p-4">
								<h3 class="sk-ink mb-3 text-sm font-semibold">Stage duration (average)</h3>
								<BarList
									label="Average stage duration"
									rows={pl.stages.map((s) => ({
										label: s.stage.replace(/_/g, ' '),
										value: s.avg_s,
										sub: `p95 ${num(s.p95_s)} s · ${s.runs} run${s.runs === 1 ? '' : 's'}${s.failed ? ` · ${s.failed} failed` : ''}`,
										color: s.failed ? 'var(--sk-series-8)' : 'var(--sk-series-3)'
									}))}
									format={(v) => `${v.toLocaleString(undefined, { maximumFractionDigits: 1 })} s`}
									empty="No finished stages in this period."
								/>
							</div>
							{@render chartBlock('pipeline', 'Runs per day, by state', {})}
						</div>
						<div class="mt-4 grid gap-4 lg:grid-cols-2">
							<div class="sk-card p-3 sm:p-4">
								<h3 class="sk-ink mb-3 text-sm font-semibold">Visual index units</h3>
								<BarList
									label="Visual index units by kind and status"
									rows={pl.visual_units.map((u) => ({
										label: `${u.unit_kind.replace(/_/g, ' ')} · ${u.status}`,
										value: u.units,
										sub: `${u.in_range} indexed in period`,
										color: u.status === 'indexed' ? 'var(--sk-series-7)' : 'var(--sk-series-8)'
									}))}
									empty="No visual index units for this selection."
								/>
							</div>
							<div class="sk-card p-3 sm:p-4">
								<h3 class="sk-ink mb-3 text-sm font-semibold">Extraction runs by stage</h3>
								<BarList
									label="Extraction runs by stage"
									rows={pl.extraction_runs.map((x) => ({
										label: x.stage.replace(/_/g, ' '),
										value: x.runs,
										sub: `${x.avg_s !== null ? `avg ${num(x.avg_s)} s` : ''}${x.failed ? ` · ${x.failed} failed` : ''}`,
										color: 'var(--sk-series-4)'
									}))}
									empty="No extraction runs in this period."
								/>
							</div>
						</div>
					{/if}
				</Panel>
				<p class="sk-muted text-center text-xs">
					Updated {new Date(summary.generated_at).toLocaleTimeString()} · days are UTC · “not tracked yet” means Eidos
					does not record that value yet; it is never shown as zero.
				</p>
			{:else if loading}
				<div class="py-20"><Spinner className="size-5" /></div>
			{/if}
		</div>
	</div>
</div>
