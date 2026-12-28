<script lang="ts">
	// "New project": name, icon and optional instructions; opens the project page when created.
	import { tick } from 'svelte';
	import { goto } from '$app/navigation';
	import { createProject } from '$lib/api';
	import { newProjectOpen } from '$lib/stores/ui';
	import { refreshProjects } from '$lib/stores/projects';
	import { toast } from '$lib/stores/toast';
	import Modal from '$lib/components/ui/Modal.svelte';
	import { PROJECT_ICONS } from '$lib/components/projects/icons';

	let show = $state(false);
	let name = $state('');
	let icon = $state('📁');
	let instructions = $state('');
	let busy = $state(false);
	let input = $state<HTMLInputElement>();

	$effect(() => {
		show = $newProjectOpen;
		if ($newProjectOpen) {
			name = '';
			icon = '📁';
			instructions = '';
			tick().then(() => input?.focus());
		}
	});
	$effect(() => {
		if (!show && $newProjectOpen) newProjectOpen.set(false);
	});

	const create = async () => {
		const n = name.trim();
		if (!n || busy) return;
		busy = true;
		try {
			const p = await createProject({
				name: n,
				icon,
				instructions: instructions.trim() || undefined
			});
			newProjectOpen.set(false);
			await refreshProjects();
			goto(`/p/${p.id}`);
		} catch (e) {
			toast.error(`New project: ${(e as Error).message}`);
		} finally {
			busy = false;
		}
	};
</script>

<Modal bind:show title="New project" size="max-w-md">
	<div class="space-y-4 pt-1">
		<div class="flex items-center gap-2 rounded-2xl border border-base-200 px-3 py-2 focus-within:border-base-400 dark:border-base-750">
			<span class="text-lg">{icon}</span>
			<input
				bind:this={input}
				bind:value={name}
				class="min-w-0 flex-1 bg-transparent text-[15px] outline-none placeholder:text-base-400"
				placeholder="Project name, e.g. Refinery tender 2026"
				onkeydown={(e) => e.key === 'Enter' && create()}
			/>
		</div>
		<div>
			<div class="mb-1.5 text-xs text-base-500">Icon</div>
			<div class="flex flex-wrap gap-1">
				{#each PROJECT_ICONS as i (i)}
					<button
						class="flex size-8 items-center justify-center rounded-lg text-base transition {icon === i
							? 'bg-base-150 ring-1 ring-base-300 dark:bg-base-750 dark:ring-base-600'
							: 'hover:bg-base-100 dark:hover:bg-base-750'}"
						onclick={() => (icon = i)}
						aria-label="Icon {i}">{i}</button
					>
				{/each}
			</div>
		</div>
		<div>
			<div class="mb-1.5 text-xs text-base-500">Instructions (optional, used in every answer in this project)</div>
			<textarea
				bind:value={instructions}
				rows="3"
				class="w-full resize-none rounded-2xl border border-base-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-base-400 dark:border-base-750"
				placeholder="e.g. Answer for the piping engineer; always give line numbers and materials."
			></textarea>
		</div>
	</div>
	{#snippet footer()}
		<button
			class="rounded-full border border-base-200 px-4 py-1.5 text-sm hover:bg-base-50 dark:border-base-750 dark:hover:bg-base-800"
			onclick={() => newProjectOpen.set(false)}>Cancel</button
		>
		<button
			class="rounded-full bg-base-900 px-4 py-1.5 text-sm text-white transition hover:bg-base-750 disabled:opacity-40 dark:bg-base-0 dark:text-base-900 dark:hover:bg-base-200"
			disabled={!name.trim() || busy}
			onclick={create}>Create project</button
		>
	{/snippet}
</Modal>
