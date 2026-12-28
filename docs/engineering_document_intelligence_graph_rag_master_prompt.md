# Master Build Prompt: Engineering Document Intelligence + Graph RAG

## Role

Act as a senior AI architect, full-stack engineer, data architect, document-intelligence specialist, and UX designer. Build a production-minded, modular application for comprehensive engineering-document processing and future Graph RAG. Do not build a schematic-only extractor, a generic PDF-to-Markdown converter, or a demo that merely summarizes pages.

The application must ingest engineering PDFs and organize **all meaningful information** into a traceable, page-wise, region-wise, typed data model with evidence, bounding boxes, relationships, PostgreSQL persistence, and Qdrant indexing.

The system is intended to be useful across engineering disciplines and newly encountered domains. Do not hardcode domain assumptions, classification lists, extraction prompts, relationship prompts, normalization rules, or domain-specific workflows into application source code. Make them configurable and versioned in the database. Code may contain generic infrastructure, schema validation, orchestration, safety checks, and reusable processing primitives.

Implement the product in **two phases**, with Phase 1 usable and independently complete before Phase 2 is built.

---

# 1. Product Scope and Two-Phase Delivery

## Phase 1 — Engineering Document Intelligence

Deliver a working application to:

1. Upload, register and version documents.
2. Render individual PDF pages and preserve source assets.
3. Process the document through Docling Serve, deployed as a separate service.
4. Extract structure, text, tables, pictures, layout, reading order, and bounding boxes.
5. Classify pages and individual regions using configurable taxonomy and database-driven prompts.
6. Route relevant diagram regions to a configurable remote VLM endpoint.
7. Extract and normalize semantic information objects from all supported content types.
8. Extract candidate entities and relationships with provenance and confidence.
9. Resolve repeated entity references across pages and documents when evidence supports identity.
10. Store canonical information in PostgreSQL.
11. Store semantic and optional visual embeddings in Qdrant.
12. Preserve original document, page images, region crops, extraction artifacts and evidence in object/file storage.
13. Validate extraction and indexing completeness.
14. Provide an engineer-friendly document exploration UI with page overlays, organized information, entity relationships and evidence.
15. Provide domain configuration and prompt management UI for authorized administrators—not expose prompt internals to ordinary engineers.

Phase 1 is not merely extraction. It produces a structured, evidence-backed engineering knowledge dataset suitable for later Graph RAG.

## Phase 2 — Graph RAG

After Phase 1 has produced the structured knowledge layer, add:

1. Query intent and domain classification.
2. Query decomposition into structured, semantic, visual and graph subqueries.
3. Entity resolution from queries.
4. PostgreSQL structured retrieval.
5. Qdrant semantic and visual retrieval.
6. Graph traversal over entities and relationships.
7. Evidence aggregation, ranking and conflict detection.
8. Retrieval fusion.
9. Answer generation with evidence citations.
10. Page, region and crop-level source navigation.
11. Query history and optional feedback.
12. Configurable retrieval and reasoning workflows using framework adapters.

Framework integrations should be evaluated and implemented as adapters where useful, not allowed to dictate or replace the canonical data model.

---

# 2. Technology and Architecture Requirements

Use a modular, maintainable architecture. Choose stable, practical technology versions and document choices.

Suggested stack:

- Frontend: Next.js + TypeScript, responsive, modern engineering-oriented UI.
- Backend/API: Python, FastAPI.
- Processing workers: Python, independently scalable.
- Database: PostgreSQL.
- Vector store: Qdrant.
- Document conversion: Docling Serve, deployed independently and accessed over API.
- Remote VLM: configurable OpenAI-compatible API by default, with an adapter abstraction for other compatible providers.
- File/object storage: S3-compatible storage such as MinIO, or a pluggable filesystem/object-storage adapter.
- Orchestration/queue: use a durable job queue appropriate to deployment; define task boundaries and retry behavior.
- Deployment: Docker Compose for initial deployment; maintain service boundaries suitable for later Kubernetes deployment.
- Observability: structured logs, health checks, processing metrics, job status, error tracking and configurable telemetry.

Do not assume a graph database is necessary in Phase 1. Store the canonical graph in PostgreSQL using entity and relationship tables. A graph database can be added later as a projection/adapter if required.

## Service architecture

```mermaid
flowchart TD
    UI[Engineer UI] --> API[Application API]
    API --> DB[(PostgreSQL)]
    API --> Q[(Qdrant)]
    API --> OBJ[Object Storage]
    API --> QUEUE[Job Queue]
    QUEUE --> WORKERS[Processing Workers]
    WORKERS --> DOCLING[Docling Serve API]
    WORKERS --> VLM[Remote VLM API]
    WORKERS --> DB
    WORKERS --> Q
    WORKERS --> OBJ
    ADMIN[Configuration UI] --> API
    API --> PROMPTS[DB Prompt Registry]
    API --> CONFIG[DB Processing Config]
```

Deploy Docling Serve as its own container/service. Do not import Docling internals into the application backend as the primary conversion interface. The application should call Docling Serve API and persist its raw response/artifacts.

---

# 3. Engineer-Centric UX Requirements

Design the UI for mechanical, electrical, process, civil, structural, instrumentation, construction and other engineers. Engineers should not need to understand the AI pipeline, prompts, embedding models, tokens or worker internals to use the product.

Use a clean, dark or neutral professional engineering workspace. Avoid a traditional cluttered admin dashboard and oversized sidebars. Keep navigation simple and task-oriented.

