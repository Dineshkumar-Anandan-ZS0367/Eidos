// Smooth streaming: text arrives in chunks; reveal it a few characters per frame so it flows like typing.
export type Typewriter = {
	push: (t: string) => void;
	/** Replace the target text (the final stored answer). */
	set: (t: string) => void;
	/** No more text will come; `onIdle` fires once everything is shown. */
	end: () => void;
	/** Show everything now. */
	flush: () => void;
};

export const createTypewriter = (apply: (s: string) => void, onIdle?: () => void): Typewriter => {
	let target = '';
	let shown = 0;
	let raf = 0;
	let ended = false;
	let idled = false;
	const idle = () => {
		if (ended && !idled) {
			idled = true;
			onIdle?.();
		}
	};
	const step = () => {
		raf = 0;
		if (shown < target.length) {
			const rest = target.length - shown;
			shown += Math.max(2, Math.ceil(rest / 10));
			apply(target.slice(0, Math.min(shown, target.length)));
		}
		if (shown < target.length) raf = requestAnimationFrame(step);
		else idle();
	};
	const kick = () => {
		if (typeof document !== 'undefined' && document.hidden) return flush();
		if (!raf) raf = requestAnimationFrame(step);
	};
	const flush = () => {
		if (raf) cancelAnimationFrame(raf);
		raf = 0;
		shown = target.length;
		apply(target);
		idle();
	};
	return {
		push: (t) => {
			target += t;
			kick();
		},
		set: (t) => {
			target = t;
			if (shown > t.length) shown = t.length;
			kick();
		},
		end: () => {
			ended = true;
			kick();
		},
		flush
	};
};
