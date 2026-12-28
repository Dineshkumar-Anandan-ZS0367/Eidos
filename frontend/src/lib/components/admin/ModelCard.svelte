<script lang="ts">
	// One model role: API style, base URL, model, write-only API key, temperature / max tokens, advanced options
	// (extra_body JSON, timeout, concurrency), Enable, Test connection and Save. Each field shows its source.
	import {
		saveModel,
		testModel,
		ROLE_LABEL,
		type ApiStyle,
		type ModelConfig,
		type ModelTestResult,
		type ModelUpdate
	} from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';
	import Switch from '$lib/components/ui/Switch.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import SourceBadge from './SourceBadge.svelte';

	let { config, onSaved }: { config: ModelConfig; onSaved: (c: ModelConfig) => void } = $props();

	const ABOUT: Record<string, { text: string; icon: IconName }> = {
		reasoning: { text: 'Writes the chat answers from the retrieved sources.', icon: 'sparkle' },
		vision: { text: 'Reads diagrams and drawings during extraction. Needs a vision model.', icon: 'eye' },
		verifier: {
			text: 'A second model that checks answers and extracted items (cross-model confirmation).',
			icon: 'check-circle'
		},
		docling: { text: 'Docling Serve: layout, text and tables of every page.', icon: 'layers' },
		embedding: { text: 'Turns text into vectors for search. Read-only here.', icon: 'database' },
		visual_embedding: {
			text: 'ColQwen: turns page images and drawing views into vectors for visual search (Evidence engine). When enabled, page images are sent to this server.',
			icon: 'image'
		},
		classifier: {
			text: 'Optional small model (9B or less) for domain labels the rules cannot decide. Leave disabled to use rules only.',
			icon: 'filter'
		}
	};

	type Form = {
		api_style: ApiStyle;
		base_url: string;
		model: string;
		temperature: string;
		max_tokens: string;
		model_size_b: string;
		extra_body: string;
		timeout_s: string;
		max_concurrency: string;
		enabled: boolean;
		supports_vision: boolean;
	};

	const toForm = (c: ModelConfig): Form => ({
		api_style: c.api_style,
		base_url: c.base_url ?? '',
		model: c.model ?? '',
		temperature: c.params?.temperature != null ? String(c.params.temperature) : '',
		max_tokens: c.params?.max_tokens != null ? String(c.params.max_tokens) : '',
		model_size_b: c.params?.model_size_b != null ? String(c.params.model_size_b) : '',
		extra_body: c.params?.extra_body ? JSON.stringify(c.params.extra_body, null, 2) : '',
		timeout_s: c.timeout_s != null ? String(c.timeout_s) : '',
		max_concurrency: c.max_concurrency != null ? String(c.max_concurrency) : '',
		enabled: c.enabled,
		supports_vision: c.supports_vision
	});

	// svelte-ignore state_referenced_locally
	let orig = $state<Form>(toForm(config));
	// svelte-ignore state_referenced_locally
	let form = $state<Form>(toForm(config));
	let apiKey = $state('');
	let clearKey = $state(false);
	let showKey = $state(false);
	let advanced = $state(false);
	let saving = $state(false);
	let testing = $state(false);
	let result = $state<ModelTestResult | null>(null);
	let testError = $state('');

	const role = $derived(config.role);
	const isDocling = $derived(role === 'docling');
	const readOnly = $derived(config.read_only ?? role === 'embedding');
	const isVisual = $derived(role === 'visual_embedding');
	const isClassifier = $derived(role === 'classifier');
	const llm = $derived(!isDocling && !readOnly && !isVisual);
	/** API styles this role accepts (the API rejects any other). */
	const styles = $derived(
		isClassifier
			? [{ id: 'openai_chat', label: 'OpenAI chat completions' }]
			: [
					{ id: 'openai_chat', label: 'OpenAI chat completions' },
					{ id: 'anthropic_messages', label: 'Anthropic Messages' }
				]
	);
	const sizeWarning = $derived.by(() => {
		if (!isClassifier) return '';
		const n = Number(form.model_size_b.trim());
		if (!form.model_size_b.trim()) return 'Declare the model size (at most 9B).';
		return Number.isFinite(n) && n > 9 ? 'Above the 9B limit for the classifier role.' : '';
	});

	const dirty = $derived(
		(Object.keys(form) as (keyof Form)[]).filter((k) => form[k] !== orig[k])
	);
	const changed = $derived(dirty.length > 0 || !!apiKey || clearKey);

	const num = (s: string): number | null => {
		const t = s.trim();
		if (!t) return null;
		const n = Number(t);
		return Number.isFinite(n) ? n : null;
	};

	const extraError = $derived.by(() => {
		if (!form.extra_body.trim()) return '';
		try {
			const v = JSON.parse(form.extra_body);
			return v && typeof v === 'object' && !Array.isArray(v) ? '' : 'Must be a JSON object';
		} catch {
			return 'Not valid JSON';
		}
	});

	const source = (field: string): string | null => {
		const s = config.sources ?? {};
		return (
			s[field] ??
			s[`params.${field}`] ??
			(['temperature', 'max_tokens', 'extra_body', 'model_size_b'].includes(field) ? s.params : null) ??
			null
		);
	};

	const save = async () => {
		if (extraError) return toast.error(`extra_body: ${extraError}`);
		const body: ModelUpdate = {};
		const d = new Set(dirty);
		if (d.has('api_style')) body.api_style = form.api_style;
		if (d.has('base_url')) body.base_url = form.base_url.trim() || null;
		if (d.has('model')) body.model = form.model.trim() || null;
		if (d.has('timeout_s')) body.timeout_s = num(form.timeout_s);
		if (d.has('max_concurrency')) body.max_concurrency = num(form.max_concurrency);
		if (d.has('enabled')) body.enabled = form.enabled;
		if (d.has('supports_vision')) body.supports_vision = form.supports_vision;
		if (isVisual) {
			if (d.has('extra_body'))
				body.params = { extra_body: form.extra_body.trim() ? JSON.parse(form.extra_body) : null };
		} else if (d.has('temperature') || d.has('max_tokens') || d.has('extra_body') || d.has('model_size_b')) {
			body.params = {
				...(config.params ?? {}),
				temperature: num(form.temperature),
				max_tokens: num(form.max_tokens),
				extra_body: form.extra_body.trim() ? JSON.parse(form.extra_body) : null
			};
			if (isClassifier) body.params.model_size_b = num(form.model_size_b);
			else delete body.params.model_size_b;
		}
		if (apiKey.trim()) body.api_key = apiKey.trim();
		else if (clearKey) body.clear_api_key = true;
		saving = true;
		try {
			const c = await saveModel(config.role, body);
			const next = c ?? { ...config };
			orig = toForm(next);
			form = toForm(next);
			apiKey = '';
			clearKey = false;
			result = null;
			onSaved(next);
			toast.success(`${ROLE_LABEL[config.role]} saved. New runs use it.`);
		} catch (e) {
			toast.error(`Save: ${(e as Error).message}`);
		} finally {
			saving = false;
		}
	};

	const test = async () => {
		testing = true;
		result = null;
		testError = '';
		try {
			result = await testModel(config.role);
		} catch (e) {
			testError = (e as Error).message;
		} finally {
			testing = false;
		}
	};

	const input =
		'w-full rounded-xl border border-base-200 bg-transparent px-3 py-2 text-sm outline-none transition focus:border-base-400 disabled:opacity-50 dark:border-base-750 dark:focus:border-base-500';
	const label = 'mb-1 flex items-center gap-1.5 text-xs font-medium text-base-600 dark:text-base-300';
