<script lang="ts">
	// Sidebar settings: theme, Eidos API URL, and data controls (delete all chats - recorded in Admin → Audit).
	import { toast } from '$lib/stores/toast';
	import { setTheme, theme, type ThemeChoice } from '$lib/stores/theme';
	import {
		deleteAllChats,
		defaultEidosApiBase,
		eidosApiBase,
		getHealth,
		setEidosApiBase,
		type EidosHealth
	} from '$lib/api';
	import Icon, { type IconName } from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import ArchivedChats from './ArchivedChats.svelte';
	import { refreshChats } from '$lib/stores/chats';
	import { confirmAction } from '$lib/stores/confirm';
	import { refreshProjectChats, refreshProjects } from '$lib/stores/projects';
	import { goto } from '$app/navigation';
	import { loadEidosConfig } from '$lib/components/eidos/util';

	let open = $state(false);
	let url = $state('');
	let testing = $state(false);
	let result = $state<EidosHealth | null>(null);
	let testError = $state('');
	let box = $state<HTMLDivElement>();
	let includeProjects = $state(false);
	let showArchived = $state(false);
	let deleting = $state(false);

	const deleteAll = async () => {
		const ok = await confirmAction({
			title: includeProjects ? 'Delete ALL chats?' : 'Delete all chats?',
			message: includeProjects
				? 'Every chat, including chats inside projects, and their messages will be deleted. Projects and documents are kept. This is recorded in the audit log.'
				: 'All chats that are not in a project, and their messages, will be deleted. Project chats, projects and documents are kept. This is recorded in the audit log.',
			confirmLabel: 'Delete chats'
		});
		if (!ok) return;
		deleting = true;
		try {
			const r = await deleteAllChats(includeProjects);
			toast.success(`${r.deleted} chat(s) deleted`);
			await refreshChats();
			refreshProjects();
			if (includeProjects) {
				const { get } = await import('svelte/store');
				const { projects } = await import('$lib/stores/projects');
				for (const p of get(projects)) refreshProjectChats(p.id);
			}
			open = false;
			goto('/');
		} catch (e) {
			toast.error(`Delete chats: ${(e as Error).message}`);
		} finally {
			deleting = false;
		}
	};

	const themes: { id: ThemeChoice; label: string; icon: IconName }[] = [
		{ id: 'system', label: 'System', icon: 'monitor' },
		{ id: 'light', label: 'Light', icon: 'sun' },
		{ id: 'dark', label: 'Dark', icon: 'moon' }
	];

	const toggle = () => {
		open = !open;
		if (open) {
			url = $eidosApiBase;
			result = null;
			testError = '';
		}
	};

	const save = () => {
		const v = url.trim();
		setEidosApiBase(!v || v === defaultEidosApiBase() ? '' : v);
		toast.success('Eidos API URL saved');
		open = false;
		loadEidosConfig(true);
		refreshChats();
	};

	const test = async () => {
		testing = true;
		result = null;
		testError = '';
		try {
			result = await getHealth(url.trim() || defaultEidosApiBase());
		} catch (e) {
			testError = (e as Error).message;
		} finally {
			testing = false;
		}
	};

	const dot = (ok: boolean | undefined) => (ok ? 'bg-emerald-500' : 'bg-red-500');
</script>

<svelte:window
	onclick={(e) => {
		if (open && box && !box.contains(e.target as Node)) open = false;
	}}
/>

