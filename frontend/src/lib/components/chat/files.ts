// Accepting files for the composer: allowed types and size, with a toast for the rest.
import { get } from 'svelte/store';
import { DEFAULT_ACCEPT } from '$lib/api';
import { eidosConfig } from '$lib/components/eidos/util';
import { toast } from '$lib/stores/toast';
import { extOf } from './types';

/** Spreadsheets: linked to the BOQ Copilot workbook with the same content (never processed as documents). */
export const SPREADSHEET_ACCEPT = ['.xlsx', '.xlsm'];
export const isSpreadsheet = (name: string) => SPREADSHEET_ACCEPT.includes(extOf(name));

/** spreadsheets: also accept .xlsx / .xlsm (chat only: they are linked to Copilot workbooks, not processed). */
export const acceptList = (spreadsheets = false) => {
	const c = get(eidosConfig);
	const docs = c?.upload?.accept?.length ? c.upload.accept : DEFAULT_ACCEPT;
	return spreadsheets ? [...docs, ...SPREADSHEET_ACCEPT] : docs;
};

/** Keep the PDFs and images the API accepts; report the others. */
export const filterFiles = (list: FileList | File[] | null | undefined, spreadsheets = false): File[] => {
	if (!list) return [];
	const accept = acceptList(spreadsheets);
	const maxMb = get(eidosConfig)?.upload?.max_mb ?? null;
	const ok: File[] = [];
	const rejected: string[] = [];
	const tooBig: string[] = [];
	for (const f of Array.from(list)) {
		if (!accept.includes(extOf(f.name))) rejected.push(f.name);
		else if (maxMb && f.size > maxMb * 1024 * 1024) tooBig.push(f.name);
		else ok.push(f);
	}
	if (rejected.length) toast.error(`Not supported: ${rejected.join(', ')}. ${spreadsheets ? 'Use PDF, images or processed BOQ workbooks (.xlsx).' : 'Use PDF or images.'}`);
	if (tooBig.length) toast.error(`Larger than ${maxMb} MB: ${tooBig.join(', ')}`);
	return ok;
};
