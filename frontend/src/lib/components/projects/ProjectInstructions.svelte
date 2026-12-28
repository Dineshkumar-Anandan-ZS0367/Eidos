<script lang="ts">
	// Instructions card: text added to every answer in the project's chats.
	import { tick } from 'svelte';
	import { updateProject } from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/ui/Icon.svelte';

	let {
		projectId,
		value = '',
		onSaved
	}: { projectId: string; value?: string | null; onSaved: (v: string) => void } = $props();

	let editing = $state(false);
	let draft = $state('');
	let busy = $state(false);
	let ta = $state<HTMLTextAreaElement>();

	const edit = async () => {
		draft = value ?? '';
		editing = true;
		await tick();
		ta?.focus();
	};

	const save = async () => {
		busy = true;
		try {
			await updateProject(projectId, { instructions: draft.trim() || null });
			onSaved(draft.trim());
			editing = false;
			toast.success('Instructions saved');
		} catch (e) {
			toast.error(`Instructions: ${(e as Error).message}`);
		} finally {
			busy = false;
		}
	};
</script>

<section class="rounded-3xl border border-base-200 p-4 dark:border-base-800">
	<div class="mb-2 flex items-center gap-2">
		<div class="flex-1">
			<div class="text-[15px] font-semibold">Instructions</div>
			<div class="text-xs text-base-500">Added to every answer in this project.</div>
		</div>
		{#if !editing}
			<button
				class="rounded-full p-2 text-base-500 transition hover:bg-base-100 hover:text-base-800 dark:hover:bg-base-850 dark:hover:text-base-100"
				aria-label="Edit instructions"
				title="Edit"
				onclick={edit}><Icon name="edit" /></button
			>
		{/if}
	</div>
	{#if editing}
		<textarea
			bind:this={ta}
			bind:value={draft}
			rows="7"
			class="w-full resize-y rounded-2xl border border-base-200 bg-transparent px-3 py-2 text-sm leading-6 outline-none focus:border-base-400 dark:border-base-750"
			placeholder="e.g. Answer for the piping engineer. Always give line numbers, materials and the drawing number."
			onkeydown={(e) => {
				if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) save();
				if (e.key === 'Escape') editing = false;
			}}
		></textarea>
		<div class="mt-2 flex justify-end gap-2">
			<button
				class="rounded-full border border-base-200 px-3.5 py-1.5 text-sm hover:bg-base-50 dark:border-base-750 dark:hover:bg-base-850"
				onclick={() => (editing = false)}>Cancel</button
			>
			<button
				class="rounded-full bg-base-900 px-3.5 py-1.5 text-sm text-white transition hover:opacity-85 disabled:opacity-40 dark:bg-base-0 dark:text-base-900"
				disabled={busy}
				onclick={save}>Save</button
			>
		</div>
	{:else if value}
		<button class="block w-full text-left" onclick={edit}>
			<div class="line-clamp-6 text-sm leading-6 whitespace-pre-wrap text-base-700 dark:text-base-300">
				{value}
			</div>
		</button>
	{:else}
		<button
			class="w-full rounded-2xl border border-dashed border-base-300 px-3 py-4 text-sm text-base-500 transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
			onclick={edit}>Tell Eidos how to answer in this project</button
		>
	{/if}
</section>