## Main application areas

### A. Documents

- Document library.
- Upload and drag/drop.
- Document metadata and revision.
- Processing status in user-friendly language.
- Processing completeness indicator.
- Search and filters.
- Document thumbnail/cover.
- Page count and extracted information counts.
- Retry or reprocess actions for authorized users.
- Duplicate/version handling.

### B. Document workspace

Provide a split view:

- Main panel: page viewer with zoom, pan, rotation and page navigation.
- Overlay layer: bounding boxes for regions and extracted objects.
- Side panel: selected page's organized information.
- Tab/sections: Overview, Information, Tables, Diagrams, Entities, Relationships, Evidence, References.
- Selecting an information object highlights its bounding box.
- Selecting a bounding box opens the corresponding information.
- Clicking evidence navigates to the source page and region.
- Page and region thumbnails.
- Filter information by type.
- Page-level summary and classification.
- Display extraction confidence and review status in understandable terms, without exposing internal model prompts.
- Allow an engineer to flag, confirm, reject or annotate extracted objects and relationship candidates.
- Track human corrections separately from original model extraction.

### C. Document knowledge explorer

- Navigate Document → Page → Region → Information Object → Entity → Relationship.
- Visualize local graph neighborhoods, not an overwhelming full-document graph by default.
- Show entity occurrences across pages/documents.
- Show relationship provenance and evidence.
- Graph nodes should be selectable and lead to source evidence.
- Provide type, discipline, document and page filters.
- Support expandable/collapsible subgraphs.
- Use clear edge labels.

### D. Tables and calculation explorer

- Render extracted tables with structured headers.
- Show rows and cells with source locations where available.
- Show units, footnotes and associated entities.
- Show formula/calculation objects and associated inputs/outputs.
- Provide source-page navigation and bounding-box highlighting.

### E. Configuration/Admin workspace

Restrict to authorized administrators or system configuration roles.

- Provider configuration.
- Docling Serve URL and service status.
- Remote VLM endpoint URL.
- Model name.
- API credential secret reference.
- API compatibility settings.
- Timeout, retry and concurrency limits.
- Embedding provider/model configuration.
- Qdrant collection configuration.
- Prompt registry and prompt versioning.
- Domain taxonomy.
- Object-type taxonomy.
- Relationship-type taxonomy.
- Extraction schemas and versioning.
- Processing profiles.
- Page/region routing rules.
- Validation rules.
- Reprocessing controls.
- Configuration audit history.

Never display secrets in plaintext after they are stored. Store secrets using environment/secret management and retain only references in database configuration.

## UI processing status

Use engineering-friendly labels:

- Queued
- Preparing pages
- Reading document structure
- Organizing page information
- Analyzing diagrams
- Connecting engineering information
- Preparing search index
- Quality checks
- Ready to explore
- Needs review
- Failed (with a useful, actionable message)

Do not expose token counts, internal prompt text, raw model responses or worker implementation details in the standard engineer UI. Those can be available in a restricted diagnostic view for administrators.

---

# 4. Document Processing Pipeline — Phase 1

```mermaid
flowchart TD
    A[Upload PDF] --> B[Register Document and Version]
    B --> C[Store Original and Calculate Hash]
    C --> D[Create Page Manifest]
    D --> E[Render Page Images]
    E --> F[Call Docling Serve]
    F --> G[Persist Raw Docling Artifacts]
    G --> H[Create Page and Layout Records]
    H --> I[Page Classification]
    I --> J[Region Detection and Classification]
    J --> K{Region Processing Route}
    K -->|Text / Headings| L[Normalize and Classify Text]
    K -->|Table| M[Extract and Normalize Table]
    K -->|Formula / Calculation| N[Extract Formula and Calculation Structure]
    K -->|Notes / Warning| O[Extract and Classify Annotation]
    K -->|Legend| P[Extract Legend and Definitions]
    K -->|Complex Diagram| Q[Remote VLM Diagram Extraction]
    K -->|Mixed| R[Hybrid Docling + VLM]
    L --> S[Canonical Information Objects]
    M --> S
    N --> S
    O --> S
    P --> S
    Q --> S
    R --> S
    S --> T[Entity Candidates]
    T --> U[Relationship Candidates]
    U --> V[Entity Resolution]
    V --> W[Evidence and Provenance]
    W --> X[PostgreSQL Persistence]
    W --> Y[Embedding Generation]
    Y --> Z[Qdrant Indexing]
    X --> AA[Validation]
    Z --> AA
    AA --> AB[Document Ready / Review]
```

## Processing design principles

- Page is a container, not a semantic chunk.
- Region is a spatial container, not necessarily a semantic object.
- One region can produce multiple information objects.
- One information object may span multiple regions/pages if supported, but preserve source evidence for every span.
- Preserve raw extraction results and derived normalized results separately.
- Never discard source text, source coordinates or original images.
- Do not make unsupported inferences look verified.
- Keep extraction confidence, verification status and evidence completeness separate.
- Make every processing stage independently retryable.
- Reprocessing must be versioned and idempotent where possible.
- Persist all model/provider/configuration versions used for each extraction run.

---

# 5. Docling Serve Integration

Treat Docling as a separately deployed service.

Deployment should provide:

- API endpoint configuration.
- Service health check.
- Conversion API adapter.
- Request/response validation.
- Timeout and retry configuration.
- Concurrency controls.
- Raw response persistence.
- Docling version and configuration capture.
- Error handling and reprocessing.

