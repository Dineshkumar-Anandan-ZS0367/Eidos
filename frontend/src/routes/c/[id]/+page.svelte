<script lang="ts">
	import { page } from '$app/stores';
	import ChatView from '$lib/components/chat/ChatView.svelte';

	const id = $derived($page.params.id ?? '');
</script>

{#key id}
	<ChatView {id} />
{/key}
