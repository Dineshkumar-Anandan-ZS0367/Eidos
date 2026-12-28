import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

declare const process: { env: Record<string, string | undefined> }; // no @types/node needed

// Dev: the app runs on :5173 and calls the Eidos API through this proxy (same origin), so it works without
// any API URL setting. Override the target with EIDOS_API_PROXY=http://host:port.
const target = process.env.EIDOS_API_PROXY || 'http://localhost:8600';

export default defineConfig({
	plugins: [tailwindcss(), sveltekit()],
	server: {
		port: 5173,
		strictPort: false,
		proxy: {
			'/api': { target, changeOrigin: true }
		}
	},
	build: {
		chunkSizeWarningLimit: 1200
	}
});