Use Docling to extract, where available:

- Text.
- OCR.
- Reading order.
- Headings and hierarchy.
- Paragraphs.
- Tables and structure.
- Pictures.
- Captions.
- Layout elements.
- Bounding boxes.
- Page information.
- Document structure.

Use Docling's picture-description API integration capability where appropriate, but do not rely on a generic picture description to extract engineering connectivity/topology. Route complex diagram regions to the configured VLM extraction contract.

Reference:

- Picture description API: https://docling-project.github.io/docling/_generated/examples/pictures_description_api/
- Docling Serve: https://github.com/docling-project/docling-serve

## Docling adapter contract

Implement an adapter so the application is not coupled to a specific API implementation. The adapter should:

- Accept a document or processing input.
- Return validated structured document output.
- Map source elements to page/region records.
- Preserve source references and original bounding boxes.
- Persist raw response artifacts.
- Report conversion errors.
- Expose health/status.

---

# 6. Remote VLM Configuration and Diagram Processing

The administrator must be able to configure:

- Provider/adapter type.
- Base URL or endpoint.
- Model name.
- API key secret reference.
- API protocol/compatibility.
- Timeout.
- Maximum concurrency.
- Retry policy.
- Optional model parameters.
- Structured-output mode, if supported.
- Processing profile.

The user will supply the remote VLM URL and model name. Support OpenAI-compatible chat-completions interfaces through a provider adapter. Do not hardcode a particular vendor/model.

## Diagram extraction strategy

Do not blindly send every page to the VLM.

1. Use Docling layout/picture detection and page classification.
2. Identify relevant diagram regions.
3. Generate region crops at suitable resolution.
4. Preserve crop/page coordinate mapping.
5. Route regions based on configurable taxonomy and rules.
6. Send the crop with a database-managed prompt and structured output contract.
7. Validate the response against schema.
8. If the result fails validation, retry using configurable retry/recovery strategy.
9. Persist raw response, validated output, model/version and evidence.
10. Extract components, tags, attributes, connections, signal/flow relations, annotations and uncertainties where the model can support them.
11. Generate diagram summaries as supplemental retrieval representations—not as a replacement for structured extraction.
12. Store relationships as candidates with confidence and verification status.

## Coordinate handling

Maintain:

- Original page dimensions.
- Docling coordinates.
- Page-render coordinates.
- Region crop coordinates.
- Crop-to-page transformation.
- Normalized page coordinates.

Define one canonical coordinate convention for the UI and API, such as normalized top-left origin:

`x0, y0, x1, y1` in the range 0–1.

Preserve source coordinates and transformation metadata. Do not discard the source coordinate system.

---

# 7. Classification and Canonical Information Taxonomy

The taxonomy must be stored in the database and editable/versioned. Use a generic extensible taxonomy with discipline/domain labels and configurable subtypes.

Examples of information object types (not a closed list):

- document_metadata
- heading
- section
- subsection
- paragraph
- text_block
- table
- table_row
- table_cell
- figure
- diagram
- diagram_subregion
- schematic
- pid
- electrical_circuit
- wiring_diagram
- layout
- assembly_drawing
- equipment
- component
- instrument
- valve
- connector
- terminal
- pipeline
- circuit
- connection
- signal
- flow
- dimension
- specification
- requirement
- material
- bom_item
- note
- warning
- caution
- instruction
- legend
- legend_entry
- abbreviation
- formula
- equation
- calculation
- calculation_input
- calculation_output
- computational_table
- standard_reference
- document_reference
- revision
- spatial_relation
- callout
- title_block
- index
- toc_entry

New domain and type definitions must be possible without modifying application code.

---

# 8. Canonical PostgreSQL Data Model

PostgreSQL is the authoritative source of truth. Qdrant is a retrieval index. Object storage contains binary assets and large extraction artifacts.

Use UUID identifiers, timestamps, JSONB for extensible type-specific attributes, normalized relationships where useful, foreign keys, constraints and indexes. Provide migrations and seed configuration.

## Core hierarchy

```mermaid
erDiagram
    DOCUMENT ||--o{ DOCUMENT_VERSION : versions
    DOCUMENT_VERSION ||--o{ PAGE : contains
    PAGE ||--o{ REGION : contains
    REGION ||--o{ INFORMATION_OBJECT : yields
    INFORMATION_OBJECT ||--o{ OBJECT_ENTITY : links
    ENTITY ||--o{ OBJECT_ENTITY : associated
    ENTITY ||--o{ RELATIONSHIP : participates
    RELATIONSHIP ||--o{ RELATIONSHIP_EVIDENCE : supported
    INFORMATION_OBJECT ||--o{ OBJECT_EVIDENCE : supported
    PAGE ||--o{ PAGE_ASSET : assets
    REGION ||--o{ REGION_ASSET : assets
    INFORMATION_OBJECT ||--o{ VECTOR_INDEX_REFERENCE : indexed
```

## Tables and key fields

### documents

- id UUID primary key
- filename
- title
- document_type
- checksum_sha256
- storage_uri
- mime_type
- size_bytes
- total_pages
- metadata JSONB
- status
- created_at
- updated_at

### document_versions

- id
- document_id FK
- version_label
- revision
- checksum
- source_uri
- metadata JSONB
- created_at

### pages

