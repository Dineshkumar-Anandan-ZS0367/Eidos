// Markdown -> sanitised HTML for chat messages (marked + DOMPurify).
import DOMPurify from 'dompurify';
import { marked } from 'marked';

marked.setOptions({ gfm: true, breaks: false });

let hooked = false;
const hook = () => {
	if (hooked) return;
	hooked = true;
	// external links open in a new tab; in-app links (/eidos/page?…, /eidos/graph?…) stay in the app
	DOMPurify.addHook('afterSanitizeAttributes', (node) => {
		if (node.tagName === 'A') {
			const href = node.getAttribute('href') ?? '';
			if (/^https?:\/\//i.test(href) && !href.startsWith(location.origin)) {
				node.setAttribute('target', '_blank');
				node.setAttribute('rel', 'noopener noreferrer');
			}
		}
	});
};

export const renderMarkdown = (src: string): string => {
	hook();
	const html = marked.parse(src ?? '', { async: false }) as string;
	return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
};
