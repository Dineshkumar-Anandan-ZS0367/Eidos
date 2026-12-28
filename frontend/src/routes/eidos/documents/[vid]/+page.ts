// Old route: the processing screen is now /library/[vid].
import { redirect } from '@sveltejs/kit';

export const load = ({ params }: { params: { vid: string } }) => {
	redirect(307, `/library/${encodeURIComponent(params.vid)}`);
};