- id
- document_version_id FK
- document_id FK
- page_number
- pdf_page_index
- width
- height
- dpi
- rotation
- image_uri
- page_classifications JSONB or normalized classification table
- classification_confidence
- processing_status
- docling_reference
- metadata JSONB
- unique(document_version_id, page_number)

### page_assets

- id
- page_id FK
- asset_type
- storage_uri
- mime_type
- width
- height
- dpi
- transformation_metadata JSONB
- created_at

### regions

- id
- page_id FK
- parent_region_id nullable FK
- region_type
- region_subtype
- discipline
- bbox_source JSONB
- bbox_normalized JSONB
- coordinate_system
- crop_uri
- detector
- confidence
- metadata JSONB
- created_at

### region_assets

- id
- region_id FK
- asset_type
- storage_uri
- transformation_metadata JSONB

### information_objects

- id
- document_id FK
- document_version_id FK
- page_id FK
- region_id nullable FK
- parent_object_id nullable FK
- object_type
- object_subtype
- discipline
- title
- content_text
- normalized_text
- structured_content JSONB
- bbox_source JSONB
- bbox_normalized JSONB
- source_ref
- extraction_method
- extraction_run_id
- confidence
- verification_status
- metadata JSONB
- created_at
- updated_at

### entities

- id
- entity_type
- entity_subtype
- canonical_name
- canonical_identifier
- discipline
- description
- attributes JSONB
- resolution_status
- metadata JSONB
- created_at
- updated_at

### object_entities

- id
- information_object_id FK
- entity_id FK
- association_type
- confidence
- evidence_id nullable
- created_at

### relationships

- id
- source_entity_id FK
- target_entity_id FK
- relationship_type
- relationship_direction
- attributes JSONB
- source_information_object_id nullable FK
- document_id FK
- document_version_id FK
- page_id FK
- region_id nullable FK
- extraction_run_id
- confidence
- verification_status
- created_at

### object_evidence

- id
- information_object_id FK
- document_id FK
- document_version_id FK
- page_id FK
- region_id nullable FK
- evidence_type
- bbox_source JSONB
- bbox_normalized JSONB
- source_text
- source_asset_uri
- source_crop_uri
- extraction_method
- confidence
- metadata JSONB
- created_at

### relationship_evidence

- id
- relationship_id FK
- page_id FK
- region_id nullable FK
- evidence_type
- bbox_source JSONB
- bbox_normalized JSONB
- source_asset_uri
- source_crop_uri
- source_text
- confidence
- metadata JSONB

### tables

- id
- information_object_id FK
- page_id FK
- region_id FK
- title
- header_structure JSONB
- table_summary
- metadata JSONB

### table_rows

- id
- table_id FK
- row_index
- row_type
- row_data JSONB
- source_bbox JSONB
- normalized_bbox JSONB
- metadata JSONB

### table_cells

- id
- table_row_id FK
- table_id FK
- row_index
- column_index
- header_path JSONB
- value_raw
- value_normalized
- unit
- cell_type
- bbox_source JSONB
- bbox_normalized JSONB
- metadata JSONB

### formulas

- id
- information_object_id FK
- formula_text
- normalized_formula
- variables JSONB
- units JSONB
- metadata JSONB

### calculations

- id
- information_object_id FK
- calculation_type
- inputs JSONB
- formula_refs JSONB
- outputs JSONB
- assumptions JSONB
- constraints JSONB
- metadata JSONB

### document_references

- id
- source_information_object_id FK
- referenced_identifier
- referenced_document_id nullable FK
- reference_type
- resolution_status
- resolution_candidates JSONB
- evidence_id nullable
- metadata JSONB

### entity_resolution

- id
- candidate_entity_id FK
- canonical_entity_id FK
- resolution_method
- confidence
- verification_status
- evidence JSONB
- created_at

### extraction_runs

- id
- document_id FK
- document_version_id FK
- page_id nullable FK
- region_id nullable FK
- stage
- provider
- model_name
- model_version
- configuration_snapshot JSONB
- prompt_version_id nullable FK
- raw_output_uri
- validated_output_uri
- status
- error_details JSONB
- started_at
- completed_at

### processing_jobs

- id
- document_id FK
- document_version_id FK
- page_id nullable FK
- region_id nullable FK
- stage
- status
- attempt_count
- priority
- input_reference JSONB
- output_reference JSONB
- error_details JSONB
- started_at
- completed_at
- created_at

### vector_index_references

- id
- information_object_id FK
- entity_id nullable FK
- qdrant_collection
- qdrant_point_id
- vector_type
- model_name
- model_version
- payload_version
- indexing_status
- indexed_at

## Relationship ontology examples

Configure these in the database; do not hardcode a fixed closed ontology:

- CONTAINS
- HAS_REGION
- HAS_INFORMATION
- PART_OF
- CONNECTED_TO
- CONNECTS
- FEEDS
- DISCHARGES_TO
- SIGNALS_TO
- CONTROLLED_BY
- MONITORED_BY
- HAS_PARAMETER
- HAS_VALUE
- HAS_UNIT
- HAS_SPECIFICATION
- SUBJECT_TO
- DEFINED_BY
- REFERENCES
- DERIVED_FROM
- APPLIES_TO
- SUPERSEDES
- LOCATED_IN
- HAS_DIMENSION
- HAS_REQUIREMENT
- EVIDENCED_BY
- ASSOCIATED_WITH

Relationships must be directional where the semantics require it. Preserve confidence, provenance, extraction method, evidence and verification status for each relationship.

---

