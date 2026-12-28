# Running Docling Serve on another (GPU) machine

Eidos sends Docling only small PDF slices of a document (about 20 pages per request) over HTTP and gets
DoclingDocument JSON back. Docling can therefore run on any machine Eidos can reach, usually one with a bigger
GPU. Nothing else changes: PostgreSQL, Qdrant, the pipeline and the UI stay on the Eidos machine.

```
Eidos machine                                  GPU machine
  pipeline (docling_extract, toc)  -- HTTP -->  docling-serve :5001  (X-Api-Key)
  PostgreSQL, Qdrant, UI                        models in volume docling_models
```

> The page slices of your documents travel to the GPU machine. Use a machine you control on a trusted
> network (LAN or VPN), keep the API key secret and allow only the Eidos machine through the firewall.

## 1. On the GPU machine

You need an NVIDIA driver >= 550.54 (`nvidia-smi`), `nvidia-container-toolkit` and Docker Compose v2.

```bash
# copy this folder (deploy/docling) to the GPU machine, then:
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # paste it as DOCLING_API_KEY in .env
# DOCLING_WORKERS: start with about one worker per 6-8 GB of GPU memory (24 GB -> 3-4)
docker compose up -d
docker compose logs -f            # wait for "Application startup complete"
curl -s localhost:5001/health     # {"status":"ok"}
```

Allow only the Eidos machine to connect (example for ufw; replace the address):

```bash
sudo ufw allow from <EIDOS_MACHINE_IP> to any port 5001 proto tcp
```

### Granite Docling v2 (VLM pipeline for drawing pages)

Eidos sends drawing and datasheet pages to the VLM pipeline preset `granite_docling_v2_500m`. The model is not in
the image: download it once, put the folder path in `.env` as `GRANITE_DOCLING_V2_DIR`, then run `docker compose up -d`.
The folder must contain `config.json` and `model.safetensors` (about 1.15 GB) directly.

```bash
uvx --from "huggingface_hub[cli]" hf download ibm-granite/granite-docling-v2-500m --local-dir /path/to/Docling-V2
```

### Optional: formula enrichment (LaTeX for equations)

The image does not include the `code_formula` model. Add it to the models volume once:

```bash
docker compose run --rm docling docling-tools models download \
  --output-dir /opt/app-root/src/.cache/docling/models code_formula
docker compose restart docling
```

Then, in Eidos Admin, go to Profiles → `generic` → `docling.formula_enrichment_doc_kinds` and enter the
document kinds that should use it, e.g. `[spec, specification, calc]`.

## 2. On the Eidos machine

Add to `Eidos/.env`:

```bash
EIDOS_DOCLING_URL=http://<GPU_MACHINE_IP>:5001
EIDOS_DOCLING_API_KEY=<the same DOCLING_API_KEY>
```

`EIDOS_DOCLING_URL` overrides the `docling` provider row in the database, so no database edit is needed. If you
remove the line, Eidos goes back to the local Docling.

```bash
make up              # starts PostgreSQL + Qdrant only (Docling is remote), waits for the remote /health
make docling-check   # reachability, version, API key and speed on synthetic pages (no client data)
make docling-check PARALLEL=4
```

Raise **Admin → Profiles → generic → concurrency.docling** to the GPU machine's `DOCLING_WORKERS`. That is how
many page slices Eidos sends at the same time. Keep raising it while pages/s in `make docling-check PARALLEL=N`
still improves.

To stop the local Docling container (frees this machine's GPU): `docker stop eidos-docling`.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `NOT reachable ... ConnectError` | Wrong IP/port, firewall, or container not up (`docker compose ps` on the GPU machine) |
| `HTTP 401/403 ... API key` | `EIDOS_DOCLING_API_KEY` missing or different from `DOCLING_API_KEY` |
| `docling HTTP 500 ... not found in artifacts_path` | An enrichment model is missing (see formula enrichment). Eidos retries that chunk once without enrichments |
| Timeouts on large scans | Raise `DOCLING_MAX_SYNC_WAIT` (server) and the `docling` provider `timeout_s` (Admin → Providers) |
| GPU out of memory | Lower `DOCLING_WORKERS` and Eidos `concurrency.docling` |
