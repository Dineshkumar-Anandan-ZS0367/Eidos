<script lang="ts">
	// Shows a "open sidebar" button (and a quick "new chat") in page headers while the sidebar is hidden.
	import { mobile, showSidebar } from '$lib/stores/ui';
	import Icon from '$lib/components/ui/Icon.svelte';
</script>

{#if !$showSidebar || $mobile}
	<div class="flex items-center">
		<button
			class="sk-btn sk-btn--ghost sk-btn--round"
			title="Open sidebar"
			aria-label="Open sidebar"
			onclick={() => showSidebar.set(true)}><Icon name="sidebar" class="size-[18px]" /></button
		>
		<a href="/" class="sk-btn sk-btn--ghost sk-btn--round" title="New chat" aria-label="New chat"
			><Icon name="edit" class="size-[18px]" /></a
		>
	</div>
{/if}