# 9. Qdrant Data Model and Indexing

Qdrant stores vector representations and retrieval payloads. PostgreSQL remains authoritative for structured content and graph records.

## Collection strategy

Start with a collection or collections based on vector compatibility and operational requirements, not a collection per object type.

Suggested logical collections:

- `engineering_text_objects`: semantic text representations.
- `engineering_visual_objects`: optional visual embeddings for page/region/diagram/component crops.

If multiple embedding types have compatible requirements, named vectors may be used within a collection. Separate collections where model dimensions, modalities, distance functions or lifecycle needs require it.

Do not duplicate the complete canonical database into Qdrant payloads. Include payload fields necessary for filtering, provenance and index navigation.

## Qdrant payload schema

Example payload:

```json
{
  "document_id": "uuid",
  "document_version_id": "uuid",
  "page_id": "uuid",
  "page_number": 12,
  "region_id": "uuid",
  "information_object_id": "uuid",
  "entity_id": "uuid-or-null",
  "object_type": "diagram_component",
  "object_subtype": "valve",
  "discipline": "process",
  "section_id": "uuid-or-null",
  "source_type": "text-or-visual-or-structured",
  "content_text": "Normalized searchable representation",
  "bbox_normalized": {
    "x0": 0.1,
    "y0": 0.2,
    "x1": 0.4,
    "y1": 0.5
  },
  "source_asset_uri": "storage-uri",
  "crop_uri": "storage-uri-or-null",
  "extraction_method": "docling-or-vlm-or-hybrid",
  "confidence": 0.87,
  "verification_status": "unverified",
  "model_name": "model",
  "embedding_model": "embedding-model",
  "payload_version": 1
}
```

## Embedding representations

Create configurable text representations for:

- Document summaries.
- Page summaries.
- Sections.
- Paragraphs.
- Notes.
- Warnings.
- Requirements.
- Specifications.
- Table summaries.
- Table rows.
- Formula descriptions.
- Calculation summaries.
- Legend entries.
- Diagram summaries.
- Component descriptions.
- Entity summaries.
- Relationship descriptions.

Visual embeddings may be generated for:

- Diagram crops.
- Schematic subregions.
- Component crops.
- Selected table/image crops.
- Page images for visual discovery, if supported and useful.

Not every cell needs its own embedding. Retain cells in PostgreSQL and embed table summaries and useful row representations. Exact tag IDs, values, units and identifiers should also be retrievable through structured search and database indexes.

## Payload indexes

Create Qdrant payload indexes for common filter fields:

- document_id
- document_version_id
- page_number
- page_id
- region_id
- information_object_id
- entity_id
- object_type
- object_subtype
- discipline
- section_id
- extraction_method
- verification_status

Design indexing and payload configuration as migrations/configuration.

---

# 10. Database-Driven Prompt Management — No Hardcoded Prompts

**Do not embed domain-specific prompts in application source code.**

Create a prompt registry in PostgreSQL. The backend loads the active prompt/version by prompt key, stage, processing profile, domain and configuration. The application code may have generic fallback/error behavior but must not contain the actual extraction prompt templates.

## Prompt registry data model

### prompt_templates

- id UUID
- prompt_key
- name
- purpose
- stage
- domain nullable
- object_type nullable
- version
- system_prompt
- user_prompt_template
- output_schema JSONB
- input_variables JSONB
- status (draft, active, retired)
- created_by
- created_at
- updated_at

### prompt_assignments

- id
- prompt_key
- domain nullable
- object_type nullable
- processing_profile_id nullable
- prompt_template_id FK
- priority
- active
- effective_from
- effective_to

### prompt_execution_records

- id
- extraction_run_id FK
- prompt_template_id FK
- prompt_version
- input_variables_snapshot JSONB
- rendered_prompt_hash
- created_at

Prompts should be versioned, testable, auditable and editable through the admin UI. Prompt edits must not silently affect completed processing runs.

## Prompt stages to manage

- Document metadata extraction.
- Page classification.
- Region classification.
- Region routing.
- Table normalization.
- Table summary.
- Note/warning classification.
- Legend extraction.
- Formula extraction.
- Calculation interpretation.
- Diagram classification.
- Diagram component extraction.
- Diagram relationship extraction.
- Diagram summary.
- Entity normalization.
- Entity resolution.
- Relationship normalization.
- Evidence validation.
- Extraction quality checks.
- Phase 2 query intent classification.
- Query decomposition.
- Retrieval planning.
- Answer synthesis.
- Citation/evidence validation.

Use schema-constrained outputs wherever supported. Prompts must request explicit uncertainty rather than inventing information.

## Prompt behavior requirements

- Use the configured domain/object-type taxonomy as input.
- Preserve original text where relevant.
- Return structured data conforming to the registered schema.
- Include evidence coordinates or region references when applicable.
- Distinguish observed facts from inferred candidates.
- Return confidence per claim/object/relationship, not just a global confidence.
- Include ambiguity/uncertainty.
- Do not claim a relationship unless evidence supports it.
- Avoid filling missing engineering values from general knowledge.
- Keep original units and normalized units separate.
- Never silently modify source content.

---

# 11. Processing Profiles and Configuration in Database

Create database-driven processing profiles.

A profile should define:

