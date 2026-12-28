<script lang="ts">
	import { i18n } from '$lib/i18n';
	// Small popover to change the Eidos API base URL (stored in localStorage['eidos.apiUrl']).
		import { toast } from '$lib/stores/toast';
	import {
		defaultEidosApiBase,
		eidosApiBase,
		getHealth,
		setEidosApiBase,
		type EidosHealth
	} from '$lib/api';
	import Icon from '$lib/components/ui/Icon.svelte';
	import Spinner from '$lib/components/ui/Spinner.svelte';


	let { health = null, onSaved }: { health?: EidosHealth | null; onSaved?: () => void } = $props();

	let open = $state(false);
	let url = $state('');
	let testing = $state(false);
	let result = $state<EidosHealth | null>(null);
	let testError = $state('');
	let box: HTMLDivElement;

	const toggle = () => {
		open = !open;
		if (open) {
			url = $eidosApiBase;
			result = null;
			testError = '';
		}
	};

	const save = () => {
		setEidosApiBase(url.trim() === defaultEidosApiBase() ? '' : url);
		toast.success($i18n.t('Eidos API URL saved'));
		open = false;
		onSaved?.();
	};

	const reset = () => {
		url = defaultEidosApiBase();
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
		class="flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs text-base-500 transition hover:bg-base-100 dark:hover:bg-base-850"
		title={$i18n.t('Eidos API settings')}
		aria-label={$i18n.t('Eidos API settings')}
		onclick={toggle}
	>
		<span
			class="inline-block size-2 rounded-full {health === null
				? 'bg-base-300 dark:bg-base-600'
				: health.ok
					? 'bg-emerald-500'
					: 'bg-amber-500'}"
		></span>
		<span class="hidden max-w-[14rem] truncate md:inline">{$eidosApiBase}</span>
		<Icon name="cog" class="size-4" />
	</button>

	{#if open}
		<div
			class="absolute right-0 top-full z-40 mt-1 w-[22rem] space-y-2.5 rounded-2xl border border-base-100 bg-base-0 p-3 text-sm shadow-lg dark:border-base-800 dark:bg-base-900"
		>
			<div class="font-medium">{$i18n.t('Eidos API')}</div>
			<input
				class="w-full rounded-xl border border-base-100 bg-transparent px-3 py-1.5 font-mono text-xs outline-none dark:border-base-800"
				bind:value={url}
				placeholder={defaultEidosApiBase()}
				onkeydown={(e) => e.key === 'Enter' && save()}
			/>
			<div class="text-xs text-base-500">
				{$i18n.t('Default')}: <span class="font-mono">{defaultEidosApiBase()}</span>
			</div>
			<div class="flex flex-wrap gap-1.5">
				<button
					class="rounded-xl bg-base-900 px-3 py-1 text-xs text-white transition hover:bg-base-850 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-0"
					onclick={save}>{$i18n.t('Save')}</button
				>
				<button
					class="rounded-xl border border-base-200 px-3 py-1 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					onclick={test}
					disabled={testing}>{$i18n.t('Test connection')}</button
				>
				<button
					class="rounded-xl border border-base-200 px-3 py-1 text-xs transition hover:bg-base-50 dark:border-base-700 dark:hover:bg-base-850"
					onclick={reset}>{$i18n.t('Reset to default')}</button
				>
			</div>
			{#if testing}
				<Spinner className="size-4" />
			{:else if testError}
				<div class="text-xs text-red-500">{testError}</div>
			{:else if result}
				<div class="grid grid-cols-2 gap-1 text-xs">
					<div class="flex items-center gap-1.5">
						<span class="size-2 rounded-full {dot(result.ok)}"></span>API {result.version ?? ''}
					</div>
					<div class="flex items-center gap-1.5">
						<span class="size-2 rounded-full {dot(result.db)}"></span>{$i18n.t('Database')}
					</div>
					<div class="flex items-center gap-1.5">
						<span class="size-2 rounded-full {dot(result.qdrant)}"></span>Qdrant
					</div>
					<div class="flex items-center gap-1.5">
						<span class="size-2 rounded-full {dot(result.docling?.ok)}"></span>Docling
					</div>
				</div>
			{/if}
		</div>
	{/if}
</div>
