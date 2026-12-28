<script lang="ts" module>
	// Simple 24×24 stroke icons drawn for Eidos.
	export const ICONS = {
		cog: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z',
		'chevron-left': 'M15 18l-6-6 6-6',
		'chevron-right': 'M9 18l6-6-6-6',
		'chevron-down': 'M6 9l6 6 6-6',
		upload: 'M12 16V4m0 0-4 4m4-4 4 4M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3',
		x: 'M6 6l12 12M18 6 6 18',
		trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3',
		sidebar: 'M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Z M9 5v14',
		document: 'M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z M14 3v5h5 M9 13h6M9 17h6',
		graph: 'M6 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z M18 9a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z M8 21a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z M18 20a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z M7.5 6.5l9 1M6.5 7l1.2 10M16.7 9l-7.4 9M18 9v7',
		grid: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
		edit: 'M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5Z',
		search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14Z M20 20l-4-4',
		pin: 'M9 4h6l-1 6 3 3H7l3-3-1-6Z M12 13v7',
		more: 'M5 12h.01M12 12h.01M19 12h.01',
		copy: 'M9 9h10v11H9z M5 15H4V4h11v1',
		refresh: 'M20 11a8 8 0 0 0-14.9-3M4 4v4h4 M4 13a8 8 0 0 0 14.9 3M20 20v-4h-4',
		stop: 'M7 7h10v10H7z',
		send: 'M12 19V5m0 0-6 6m6-6 6 6',
		check: 'M5 12l5 5L20 7',
		sun: 'M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10Z M12 1v2M12 21v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M1 12h2M21 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4',
		moon: 'M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z',
		monitor: 'M3 4h18v12H3z M8 20h8M12 16v4',
		external: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5',
		chat: 'M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12Z',
		page: 'M5 3h14v18H5z M8 7h8M8 11h8M8 15h5',
		archive: 'M3 4h18v4H3z M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8 M10 12h4',
		share: 'M12 15V3 M7 8l5-5 5 5 M5 14v5a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-5',
		plus: 'M12 5v14M5 12h14',
		paperclip: 'M21 11.5 12.6 20a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4L15.6 7.4',
		folder: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z',
		'folder-plus': 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z M12 11v5M9.5 13.5h5',
		'folder-move': 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z M9 13.5h6m-2.5-2.5 2.5 2.5-2.5 2.5',
		library: 'M4 4h4v16H4z M10 4h4v16h-4z M15.5 5.2l3.9-1 3.6 15.5-3.9 1z',
		activity: 'M3 12h4l3-8 4 16 3-8h4',
		shield: 'M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6l8-3Z M9 12l2 2 4-4',
		lock: 'M6 11h12v9H6z M8.5 11V8a3.5 3.5 0 0 1 7 0v3',
		pause: 'M8 5v14M16 5v14',
		play: 'M7 5l12 7-12 7V5Z',
		square: 'M6 6h12v12H6z',
		image: 'M4 5h16v14H4z M4 16l4.5-4.5 3.5 3.5 2.5-2.5L20 18 M15.5 9.5a1 1 0 1 0 0-.1',
		sparkle: 'M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Z M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15Z',
		'check-circle': 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z M8 12.5l2.5 2.5L16 9.5',
		alert: 'M12 4 2.5 20h19L12 4Z M12 10v4.5M12 17.5v.01',
		'x-circle': 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z M9 9l6 6M15 9l-6 6',
		info: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z M12 11v5M12 8v.01',
		clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z M12 7v5l3 2',
		key: 'M14.5 13a4.5 4.5 0 1 0-4.2-2.9L3 17.4V21h3.6v-2.2h2.2v-2.2H11l2.6-2.7c.3.1.6.1.9.1Z M16 8.5v.01',
		eye: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z',
		sliders: 'M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0 M16 4v4M10 10v4M18 16v4',
		cpu: 'M7 7h10v10H7z M10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4',
		layers: 'M12 3l9 5-9 5-9-5 9-5Z M3 13l9 5 9-5',
		'arrow-right': 'M5 12h14m-5-5 5 5-5 5',
		'arrow-left': 'M19 12H5m5-5-5 5 5 5',
		'chevron-up': 'M6 15l6-6 6 6',
		filter: 'M4 5h16l-6 7.5V19l-4 1v-7.5L4 5Z',
		thumb: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
		list: 'M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01',
		gauge: 'M3.5 17a9 9 0 1 1 17 0 M12 13.5l4.5-4.5 M12 15a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3Z M6.5 11.5h.01M12 6.5h.01M17.5 11.5h.01',
		database: 'M12 8c4.4 0 8-1.3 8-3s-3.6-3-8-3-8 1.3-8 3 3.6 3 8 3Z M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5 M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3'
	} as const;
	export type IconName = keyof typeof ICONS;
</script>

<script lang="ts">
	let {
		name,
		class: className = 'size-4',
		strokeWidth = 1.6
	}: { name: IconName; class?: string; strokeWidth?: number } = $props();
</script>

<svg
	xmlns="http://www.w3.org/2000/svg"
	viewBox="0 0 24 24"
	fill="none"
	stroke="currentColor"
	stroke-width={strokeWidth}
	stroke-linecap="round"
	stroke-linejoin="round"
	aria-hidden="true"
	class={className}><path d={ICONS[name]} /></svg
>