- Profile name.
- Domain or discipline.
- Page classification rules.
- Region classification rules.
- Routing rules.
- Enabled extraction stages.
- Prompt assignments.
- VLM usage rules.
- DPI/rendering policy.
- Diagram crop strategy.
- Table extraction configuration.
- OCR configuration.
- Embedding configuration.
- Qdrant collection mapping.
- Validation rules.
- Concurrency settings.
- Retry configuration.
- Thresholds for review.
- Version.
- Active status.

A generic profile should be provided as a default. Users/admins should be able to create profiles for new domains without changing source code.

Use a rule/configuration mechanism that is expressive but safe. Avoid arbitrary code execution in database configuration.

---

# 12. Entity Resolution and Relationship Construction

## Entity resolution

Entities may occur across:

- Multiple regions on the same page.
- Multiple pages in the same document.
- Different revisions of the same document.
- Different documents.
- Different terminology or abbreviations.

Resolution should use configurable evidence such as:

- Canonical identifiers/tag numbers.
- Entity type.
- Discipline.
- Document context.
- Drawing references.
- Attribute similarity.
- Text similarity.
- Visual similarity where supported.
- Relationships.
- Revision/version context.

Do not automatically merge ambiguous candidates. Keep candidates and resolution status, and allow human review.

## Relationship construction

Relationships may be derived from:

- Explicit text.
- Table association.
- Diagram connectivity.
- Spatial association.
- References.
- Formula and calculation structure.
- Entity attributes.
- Cross-document references.

Relationships should include:

- Source entity.
- Target entity.
- Relationship type.
- Direction.
- Evidence.
- Source page/region.
- Confidence.
- Extraction method.
- Verification status.
- Extraction run.
- Attributes.

Avoid treating mere proximity as proof of connectivity. For visual connections, preserve relationship evidence and uncertainty.

---

# 13. Evidence, Provenance and Quality

Every meaningful extracted fact/object and every relationship must have provenance.

Evidence may include:

- Document ID and version.
- Page ID and number.
- Region ID.
- Information object ID.
- Original page image.
- Crop image.
- Bounding box.
- Source text.
- Extraction method.
- Model and prompt version.
- Confidence.
- Verification status.

## Confidence and verification are separate

Use fields such as:

- `confidence`: model/extractor confidence, where available.
- `verification_status`: unverified, accepted, rejected, corrected, needs_review.
- `evidence_completeness`: complete, partial, missing.
- `resolution_status`: unresolved, candidate, resolved, ambiguous.

Do not present model confidence as a calibrated probability unless it has been calibrated.

## Quality validation

Validate:

- Every page has a page record and page asset.
- Every region belongs to a page.
- Every object belongs to a document/page and optionally a region.
- Bounding boxes are valid and map to the page.
- Source evidence is preserved.
- Table rows/cells are structurally consistent.
- Entity links are valid.
- Relationships have provenance.
- Vector records link to canonical objects.
- Index references are valid.
- Extraction outputs pass schema validation.
- Missing or failed stages are clearly reported.
- Document processing coverage can be measured.

Provide document-level processing and quality summaries.

---

# 14. Phase 1 UI Flow

```mermaid
flowchart TD
    A[Engineer opens Documents] --> B[Upload PDF]
    B --> C[Document Overview]
    C --> D[Processing Status]
    D --> E[Document Workspace]
    E --> F[Page Viewer]
    F --> G[Bounding Box Overlay]
    G --> H[Select Information Object]
    H --> I[Information Details]
    I --> J[Evidence and Source Crop]
    I --> K[Linked Entities]
    K --> L[Relationship Explorer]
    L --> M[Other Page / Document Occurrence]
```

## Page viewer interaction

- Render the page at high resolution with zoom/pan.
- Overlay detected regions.
- Provide selectable object-level bounding boxes.
- Distinguish region boxes and semantic-object boxes.
- Avoid visual clutter with toggles and filters.
- Highlight selected object.
- Synchronize viewer selection and information panel.
- Preserve coordinates when zooming or resizing.

## Information details

Show:

- Object type and subtype.
- Discipline.
- Extracted text/description.
- Structured attributes.
- Units.
- Linked entities.
- Relationships.
- Evidence.
- Source page.
- Bounding box.
- Extraction/verification status.
- Human correction controls.

## Graph visualization

Do not render every graph node on a large document by default. Use a local neighborhood graph and filters:

- Selected entity.
- Depth.
- Relationship types.
- Document/page scope.
- Discipline.
- Verification status.

Use graph layout appropriate to the UI and ensure nodes can be traced to evidence.

---

# 15. Phase 2 — Graph RAG Architecture

Phase 2 should use Phase 1's canonical model and indexes. Do not create a second independent extraction database.

```mermaid
flowchart TD
    Q[Engineer Query] --> I[Intent and Domain Classification]
    I --> D[Query Decomposition]
    D --> S[Structured Query]
    D --> V[Semantic Query]
    D --> G[Graph Query]
    D --> VIS[Visual Query]
    S --> PG[PostgreSQL Retrieval]
    V --> QD[Qdrant Retrieval]
    G --> PG
    VIS --> QD
    PG --> F[Fusion and Ranking]
    QD --> F
    F --> E[Evidence Aggregation]
    E --> C[Conflict and Completeness Checks]
    C --> A[Answer Generation]
    A --> EV[Evidence/Citations]
    EV --> UI[Answer UI with Page/Region Navigation]
```

## Query decomposition

Prompts and decomposition configuration must be database-managed.

The decomposition engine should generate subqueries as appropriate:

