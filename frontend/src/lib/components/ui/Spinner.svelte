<script lang="ts">
	let { className = 'size-4' }: { className?: string } = $props();
</script>

<div class="flex justify-center" role="status" aria-label="Loading">
	<span
		class="inline-block animate-spin rounded-full border-2 border-current border-t-transparent opacity-60 {className}"
	></span>
</div>