<div class="relative" bind:this={box}>
	<button
		class="flex h-9 w-full items-center gap-2.5 rounded-lg px-2.5 text-sm text-base-800 transition hover:bg-base-100 dark:text-base-200 dark:hover:bg-base-850"
		onclick={toggle}
		aria-expanded={open}
	>
		<Icon name="cog" class="size-[18px]" />
		<span>Settings</span>
	</button>

	{#if open}
		<div
			class="pop-in absolute bottom-full left-0 z-50 mb-1 w-72 space-y-3 rounded-2xl border border-base-200 bg-base-0 p-3 text-sm shadow-xl dark:border-base-750 dark:bg-base-800"
		>
			<div>
				<div class="mb-1 text-xs font-medium text-base-500">Theme</div>
				<div class="grid grid-cols-3 gap-1 rounded-xl bg-base-50 p-0.5 dark:bg-base-850">
					{#each themes as t (t.id)}
						<button
							class="flex items-center justify-center gap-1 rounded-lg py-1 text-xs transition {$theme ===
							t.id
								? 'bg-base-0 shadow-sm dark:bg-base-700'
								: 'text-base-500 hover:text-base-800 dark:hover:text-base-100'}"
							onclick={() => setTheme(t.id)}><Icon name={t.icon} class="size-3.5" />{t.label}</button
						>
					{/each}
				</div>
			</div>

			<div>
				<div class="mb-1 text-xs font-medium text-base-500">Eidos API URL</div>
				<input
					class="w-full rounded-xl border border-base-100 bg-transparent px-2.5 py-1.5 font-mono text-xs outline-none dark:border-base-800"
					bind:value={url}
					placeholder={defaultEidosApiBase()}
					onkeydown={(e) => e.key === 'Enter' && save()}
				/>
				<div class="mt-1 text-[11px] text-base-500">
					Default: <span class="font-mono">{defaultEidosApiBase()}</span>
				</div>
				<div class="mt-2 flex flex-wrap gap-1.5">
					<button
						class="rounded-lg bg-base-900 px-2.5 py-1 text-xs text-white hover:bg-base-800 dark:bg-base-100 dark:text-base-900"
						onclick={save}>Save</button
					>
					<button
						class="rounded-lg border border-base-200 px-2.5 py-1 text-xs hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
						disabled={testing}
						onclick={test}>Test</button
					>
					<button
						class="rounded-lg border border-base-200 px-2.5 py-1 text-xs hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
						onclick={() => (url = defaultEidosApiBase())}>Reset</button
					>
				</div>
				{#if testing}
					<div class="mt-2"><Spinner /></div>
				{:else if testError}
					<div class="mt-2 text-xs text-red-500">{testError}</div>
				{:else if result}
					<div class="mt-2 grid grid-cols-2 gap-1 text-xs">
						<span class="flex items-center gap-1.5"
							><span class="size-2 rounded-full {dot(result.ok)}"></span>API {result.version ??
								''}</span
						>
						<span class="flex items-center gap-1.5"
							><span class="size-2 rounded-full {dot(result.db)}"></span>Database</span
						>
						<span class="flex items-center gap-1.5"
							><span class="size-2 rounded-full {dot(result.qdrant)}"></span>Qdrant</span
						>
						<span class="flex items-center gap-1.5"
							><span class="size-2 rounded-full {dot(result.docling?.ok)}"></span>Docling</span
						>
					</div>
				{/if}
			</div>
			<div class="border-t border-base-100 px-3 pt-3 pb-3 dark:border-base-800">
				<div class="mb-1 text-xs font-medium text-base-500">Data controls</div>
				<button
					class="mb-2 flex w-full items-center justify-center gap-1.5 rounded-lg border border-base-200 px-2.5 py-1.5 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					onclick={() => {
						showArchived = true;
						open = false;
					}}><Icon name="archive" class="size-3.5" />Archived chats</button
				>
				<label class="mb-2 flex items-center gap-2 text-xs text-base-600 dark:text-base-300">
					<input type="checkbox" bind:checked={includeProjects} class="accent-red-600" />
					Include chats inside projects
				</label>
				<button
					class="flex w-full items-center justify-center gap-1.5 rounded-lg border border-red-500/40 px-2.5 py-1.5 text-xs text-red-600 transition hover:bg-red-500/10 disabled:opacity-50 dark:text-red-400"
					disabled={deleting}
					onclick={deleteAll}
					><Icon name="trash" class="size-3.5" />{deleting ? 'Deleting…' : 'Delete all chats'}</button
				>
				<a href="/admin?tab=audit" class="mt-2 block text-center text-[11px] text-base-500 hover:underline" onclick={() => (open = false)}
					>View the audit log</a
				>
			</div>
		</div>
	{/if}
</div>

<ArchivedChats bind:show={showArchived} />