- Exact identifier query.
- Structured parameter/value query.
- Semantic text query.
- Table query.
- Visual query.
- Entity query.
- Graph traversal query.
- Cross-document reference query.
- Requirement/compliance query.

Not every question needs all query types. Use intent and configured retrieval planning.

## Retrieval fusion

Use a configurable combination of:

- PostgreSQL exact/structured retrieval.
- Qdrant semantic text retrieval.
- Qdrant visual retrieval, when enabled.
- Entity identifier retrieval.
- Graph traversal.
- Table and calculation structured retrieval.
- Document-reference retrieval.

Rank and fuse results with configurable weights and evidence-quality signals. Keep original retrieval evidence and rank scores for diagnostics.

## Graph traversal

Traversal should be bounded and query-specific. Avoid unrestricted graph expansion. Configure:

- Allowed relationship types.
- Maximum depth.
- Direction.
- Document scope.
- Entity types.
- Page/section scope.
- Verification filters.
- Ranking strategy.

## Answer generation

The answer should:

- Ground claims in retrieved evidence.
- Distinguish source facts from synthesis.
- Cite document, page, region and information object.
- Link to the source page and bounding box.
- Highlight contradictions.
- State when evidence is incomplete.
- Avoid fabricating unsupported engineering values.
- Provide traceable evidence for each important claim.

---

# 16. Framework Integration Strategy

Evaluate the following in Phase 2:

- OpenRAG: https://github.com/linagora/openrag
- RAG-Anything: https://github.com/hkuds/rag-anything
- Weknora: https://github.com/tencent/weknora
- Sematica-AGI: verify repository, capabilities, licensing, maturity and compatibility before implementation.

Do not force the Phase 1 canonical data model to conform to any of these frameworks.

Build a framework adapter layer:

```mermaid
flowchart TD
    A[Canonical Engineering Knowledge] --> B[Graph RAG Adapter Interface]
    B --> C[OpenRAG Adapter]
    B --> D[RAG-Anything Adapter]
    B --> E[Weknora Adapter]
    B --> F[Other Adapter]
    C --> G[Query/Reasoning Layer]
    D --> G
    E --> G
    F --> G
```

Compare frameworks against:

- Existing structured data support.
- Graph integration.
- Multimodal retrieval.
- Query decomposition.
- Custom retrieval support.
- PostgreSQL compatibility.
- Qdrant compatibility.
- Evidence and citation handling.
- Custom tool support.
- Extensibility.
- Operational maturity.
- License.
- Deployment/on-prem support.

Do not assume a framework must own indexing or storage. The application may use its own retrieval pipeline and selectively adopt framework components.

---

# 17. Processing State, Retry and Versioning

Use durable state management.

Suggested document/page/region processing stages:

- registered
- queued
- rendered
- docling_processed
- classified
- regions_detected
- regions_processed
- objects_normalized
- entities_extracted
- relationships_extracted
- entities_resolved
- evidence_persisted
- embeddings_generated
- indexed
- validated
- completed
- needs_review
- failed

Stages may be split further. Persist state transitions and stage results.

## Retry behavior

- Retry transient API errors with configured exponential backoff.
- Avoid retrying permanent validation errors endlessly.
- Record failure details.
- Allow retry at document, page, region or stage level.
- Keep previously valid outputs if a later stage fails.
- Use extraction-run versioning.
- Avoid duplicate vector points on retries.
- Provide idempotent upsert behavior.

---

# 18. Security, Permissions and Operational Requirements

- Authentication and role-based authorization.
- Engineer, reviewer and administrator roles.
- Document-level access control where required.
- Secure remote API credential management.
- Secrets not stored in plaintext.
- Audit trail for configuration and human corrections.
- Input file validation.
- API rate/concurrency controls.
- Service health monitoring.
- Structured logs.
- Database migrations.
- Backup and restore guidance.
- Qdrant and PostgreSQL backup strategy.
- Error messages suitable for engineers.
- Safe handling of untrusted extracted text and document content.
- Do not allow extracted document content to modify prompts, application settings or execution behavior.
- Avoid arbitrary code execution from document content or database configuration.

---

# 19. API Design

Create well-structured API endpoints, for example:

## Documents

- `POST /api/documents`
- `GET /api/documents`
- `GET /api/documents/{document_id}`
- `GET /api/documents/{document_id}/status`
- `POST /api/documents/{document_id}/process`
- `POST /api/documents/{document_id}/reprocess`
- `GET /api/documents/{document_id}/pages`

## Pages

- `GET /api/pages/{page_id}`
- `GET /api/pages/{page_id}/regions`
- `GET /api/pages/{page_id}/information`

## Regions

- `GET /api/regions/{region_id}`
- `GET /api/regions/{region_id}/objects`
- `POST /api/regions/{region_id}/reprocess`

## Information objects

- `GET /api/information-objects/{object_id}`
- `GET /api/information-objects/{object_id}/evidence`
- `GET /api/information-objects/{object_id}/relationships`
- `POST /api/information-objects/{object_id}/review`

## Entities and graph

- `GET /api/entities/{entity_id}`
- `GET /api/entities/{entity_id}/occurrences`
- `GET /api/entities/{entity_id}/relationships`
- `GET /api/graph/neighborhood`

## Tables

- `GET /api/tables/{table_id}`
- `GET /api/tables/{table_id}/rows`

## Search (Phase 2)

- `POST /api/search`
- `POST /api/query`
- `GET /api/query-history`

## Configuration (admin)