</script>

<section class="rounded-3xl border border-base-200 p-5 dark:border-base-800">
	<div class="mb-4 flex items-start gap-3">
		<span class="flex size-10 shrink-0 items-center justify-center rounded-xl bg-base-100 dark:bg-base-800">
			<Icon name={ABOUT[role]?.icon ?? 'cpu'} class="size-5" />
		</span>
		<div class="min-w-0 flex-1">
			<div class="flex items-center gap-2">
				<h2 class="text-[15px] font-semibold">{ROLE_LABEL[role] ?? role}</h2>
				<span class="font-mono text-[11px] text-base-400">{config.provider_key}</span>
			</div>
			<div class="text-sm text-base-500">{ABOUT[role]?.text ?? ''}</div>
		</div>
		{#if !readOnly}
			<label class="flex items-center gap-2 text-sm text-base-600 dark:text-base-300">
				<SourceBadge source={source('enabled')} />
				Enabled
				<Switch bind:checked={form.enabled} label="Enabled" />
			</label>
		{/if}
	</div>

	<div class="grid grid-cols-1 gap-4 md:grid-cols-2">
		{#if llm && styles.length > 1}
			<div>
				<div class={label}>API style <SourceBadge source={source('api_style')} /></div>
				<div class="grid grid-cols-2 gap-1 rounded-xl bg-base-100 p-1 dark:bg-base-800">
					{#each styles as s (s.id)}
						<button
							class="truncate rounded-lg px-2 py-1.5 text-xs transition {form.api_style === s.id
								? 'bg-base-0 font-medium shadow-sm dark:bg-base-700'
								: 'text-base-500 hover:text-base-800 dark:hover:text-base-100'}"
							onclick={() => (form.api_style = s.id as ApiStyle)}>{s.label}</button
						>
					{/each}
				</div>
			</div>
		{:else}
			<div>
				<div class={label}>API style</div>
				<div class="rounded-xl bg-base-100 px-3 py-2 text-sm text-base-600 dark:bg-base-800 dark:text-base-300">
					{config.api_style === 'docling_serve'
						? 'Docling Serve'
						: config.api_style === 'fastembed'
							? 'FastEmbed (local)'
							: config.api_style === 'colqwen_pooling'
								? 'ColQwen pooling (vLLM /pooling)'
								: config.api_style === 'openai_chat'
									? 'OpenAI chat completions'
									: config.api_style}
				</div>
			</div>
		{/if}

		<div>
			<div class={label}>Base URL <SourceBadge source={source('base_url')} /></div>
			<input
				class="{input} font-mono"
				bind:value={form.base_url}
				disabled={readOnly}
				placeholder={isDocling
					? 'http://localhost:5001'
					: isVisual
						? 'https://host/col-qwen'
						: form.api_style === 'anthropic_messages'
						? 'https://api.anthropic.com'
						: 'https://api.openai.com/v1'}
			/>
		</div>

		{#if !isDocling}
			<div>
				<div class={label}>Model <SourceBadge source={source('model')} /></div>
				<input class="{input} font-mono" bind:value={form.model} disabled={readOnly} placeholder="model name" />
			</div>
		{/if}

		{#if !readOnly}
			<div>
				<div class={label}>
					API key
					{#if config.api_key_source === 'admin' && !clearKey}
						<span class="rounded-full bg-emerald-500/10 px-1.5 py-px text-[10px] font-medium text-emerald-700 dark:text-emerald-300">stored</span>
					{:else if config.api_key_source === 'env'}
						<span class="rounded-full bg-violet-500/10 px-1.5 py-px text-[10px] font-medium text-violet-700 dark:text-violet-300">from .env</span>
					{:else if !config.has_api_key || clearKey}
						<span class="rounded-full bg-base-100 px-1.5 py-px text-[10px] font-medium text-base-500 dark:bg-base-800">not set</span>
					{/if}
				</div>
				<div class="relative">
					<input
						class="{input} pr-9 font-mono"
						type={showKey ? 'text' : 'password'}
						autocomplete="new-password"
						bind:value={apiKey}
						placeholder={config.has_api_key && !clearKey ? '•••••••• (leave empty to keep)' : 'Paste a key'}
					/>
					<button
						class="absolute top-1/2 right-2 -translate-y-1/2 rounded-md p-1 text-base-400 hover:text-base-700 dark:hover:text-base-200"
						aria-label={showKey ? 'Hide key' : 'Show key'}
						onclick={() => (showKey = !showKey)}><Icon name="eye" class="size-4" /></button
					>
				</div>
				{#if config.api_key_source === 'admin'}
					<label class="mt-1 flex items-center gap-1.5 text-xs text-base-500">
						<input type="checkbox" bind:checked={clearKey} disabled={!!apiKey} />
						Remove the stored key{#if config.has_api_key} (falls back to .env if set){/if}
					</label>
				{/if}
			</div>
		{/if}

		{#if llm}
			<div class="grid grid-cols-2 gap-3">
				<div>
					<div class={label}>Temperature <SourceBadge source={source('temperature')} /></div>
					<input class={input} inputmode="decimal" bind:value={form.temperature} placeholder="default" />
				</div>
				<div>
					<div class={label}>Max tokens <SourceBadge source={source('max_tokens')} /></div>
					<input class={input} inputmode="numeric" bind:value={form.max_tokens} placeholder="default" />
				</div>
			</div>
			{#if isClassifier}
				<div>
					<div class={label}>Model size (billions) <SourceBadge source={source('model_size_b')} /></div>
					<input class={input} inputmode="decimal" bind:value={form.model_size_b} placeholder="e.g. 9" />
					{#if sizeWarning}<div class="mt-1 text-xs text-amber-600 dark:text-amber-400">{sizeWarning}</div>{/if}
				</div>
			{/if}
			{#if role === 'vision' || role === 'verifier'}
				<label class="flex items-center gap-2 self-end pb-2 text-sm text-base-600 dark:text-base-300">
					<Switch bind:checked={form.supports_vision} label="Supports images" />
					Model accepts images <SourceBadge source={source('supports_vision')} />
				</label>
			{/if}
		{/if}
	</div>

	{#if !readOnly}
		<button
			class="mt-4 flex items-center gap-1 text-sm text-base-500 hover:text-base-800 dark:hover:text-base-200"
			onclick={() => (advanced = !advanced)}
			aria-expanded={advanced}
		>
			<Icon name={advanced ? 'chevron-down' : 'chevron-right'} class="size-3.5" />Advanced
		</button>
		{#if advanced}
			<div class="fade-in mt-3 grid grid-cols-1 gap-4 md:grid-cols-[minmax(0,1fr)_12rem]">
				{#if llm || isVisual}
					<div>
						<div class={label}>extra_body (JSON) <SourceBadge source={source('extra_body')} /></div>
						<textarea
							class="{input} min-h-24 resize-y font-mono text-xs"
							bind:value={form.extra_body}
							placeholder={'{ "top_p": 0.9 }'}
						></textarea>
						{#if extraError}<div class="mt-1 text-xs text-red-600 dark:text-red-400">{extraError}</div>{/if}
					</div>
				{/if}
				<div class="space-y-3">
					<div>
						<div class={label}>Timeout (s) <SourceBadge source={source('timeout_s')} /></div>
						<input class={input} inputmode="numeric" bind:value={form.timeout_s} placeholder="default" />
					</div>
					<div>
						<div class={label}>Max concurrency <SourceBadge source={source('max_concurrency')} /></div>
						<input class={input} inputmode="numeric" bind:value={form.max_concurrency} placeholder="default" />
					</div>
				</div>
			</div>
		{/if}
	{/if}

	<div class="mt-5 flex flex-wrap items-center gap-2 border-t border-base-100 pt-4 dark:border-base-850">
		<button
			class="inline-flex items-center gap-1.5 rounded-full border border-base-200 px-3.5 py-1.5 text-sm transition hover:bg-base-50 disabled:opacity-40 dark:border-base-750 dark:hover:bg-base-800"
			disabled={testing}
			title={changed ? 'Tests the saved settings: save first to test your changes' : 'Send a tiny request'}
			onclick={test}
		>
			{#if testing}<Spinner className="size-3.5" />{:else}<Icon name="activity" class="size-4" />{/if}
			Test connection
		</button>
		{#if result}
			<span
				class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium {result.ok
					? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
					: 'bg-red-500/10 text-red-700 dark:text-red-300'}"
			>
				<Icon name={result.ok ? 'check-circle' : 'x-circle'} class="size-3.5" />
				{result.ok ? 'Connected' : 'Failed'}{result.latency_ms != null ? ` · ${Math.round(result.latency_ms)} ms` : ''}
			</span>
		{:else if testError}
			<span class="text-xs text-red-600 dark:text-red-400">{testError}</span>
		{/if}
		{#if changed && !readOnly}
			<span class="text-xs text-base-500">Unsaved changes</span>
		{/if}
		{#if !readOnly}
			<button
				class="ml-auto rounded-full bg-base-900 px-4 py-1.5 text-sm text-white transition hover:opacity-85 disabled:opacity-30 dark:bg-base-0 dark:text-base-900"
				disabled={!changed || saving || !!extraError}
				onclick={save}>{saving ? 'Saving…' : 'Save'}</button
			>
		{/if}
	</div>
	{#if result && (result.detail || result.model_reply)}
		<div class="mt-3 space-y-1 rounded-2xl bg-base-50 px-3 py-2 text-xs dark:bg-base-850">
			{#if result.detail}<div class="whitespace-pre-wrap text-base-600 dark:text-base-300">{result.detail}</div>{/if}
			{#if result.model_reply}
				<div><span class="text-base-500">Reply:</span> <span class="font-mono">{result.model_reply}</span></div>
			{/if}
			{#if result.warning}
				<div class="text-amber-700 dark:text-amber-300">Warning: {result.warning}</div>
			{/if}
		</div>
	{/if}
</section>
