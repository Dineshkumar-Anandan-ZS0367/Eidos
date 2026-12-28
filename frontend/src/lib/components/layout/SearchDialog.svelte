<script lang="ts">
	// ⌘K "Search chats": recent chats when empty, server-side search (title and messages) while typing.
	// Arrow keys move, Enter opens.
	import { tick } from 'svelte';
	import { goto } from '$app/navigation';
	import { listChats, type ChatSession } from '$lib/api';
	import { searchOpen } from '$lib/stores/ui';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';

	let q = $state('');
	let rows = $state<ChatSession[]>([]);
	let loading = $state(false);
	let error = $state('');
	let sel = $state(0);
	let input = $state<HTMLInputElement>();
	let list = $state<HTMLDivElement>();
	let timer: ReturnType<typeof setTimeout> | null = null;
	let seq = 0;

	const load = async (query: string) => {
		const mine = ++seq;
		loading = true;
		try {
			const r = await listChats(query);
			if (mine !== seq) return;
			rows = (r ?? []).slice(0, 50);
			error = '';
		} catch (e) {
			if (mine === seq) error = (e as Error).message;
		} finally {
			if (mine === seq) loading = false;
		}
		sel = 0;
	};

	$effect(() => {
		if ($searchOpen) {
			q = '';
			sel = 0;
			load('');
			tick().then(() => input?.focus());
		}
	});

	const onInput = () => {
		if (timer) clearTimeout(timer);
		timer = setTimeout(() => load(q), 200);
	};

	const close = () => searchOpen.set(false);

	// item 0 is "New chat"
	const total = $derived(rows.length + 1);
	const open = (i: number) => {
		close();
		if (i === 0) goto('/');
		else goto(`/c/${rows[i - 1].id}`);
	};

	const onKey = async (e: KeyboardEvent) => {
		if (e.key === 'ArrowDown') {
			e.preventDefault();
			sel = (sel + 1) % total;
		} else if (e.key === 'ArrowUp') {
			e.preventDefault();
			sel = (sel - 1 + total) % total;
		} else if (e.key === 'Enter') {
			e.preventDefault();
			open(sel);
			return;
		} else return;
		await tick();
		list?.querySelector(`[data-i="${sel}"]`)?.scrollIntoView({ block: 'nearest' });
	};

	const when = (s: string) => {
		const d = new Date(s);
		if (Number.isNaN(d.getTime())) return '';
		const days = Math.floor((Date.now() - d.getTime()) / 86400000);
		if (days < 1) return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
		if (days < 7) return d.toLocaleDateString(undefined, { weekday: 'short' });
		return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
	};

	/** The matched part of a preview, around the query. */
	const excerpt = (text: string | null | undefined) => {
		if (!text) return '';
		const t = text.replace(/\s+/g, ' ');
		const i = q.trim() ? t.toLowerCase().indexOf(q.trim().toLowerCase()) : -1;
		return i > 40 ? `…${t.slice(i - 30, i + 110)}` : t.slice(0, 140);
	};
</script>

<svelte:window
	onkeydown={(e) => {
		if ($searchOpen && e.key === 'Escape') {
			e.stopPropagation();
			close();
		}
	}}
/>

{#if $searchOpen}
	<div
		class="fixed inset-0 z-[110] flex items-start justify-center bg-black/40 p-4 pt-[12vh] dark:bg-black/60"
		role="presentation"
		onpointerdown={(e) => e.target === e.currentTarget && close()}
	>
		<div
			class="pop-in flex max-h-[70dvh] w-full max-w-2xl flex-col overflow-hidden rounded-3xl bg-base-0 shadow-2xl dark:bg-base-850"
			role="dialog"
			aria-modal="true"
			aria-label="Search chats"
		>
			<div class="flex items-center gap-2 border-b border-base-100 px-5 py-3.5 dark:border-base-750">
				<Icon name="search" class="size-[18px] text-base-400" />
				<input
					bind:this={input}
					bind:value={q}
					oninput={onInput}
					onkeydown={onKey}
					class="min-w-0 flex-1 bg-transparent text-[15px] outline-none placeholder:text-base-400"
					placeholder="Search chats…"
					aria-label="Search chats"
				/>
				{#if loading}<Spinner className="size-4" />{/if}
				<button
					class="rounded-full p-1.5 text-base-500 hover:bg-base-100 dark:hover:bg-base-750"
					aria-label="Close"
					onclick={close}><Icon name="x" /></button
				>
			</div>
			<div bind:this={list} class="min-h-0 flex-1 overflow-y-auto p-2">
				<button
					data-i="0"
					class="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm {sel === 0
						? 'bg-base-100 dark:bg-base-750'
						: ''}"
					onpointermove={() => (sel = 0)}
					onclick={() => open(0)}
				>
					<Icon name="edit" class="size-[18px]" />
					<span>New chat</span>
				</button>
				{#if error}
					<div class="px-3 py-2 text-sm text-red-600 dark:text-red-300">{error}</div>
				{:else if !loading && !rows.length}
					<div class="px-3 py-6 text-center text-sm text-base-500">
						{q.trim() ? 'No chats match.' : 'No chats yet.'}
					</div>
				{/if}
				{#if rows.length}
					<div class="px-3 pt-3 pb-1 text-xs text-base-400">{q.trim() ? 'Results' : 'Recent'}</div>
				{/if}
				{#each rows as c, i (c.id)}
					<button
						data-i={i + 1}
						class="flex w-full items-start gap-3 rounded-xl px-3 py-2.5 text-left {sel === i + 1
							? 'bg-base-100 dark:bg-base-750'
							: ''}"
						onpointermove={() => (sel = i + 1)}
						onclick={() => open(i + 1)}
					>
						<Icon name={c.project_id ? 'folder' : 'chat'} class="mt-0.5 size-[18px] shrink-0 text-base-500" />
						<span class="min-w-0 flex-1">
							<span class="flex items-baseline gap-2">
								<span class="truncate text-sm font-medium">{c.title || 'New chat'}</span>
								{#if c.project_name}
									<span class="shrink-0 truncate text-xs text-base-500">in {c.project_name}</span>
								{/if}
							</span>
							{#if c.last_message_preview}
								<span class="block truncate text-xs text-base-500">{excerpt(c.last_message_preview)}</span>
							{/if}
						</span>
						<span class="shrink-0 text-xs text-base-400">{when(c.updated_at || c.created_at)}</span>
					</button>
				{/each}
			</div>
		</div>
	</div>
{/if}
