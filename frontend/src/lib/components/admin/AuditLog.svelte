<script lang="ts">
	// Admin → Audit: who did what and when (chat / project / file / document deletes, renames, moves,
	// run pause / resume / kill, Admin changes). Newest first; filter by area or text; "Load more" pages back.
	import { onMount } from 'svelte';
	import { listAudit, type AuditEntry } from '$lib/api';
	import Spinner from '$lib/components/ui/Spinner.svelte';

	const AREAS = [
		{ id: '', label: 'All' },
		{ id: 'chat.*', label: 'Chats' },
		{ id: 'project.*', label: 'Projects' },
		{ id: 'document.*', label: 'Documents' },
		{ id: 'run.*', label: 'Runs' },
		{ id: 'admin.*', label: 'Admin' }
	];
	const PAGE = 100;

	let rows = $state<AuditEntry[]>([]);
	let area = $state('');
	let q = $state('');
	let loading = $state(false);
	let error = $state('');
	let more = $state(false);
	let open = $state<string | null>(null);
	let timer: ReturnType<typeof setTimeout> | null = null;

	const load = async (append = false) => {
		loading = true;
		error = '';
		try {
			const before = append && rows.length ? (rows[rows.length - 1].at ?? undefined) : undefined;
			const got = await listAudit({ action: area || undefined, q: q.trim() || undefined, limit: PAGE, before });
			rows = append ? [...rows, ...got] : got;
			more = got.length === PAGE;
		} catch (e) {
			error = (e as Error).message;
		} finally {
			loading = false;
		}
	};
	onMount(() => load());

	const tone = (a: string) =>
		/delete|kill|remove/.test(a)
			? 'bg-red-500/10 text-red-700 dark:text-red-300'
			: /admin\./.test(a)
				? 'bg-amber-500/10 text-amber-700 dark:text-amber-300'
				: 'bg-base-100 text-base-700 dark:bg-base-800 dark:text-base-200';
	const when = (s: string | null) => (s ? new Date(s).toLocaleString() : '');
	const browser = (ua?: string | null) => {
		if (!ua) return '';
		const m = ua.match(/(Edg|Chrome|Firefox|Safari)\/[\d.]+/);
		return m ? m[0].replace('Edg', 'Edge') : ua.slice(0, 40);
	};
</script>

<div class="mb-3 flex flex-wrap items-center gap-2">
	<div class="flex flex-wrap gap-1">
		{#each AREAS as a (a.id)}
			<button
				class="rounded-full px-3 py-1 text-xs transition {area === a.id
					? 'bg-base-900 text-white dark:bg-base-0 dark:text-base-900'
					: 'bg-base-100 text-base-700 hover:bg-base-150 dark:bg-base-800 dark:text-base-200'}"
				onclick={() => {
					area = a.id;
					load();
				}}>{a.label}</button
			>
		{/each}
	</div>
	<input
		class="ml-auto w-60 rounded-xl border border-base-200 bg-transparent px-3 py-1.5 text-sm outline-none dark:border-base-750"
		placeholder="Search the audit log…"
		bind:value={q}
		oninput={() => {
			if (timer) clearTimeout(timer);
			timer = setTimeout(() => load(), 300);
		}}
	/>
</div>

{#if error}
	<div class="rounded-2xl bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300">{error}</div>
{:else if !rows.length && loading}
	<div class="py-16"><Spinner className="size-5" /></div>
{:else if !rows.length}
	<div class="py-12 text-center text-sm text-base-500">Nothing recorded yet.</div>
{:else}
	<div class="divide-y divide-base-100 rounded-2xl border border-base-150 dark:divide-base-800 dark:border-base-800">
		{#each rows as r (r.id)}
			<div class="px-4 py-2.5">
				<button class="flex w-full items-start gap-3 text-left" onclick={() => (open = open === r.id ? null : r.id)}>
					<span class="w-40 shrink-0 text-xs text-base-500 tabular-nums">{when(r.at)}</span>
					<span class="shrink-0 rounded-md px-1.5 py-0.5 font-mono text-[11px] {tone(r.action)}">{r.action}</span>
					<span class="min-w-0 flex-1 text-sm">{r.summary}</span>
					<span class="hidden shrink-0 text-xs text-base-400 md:block">{browser(r.client?.user_agent)}</span>
				</button>
				{#if open === r.id}
					<div class="mt-2 ml-43 rounded-xl bg-base-50 p-3 text-xs dark:bg-base-900">
						<div class="mb-1 text-base-500">
							{r.actor}{r.client?.ip ? ` · ${r.client.ip}` : ''}{r.target_kind ? ` · ${r.target_kind} ${r.target_id ?? ''}` : ''}
						</div>
						<pre class="overflow-x-auto whitespace-pre-wrap break-words">{JSON.stringify(r.details, null, 2)}</pre>
					</div>
				{/if}
			</div>
		{/each}
	</div>
	{#if more}
		<div class="mt-3 text-center">
			<button
				class="rounded-xl border border-base-200 px-4 py-1.5 text-sm hover:bg-base-50 dark:border-base-750 dark:hover:bg-base-850"
				disabled={loading}
				onclick={() => load(true)}>{loading ? 'Loading…' : 'Load more'}</button
			>
		</div>
	{/if}
{/if}
