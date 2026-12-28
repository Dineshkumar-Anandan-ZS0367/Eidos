<script lang="ts">
	import { confirmState } from '$lib/stores/confirm';
	import ConfirmDialog from './ConfirmDialog.svelte';

	let show = $state(false);
	$effect(() => {
		show = !!$confirmState;
	});
	$effect(() => {
		// closed by Cancel, Escape or the backdrop
		if (!show && $confirmState) {
			$confirmState.resolve(false);
			confirmState.set(null);
		}
	});
</script>

<ConfirmDialog
	bind:show
	title={$confirmState?.title ?? ''}
	message={$confirmState?.message ?? ''}
	confirmLabel={$confirmState?.confirmLabel ?? 'Confirm'}
	danger={$confirmState?.danger ?? true}
	onConfirm={() => {
		const c = $confirmState;
		confirmState.set(null);
		c?.resolve(true);
	}}
/>