- `GET/POST/PUT /api/config/providers`
- `GET/POST/PUT /api/config/processing-profiles`
- `GET/POST/PUT /api/config/taxonomies`
- `GET/POST/PUT /api/config/prompts`
- `GET/POST/PUT /api/config/prompt-assignments`
- `GET /api/config/health`

Define proper request/response schemas, pagination, error handling and API documentation.

---

# 20. Initial Benchmark and Acceptance Criteria

Use an engineering PDF sample of approximately 50 pages initially. Do not assume that success means simply producing a Markdown file.

Produce:

- Document manifest.
- Page manifest.
- Page images.
- Page classification.
- Region manifest.
- Information-object manifest.
- Structured tables and cells.
- Formula/calculation records.
- Notes/warnings.
- Legends.
- Diagram extraction outputs.
- Entity manifest.
- Relationship manifest.
- Evidence manifest.
- PostgreSQL records.
- Qdrant index records.
- Processing report.
- Review/validation report.

## Metrics

Measure:

- Page processing coverage.
- Page classification quality.
- Region detection coverage.
- Bounding-box accuracy.
- OCR/text extraction quality.
- Table structure and value accuracy.
- Formula extraction quality.
- Entity precision/recall.
- Relationship precision/recall.
- Reference-resolution quality.
- Evidence completeness.
- Vector indexing coverage.
- PostgreSQL-to-Qdrant consistency.
- Processing time/page.
- VLM invocation rate.
- Retry/failure rate.
- Human review rate.
- Reprocessing efficiency.

Define sample-based human review to estimate extraction quality. Do not claim full document completeness without measurable validation.

## Phase 1 acceptance criteria

Phase 1 is complete when:

1. A PDF can be uploaded and registered.
2. Every page is registered and has an image asset.
3. Docling Serve is called successfully through an adapter.
4. Raw Docling artifacts are preserved.
5. Pages and regions are classified using configurable taxonomies.
6. Text, tables, annotations, formulas and other detected information are structured.
7. Complex diagram regions can be processed by the configured remote VLM.
8. VLM URL/model configuration is editable in the configuration UI.
9. Extraction prompts are database-managed and versioned.
10. Information objects have page/region provenance.
11. Entities and relationship candidates are stored in PostgreSQL.
12. Relationship evidence and confidence are preserved.
13. Qdrant indexing is functional and traceable to PostgreSQL objects.
14. Index payload filtering works.
15. Reprocessing is supported.
16. Failed stages can be retried independently.
17. Engineers can explore pages, regions, objects, tables, entities, relationships and evidence.
18. Quality and processing coverage are visible.
19. No domain-specific prompts are hardcoded in the application source code.
20. The system can add a new domain/object-type profile through configuration without source-code changes.

## Phase 2 acceptance criteria

Phase 2 is complete when:

1. Queries can be decomposed according to configured intent.
2. Structured, semantic, visual and graph retrieval can be combined.
3. Retrieval can be bounded and filter-aware.
4. Answers cite source document/page/region/object.
5. Evidence navigation works.
6. Contradictory or insufficient evidence is surfaced.
7. Framework adapters can be evaluated without altering canonical data.
8. Retrieval and answer quality can be benchmarked.

---

# 21. Implementation Instructions to the Coding Agent

Implement this application incrementally. Do not produce a static mockup, disconnected UI or incomplete backend.

Start by:

1. Establishing the repository structure.
2. Writing the architecture and data model.
3. Creating PostgreSQL migrations.
4. Creating configuration and prompt-registry migrations.
5. Creating Qdrant collection/index initialization.
6. Creating storage abstraction.
7. Creating Docling Serve adapter.
8. Creating remote VLM adapter.
9. Creating job orchestration and workers.
10. Implementing Phase 1 processing stages.
11. Implementing APIs.
12. Implementing the engineer-facing UI.
13. Implementing configuration UI.
14. Implementing graph/evidence visualization.
15. Implementing integration tests.
16. Creating Docker Compose deployment.
17. Creating documentation and sample configuration.
18. Benchmarking against the sample engineering document.
19. Only after Phase 1 is accepted, implement Phase 2.

Do not skip database migrations, API contracts, error handling, processing state, testing, deployment or documentation.

Do not hardcode:

- Prompt text.
- Domain taxonomies.
- Object classifications.
- Relationship ontologies.
- Domain-specific extraction rules.
- VLM endpoint.
- Model name.
- Provider credentials.
- Processing thresholds.
- Routing rules.

These must be managed through configuration and database records.

Generic application logic, safety validation, service adapters, schema validation, processing orchestration and UI components may reside in code.

## Deliverables

Provide:

- Complete source code.
- Repository structure.
- PostgreSQL schema/migrations.
- Qdrant setup/index configuration.
- Database seed data for generic taxonomy and initial prompt versions.
- Docling Serve deployment configuration.
- Application deployment configuration.
- Remote VLM configuration.
- API documentation.
- Engineer UI.
- Admin/configuration UI.
- Processing pipeline.
- Phase 1 integration tests.
- Phase 2 implementation (after Phase 1 approval).
- Sample benchmark report.
- Deployment and operations documentation.
- Architecture diagrams.
- Data model diagrams.
- Processing flow diagrams.
- Configuration and prompt-management documentation.

The priority is to build a robust, domain-extensible engineering document knowledge preparation system first. The resulting canonical knowledge layer must be independent of any single Graph RAG framework and ready to support multiple retrieval and reasoning approaches.
