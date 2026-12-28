import { writable } from 'svelte/store';

/** Sidebar open (desktop: docked, mobile: overlay). */
export const showSidebar = writable(true);
/** True below the md breakpoint. */
export const mobile = writable(false);
/** The ⌘K "Search chats" dialog. */
export const searchOpen = writable(false);
/** The "New project" dialog. */
export const newProjectOpen = writable(false);
