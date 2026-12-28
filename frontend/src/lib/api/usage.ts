// Usage dashboard (docs/USAGE_CONTRACTS.md): read-only aggregates of usage_events, chat answers, query logs,
// pipeline runs and Copilot caches. null = not tracked (never a fake 0).
import { qs, request } from './index';

export type UsageFilter = { from?: string; to?: string; version_id?: string | null };

export type ModelAgg = {
	role?: string;
	provider?: string | null;
	model?: string;
	kind?: string;
	calls: number;
	errors: number;
	prompt_tokens: number | null;
	completion_tokens: number | null;
	with_tokens: number;
	tokens_tracked: boolean;
	p50_ms: number | null;
	p95_ms: number | null;
	units: number | null;
};

export type EngineStats = {
	answers: number;
	p50_ms: number | null;
	p95_ms: number | null;
	errors: number;
	insufficient: number;
	insufficient_rate: number | null;
	insufficient_basis: string;
	fallbacks: number;
};

export type Channel = {
	channel: string;
	calls: number;
	nonempty: number;
	results: number;
	errors?: number;
	hit_rate: number | null;
	p50_ms?: number | null;
	tracked: boolean;
	basis?: string;
};

type Section<T> = T & { error?: string };

export type UsageSummary = {
	range: { from: string; to: string; version_id: string | null; days: number };
	generated_at: string;
	tracking: Section<{ usage_events: boolean; first_event_at: string | null; events_in_range: number; note?: string }>;
	ai: Section<{
		tracked: boolean;
		totals: ModelAgg | null;
		by_role: ModelAgg[];
		by_model: ModelAgg[];
		by_source: { source: string; calls: number; prompt_tokens: number | null; completion_tokens: number | null }[];
	}>;
	analytics: Section<{
		questions: number;
		answers: number;
		chats: number;
		engine_split: { toc: number; evidence: number };
		latency: { p50_ms: number | null; p95_ms: number | null };
		by_engine: { toc: EngineStats; evidence: EngineStats };
		insufficient_rate: number | null;
		errors: number;
		verification: Record<string, number>;
		top_documents: { vid: string; title: string; citations: number; answers: number }[];
		top_scopes: { scope: string; answers: number }[];
	}>;
	retrieval: Section<{
		tracked: boolean;
		channels: Channel[];
		by_engine: { engine: string; channel: string; calls: number }[];
		query_log_signals: { signal: string; searches: number; nonempty: number; results: number }[];
		copilot_cache: {
			plan_cache: {
				entries: number;
				hits: number;
				approved: number;
				new_in_range: number;
				used_in_range: number;
				hit_rate: number | null;
				basis: string;
				range_lookups?: number;
				range_hits?: number;
				range_hit_rate?: number;
			};
			retrieval_cache: {
				entries: number;
				new_in_range: number;
				lookups: number | null;
				hits: number | null;
				hit_rate: number | null;
				tracked: boolean;
			};
		};
	}>;
	agents: Section<{
		evidence_answers: number;
		steps_per_answer: { avg: number | null; p50: number | null; p95: number | null; max: number | null };
		turns_avg: number | null;
		forced_final: number;
		tools: { tool: string; count: number }[];
		vision_inspections: number;
		tokens_per_answer:
			| { engine: string; answers: number; prompt_tokens: number | null; completion_tokens: number | null; llm_calls: number | null }[]
			| null;
		step_events: { tool: string; count: number; failed: number }[] | null;
		copilot: {
			runs: number;
			by_state: { state: string; runs: number; done: number; failed: number }[];
			requirements_processed: number;
			requirements_failed: number;
			events: { kind: string; count: number }[];
			usage: { kind: string; events: number; prompt_tokens: number | null; completion_tokens: number | null }[];
		};
	}>;
	pipeline: Section<{
		runs: number;
		by_state: { state: string; runs: number }[];
		pages_processed: number;
		stages: { stage: string; runs: number; failed: number; avg_s: number | null; p95_s: number | null; max_s: number | null }[];
		visual_units: { unit_kind: string; status: string; units: number; in_range: number }[];
		visual_units_total: number;
		extraction_runs: { stage: string; runs: number; failed: number; avg_s: number | null }[];
	}>;
};

export type UsageMetric = 'questions' | 'latency' | 'llm_calls' | 'tokens' | 'retrieval' | 'agent_steps' | 'pipeline';

export type UsageSeries = {
	metric: UsageMetric;
	label: string;
	bucket: 'day' | 'hour';
	tracked: boolean;
	buckets: string[];
	series: { key: string; values: number[] }[];
};

const params = (f: UsageFilter) => ({ from: f.from, to: f.to, version_id: f.version_id ?? undefined });

export const getUsageSummary = (f: UsageFilter = {}) =>
	request<UsageSummary>(`/api/usage/summary${qs(params(f))}`);

export const getUsageSeries = (metric: UsageMetric, f: UsageFilter = {}, bucket: 'day' | 'hour' = 'day') =>
	request<UsageSeries>(`/api/usage/timeseries${qs({ ...params(f), metric, bucket })}`);
