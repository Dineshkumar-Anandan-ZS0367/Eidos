# Eidos frontend

A standalone single-page app: SvelteKit 2, Svelte 5, Tailwind 4 and `adapter-static`. Its only backend is the
**Eidos API** (`src/eidos/api`, port 8600). There is no login and no other server.

## Run

```bash
npm install
npm run dev      # http://localhost:5173. Vite proxies /api to http://localhost:8600 (EIDOS_API_PROXY overrides it)
npm run build    # static build in ./build; `make api` serves it at http://localhost:8600/
npm run check    # svelte-check (types and Svelte diagnostics)
```

## How it finds the API

The API base URL is the first of these that applies:

1. `localStorage['eidos.apiUrl']`, which you set in **Settings** (bottom of the sidebar) or with the gear icon on
   the Eidos screens.
2. The app's own origin, when the page is served on port 5173 (Vite dev, through the proxy) or 8600 (the API
   serves the build).
3. Otherwise `${location.protocol}//${location.hostname}:8600`.

All URLs and payload shapes live in `src/lib/api` (`index.ts` documents, jobs, pages, graph; `chat.ts` chats,
attachments and the SSE stream; `projects.ts`; `runs.ts`; `admin.ts`; `graph.ts` the classified graph). The
contracts are `docs/FRONTEND_CONTRACTS.md` and `docs/WORKSPACE_CONTRACTS.md`.

## Screens

| Route | Screen |
|---|---|
| `/` | New chat: centred composer ("+" uploads PDFs/images or attaches library documents; drag and drop; `/?scope=<vid>` preselects a document) |
| `/c/[id]` | A chat: smooth SSE streaming, Stop (Esc), Copy, Regenerate, Sources toggle, verification badge, "files still processing" notice, attachment chips with live run rings |
| `/p/[id]` | Project: editable name and icon, "New chat in …" composer, its chats, Files card (upload, link from library, run controls, frozen lock, unlink) and Instructions card |
| `/library`, `/library/[vid]` | All documents (table or grid) and the processing screen (run timeline, log, events, Pause / Resume / Kill / Re-run). `/eidos/documents/**` redirect here |
| `/runs` | Activity: every run, live every 2 s, with Pause / Resume / Kill |
| `/admin` | Models (Reasoning, Vision extraction, Cross-model confirmation, Docling; embeddings read-only) and Processing switches |
| `/eidos/graph`, `/eidos/page`, `/eidos/classic` | Knowledge graph, page viewer, classic Streamlit links |

Sidebar: New chat (⌘⇧O), Search chats (⌘K), Library; Projects (expand to chats; rename, delete); Chats by date
(pin, rename, move to project, delete); Activity with a live badge, Knowledge graph, Admin, Settings (theme, API URL).
⌘⇧S toggles the sidebar.

## Layout

```
src/
  app.html, app.css            theme tokens (base-* greys), dark mode via <html class="dark">, markdown styles
  lib/api/                     Eidos API client (the only place that knows URLs and shapes)
  lib/stores/                  chats, projects, runs (shared poller), models, confirm, theme, toast, ui
  lib/utils/markdown.ts        marked + DOMPurify
  lib/components/ui/           Icon, Spinner, ConfirmDialog, Toaster
  lib/components/layout/       Sidebar, ChatRow, ProjectRow, SearchDialog, NewProjectDialog, PageHeader, Settings
  lib/components/chat/         ChatView, Message, Composer, NewChatComposer, attachments, DropZone, LibraryPicker
  lib/components/{runs,projects,admin}/  run chips/controls/timeline, project cards, model cards
  lib/components/eidos/        documents, processing, page viewer, graph (graph/kg.ts ports kg.tidy_edges & co.)
  routes/                      /, /c/[id], /p/[id], /library/**, /runs, /admin, /eidos/**
```
