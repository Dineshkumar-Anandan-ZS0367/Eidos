// Old route: the document library is now /library.
import { redirect } from '@sveltejs/kit';

export const load = () => {
	redirect(307, '/library');
};
