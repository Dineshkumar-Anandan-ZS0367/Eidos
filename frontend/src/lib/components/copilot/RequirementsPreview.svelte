<script lang="ts">
	// Paged list of normalized requirements (one per row × target dimension), filterable by sheet and status.
	import { copilotUnavailable, listRequirements, type EngineeringRequirement } from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import { fmtNum, input } from './util';

	let { workbookId, sheets = [], version = 0 }: { workbookId: string; sheets?: string[]; version?: number } =
		$props();

	const LIMIT = 50;
	let sheet = $state('');
	let status = $state('');
	let offset = $state(0);
	let rows = $state<EngineeringRequirement[]>([]);
	let total = $state<number | null>(null);
	let loading = $state(false);
	let error = $state('');
	let seq = 0;

	const load = async () => {
		const mine = ++seq;
		loading = true;
		try {
			const r = await listRequirements(workbookId, {
				sheet: sheet || undefined,
				status: status || undefined,
				offset,
				limit: LIMIT
			});
			if (mine !== seq) return;
			rows = r.items;
			total = r.total;
			error = '';
		} catch (e) {
			if (mine !== seq) return;
			rows = [];
			error = copilotUnavailable(e) ? 'The requirements endpoint is not available yet.' : (e as Error).message;
		} finally {
			if (mine === seq) loading = false;
		}
	};

	$effect(() => {
		void [workbookId, sheet, status, offset, version];
		load();
	});

	const existingText = (r: EngineeringRequirement) => {
		const x = r.existing;
		if (!x) return '';
		return x.kind === 'formula' ? (x.formula ?? '') : x.kind === 'error' ? String(x.value ?? '#ERR') : fmtNum(x.value);
	};
</script>

<div>
	<div class="mb-2 flex flex-wrap items-center gap-2">
		<div class="text-sm font-medium">Requirements</div>
		{#if total !== null}<span class="text-xs text-base-500">{total.toLocaleString()} total</span>{/if}
		<div class="ml-auto flex items-center gap-2">
			<select class="{input} text-xs" bind:value={sheet} aria-label="Sheet" onchange={() => (offset = 0)}>
				<option value="">All sheets</option>
				{#each sheets as s (s)}<option value={s}>{s}</option>{/each}
			</select>
			<select class="{input} text-xs" bind:value={status} aria-label="Requirement status" onchange={() => (offset = 0)}>
				<option value="">Any status</option>
				{#each ['pending', 'planned', 'retrieved', 'answered', 'skipped_existing', 'not_applicable', 'failed'] as s (s)}
					<option value={s}>{s.replace(/_/g, ' ')}</option>
				{/each}
			</select>
		</div>
	</div>
	{#if error}
		<div class="rounded-2xl bg-base-100 px-4 py-3 text-sm text-base-600 dark:bg-base-850 dark:text-base-300">{error}</div>
	{:else}
		<div class="overflow-x-auto rounded-2xl border border-base-200 dark:border-base-800">
			<table class="w-full min-w-[52rem] text-left text-sm">
				<thead class="bg-base-50 text-xs text-base-500 dark:bg-base-850/60">
					<tr>
						<th class="px-3 py-2 font-normal">Cell</th>
						<th class="px-2 py-2 font-normal">Item</th>
						<th class="px-2 py-2 font-normal">Description</th>
						<th class="px-2 py-2 font-normal">Unit</th>
						<th class="px-2 py-2 font-normal">Dimension</th>
						<th class="px-2 py-2 font-normal">Existing</th>
						<th class="px-2 py-2 font-normal">Status</th>
					</tr>
				</thead>
				<tbody>
					{#each rows as r (r.id)}
						<tr class="border-t border-base-100 align-top dark:border-base-850">
							<td class="px-3 py-1.5 font-mono text-xs whitespace-nowrap">{r.sheet_name}!{r.target?.cell ?? `row ${r.source_row}`}</td>
							<td class="px-2 py-1.5 text-xs whitespace-nowrap">{r.item_code ?? ''}</td>
							<td class="max-w-[28rem] px-2 py-1.5">
								<div class="line-clamp-2" title={[...(r.parent_context ?? []), r.description_raw].join(' › ')}>{r.description_raw}</div>
								{#if r.parent_context?.length}
									<div class="truncate text-xs text-base-500">{r.parent_context.join(' › ')}</div>
								{/if}
								{#if r.remarks}<div class="truncate text-xs text-amber-700 dark:text-amber-300" title={r.remarks}>Remark: {r.remarks}</div>{/if}
							</td>
							<td class="px-2 py-1.5 text-xs whitespace-nowrap">
								{r.unit_raw ?? ''}{#if r.unit_normalized && r.unit_normalized !== r.unit_raw}<span class="text-base-500"> → {r.unit_normalized}</span>{/if}
							</td>
							<td class="px-2 py-1.5 text-xs">{r.dimension?.label ?? ''}</td>
							<td class="px-2 py-1.5 font-mono text-xs">{existingText(r)}</td>
							<td class="px-2 py-1.5 text-xs whitespace-nowrap text-base-500">{r.status.replace(/_/g, ' ')}</td>
						</tr>
					{:else}
						<tr><td colspan="7" class="px-3 py-6 text-center text-xs text-base-500">{loading ? '' : 'No requirements.'}</td></tr>
					{/each}
				</tbody>
			</table>
		</div>
		<div class="mt-2 flex items-center justify-end gap-2 text-xs text-base-500">
			{#if loading}<Spinner className="size-3.5" />{/if}
			<span class="tabular-nums">{rows.length ? `${offset + 1}–${offset + rows.length}` : '0'}{total !== null ? ` of ${total}` : ''}</span>
			<button class="rounded-lg p-1 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850" aria-label="Previous page" disabled={offset === 0 || loading} onclick={() => (offset = Math.max(0, offset - LIMIT))}><Icon name="chevron-left" /></button>
			<button
				class="rounded-lg p-1 hover:bg-base-100 disabled:opacity-30 dark:hover:bg-base-850"
				aria-label="Next page"
				disabled={loading || (total !== null ? offset + LIMIT >= total : rows.length < LIMIT)}
				onclick={() => (offset += LIMIT)}><Icon name="chevron-right" /></button
			>
		</div>
	{/if}
</div>
