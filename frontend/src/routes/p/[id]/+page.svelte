<script lang="ts">
	// /p/[id] — a project: editable name and icon, a composer that starts a chat in the project, the project's
	// chats, and on the right the Files card (upload, run state, pause / resume / kill, frozen lock, unlink)
	// and the Instructions card.
	import { onDestroy, tick, untrack } from 'svelte';
	import { page } from '$app/state';
	import {
		EidosApiError,
		getProject,
		isActiveRun,
		listProjectFiles,
		projectIcon,
		updateProject,
		type ProjectDetail
	} from '$lib/api';
	import { patchProjectRow, projectChats } from '$lib/stores/projects';
	import { runCache, watchRuns } from '$lib/stores/runs';
	import { toast } from '$lib/stores/toast';
	import { loadEidosConfig } from '$lib/components/eidos/util';
	import PageHeader from '$lib/components/layout/PageHeader.svelte';
	import ChatRow from '$lib/components/layout/ChatRow.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Menu from '$lib/components/ui/Menu.svelte';
	import DropZone from '$lib/components/chat/DropZone.svelte';
	import NewChatComposer from '$lib/components/chat/NewChatComposer.svelte';
	import ModelBadge from '$lib/components/chat/ModelBadge.svelte';
	import ProjectFiles from '$lib/components/projects/ProjectFiles.svelte';
	import ProjectInstructions from '$lib/components/projects/ProjectInstructions.svelte';
	import { PROJECT_ICONS } from '$lib/components/projects/icons';

	const id = $derived(page.params.id ?? '');

	let project = $state<ProjectDetail | null>(null);
	let loading = $state(true);
	let error = $state('');
	let filesCard = $state<ProjectFiles>();
	let editingName = $state(false);
	let nameDraft = $state('');
	let nameInput = $state<HTMLInputElement>();
	let iconMenu = $state(false);
	let timer: ReturnType<typeof setTimeout> | null = null;

	const load = async (pid: string) => {
		try {
			const p = await getProject(pid);
			if (pid !== id) return;
			project = p;
			error = '';
			projectChats.update((m) => ({ ...m, [pid]: p.chats ?? [] }));
			watchRuns((p.files ?? []).map((f) => f.run));
		} catch (e) {
			error =
				e instanceof EidosApiError && e.status === 404 ? 'This project no longer exists.' : (e as Error).message;
		} finally {
			loading = false;
		}
		schedule(pid);
	};

	// while a file is processing, refresh the file list (status, pages) every 3 s
	const schedule = (pid: string) => {
		if (timer) clearTimeout(timer);
		timer = null;
		const busy = (project?.files ?? []).some((f) =>
			isActiveRun(((f.run?.id && $runCache[f.run.id]) || f.run)?.state)
		);
		if (busy)
			timer = setTimeout(async () => {
				try {
					const files = await listProjectFiles(pid);
					if (project && pid === id) project.files = files;
				} catch {
					/* keep */
				}
				schedule(pid);
			}, 3000);
	};

	$effect(() => {
		const pid = id;
		loading = true;
		project = null;
		untrack(() => {
			loadEidosConfig();
			load(pid);
		});
	});
	onDestroy(() => timer && clearTimeout(timer));

	const startRename = async () => {
		if (!project) return;
		nameDraft = project.name;
		editingName = true;
		await tick();
		nameInput?.select();
	};

	const save = async (patch: { name?: string; icon?: string }) => {
		if (!project) return;
		const old = { name: project.name, icon: project.icon };
		Object.assign(project, patch);
		patchProjectRow(project.id, patch);
		try {
			await updateProject(project.id, patch);
		} catch (e) {
			Object.assign(project, old);
			patchProjectRow(project.id, old);
			toast.error(`Project: ${(e as Error).message}`);
		}
	};

	const commitName = () => {
		if (!editingName) return;
		editingName = false;
		const n = nameDraft.trim();
		if (n && n !== project?.name) save({ name: n });
	};

	const chats = $derived($projectChats[id] ?? project?.chats ?? []);
</script>

<svelte:head><title>{project?.name ?? 'Project'} · Eidos</title></svelte:head>

<DropZone
	onFiles={(f) => filesCard?.upload(f)}
	disabled={!project}
	label="Add files to the project"
	class="flex h-full min-h-0 flex-col"
>
	<PageHeader>
		{#snippet actions()}<ModelBadge />{/snippet}
	</PageHeader>

	<div class="min-h-0 flex-1 overflow-y-auto">
		{#if loading}
			<div class="py-20"><Spinner className="size-5" /></div>
		{:else if error || !project}
			<div class="py-20 text-center text-sm text-red-600 dark:text-red-300">{error}</div>
		{:else}
			<div class="mx-auto grid w-full max-w-6xl grid-cols-1 gap-8 px-4 pt-6 pb-16 lg:grid-cols-[minmax(0,1fr)_340px] lg:px-8">
				<div class="min-w-0">
					<!-- title + icon -->
					<div class="mb-6 flex items-center gap-3">
						<Menu bind:open={iconMenu} align="start" width="w-64">
							{#snippet trigger(toggle)}
								<button
									class="flex size-11 items-center justify-center rounded-2xl bg-base-100 text-2xl transition hover:bg-base-150 dark:bg-base-800 dark:hover:bg-base-750"
									title="Change icon"
									aria-label="Change icon"
									onclick={toggle}>{projectIcon(project)}</button
								>
							{/snippet}
							{#snippet children(close)}
								<div class="grid grid-cols-8 gap-0.5 p-1">
									{#each PROJECT_ICONS as i (i)}
										<button
											class="flex size-7 items-center justify-center rounded-lg text-base hover:bg-base-100 dark:hover:bg-base-750"
											onclick={() => {
												close();
												save({ icon: i });
											}}>{i}</button
										>
									{/each}
								</div>
							{/snippet}
						</Menu>
						{#if editingName}
							<input
								bind:this={nameInput}
								bind:value={nameDraft}
								class="min-w-0 flex-1 rounded-xl border border-base-300 bg-transparent px-2 py-1 text-2xl font-semibold tracking-tight outline-none dark:border-base-700"
								onkeydown={(e) => {
									if (e.key === 'Enter') commitName();
									if (e.key === 'Escape') editingName = false;
								}}
								onblur={commitName}
							/>
						{:else}
							<button
								class="group flex min-w-0 items-center gap-2 rounded-xl px-2 py-1 text-left hover:bg-base-50 dark:hover:bg-base-850"
								title="Rename"
								onclick={startRename}
							>
								<h1 class="truncate text-2xl font-semibold tracking-tight">{project.name}</h1>
								<Icon name="edit" class="size-4 shrink-0 text-base-400 opacity-0 group-hover:opacity-100" />
							</button>
						{/if}
					</div>

					<NewChatComposer projectId={project.id} placeholder={`New chat in ${project.name}`} />

					<!-- chats -->
					<div class="mt-8">
						<div class="mb-2 px-1 text-sm font-medium text-base-500">Chats in this project</div>
						{#if !chats.length}
							<div class="rounded-2xl border border-dashed border-base-200 px-4 py-8 text-center text-sm text-base-500 dark:border-base-750">
								No chats yet. Ask something above; it is answered from the project's files.
							</div>
						{:else}
							<div class="divide-y divide-base-100 dark:divide-base-850">
								{#each chats as c (c.id)}
									<div class="py-1">
										<ChatRow chat={c} />
										{#if c.last_message_preview}
											<div class="truncate px-2.5 pb-1 text-xs text-base-500">{c.last_message_preview}</div>
										{/if}
									</div>
								{/each}
							</div>
						{/if}
					</div>
				</div>

				<aside class="space-y-4">
					<ProjectFiles
						bind:this={filesCard}
						projectId={project.id}
						files={project.files ?? []}
						onChanged={() => load(project?.id ?? id)}
					/>
					<ProjectInstructions
						projectId={project.id}
						value={project.instructions}
						onSaved={(v) => project && (project.instructions = v)}
					/>
				</aside>
			</div>
		{/if}
	</div>
</DropZone>
