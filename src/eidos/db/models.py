"""Canonical PostgreSQL data model (source of truth).

Hierarchy:  Document -> DocumentVersion -> TocNode (tree) -> Page -> Region -> InformationObject
            InformationObject <-> Entity (object_entities) ; Entity -> Relationship (+ evidence)
Config:     ModelProvider, ProcessingProfile, TaxonomyType, ConfigRuleSet, PromptTemplate, PromptAssignment

Conventions
- UUID primary keys, timestamptz, JSONB for extensible attributes.
- bbox_normalized = {"x0","y0","x1","y1"} in 0..1, TOP-LEFT origin, relative to the page as displayed
  (rotation applied). bbox_source keeps the producer's coordinates + {"coord_system": "...", "page_w", "page_h"}.
- Page numbers are 1-based and refer to the page index inside the DocumentVersion file.
- confidence (extractor), verification_status (human), evidence_completeness, resolution_status are separate.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _fk(target: str, nullable: bool = False, ondelete: str = "CASCADE") -> Mapped:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey(target, ondelete=ondelete), nullable=nullable, index=True
    )


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def _updated() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


def _json(default=dict) -> Mapped:
    return mapped_column(JSONB, nullable=False, default=default, server_default="{}" if default is dict else "[]")


# Shared vocab (values are validated in code; the *taxonomies* themselves live in taxonomy_types)
VERIFICATION = ("unverified", "accepted", "rejected", "corrected", "needs_review")
EVIDENCE_COMPLETENESS = ("complete", "partial", "missing")
RESOLUTION = ("unresolved", "candidate", "resolved", "ambiguous")
JOB_STATUS = ("queued", "running", "done", "failed", "skipped")


# ----------------------------------------------------------------------------------------------------------
# Documents, versions, TOC, pages
# ----------------------------------------------------------------------------------------------------------
class Document(Base):
    __tablename__ = "documents"
    id: Mapped[uuid.UUID] = _pk()
    filename: Mapped[str] = mapped_column(String(512))
    title: Mapped[str | None] = mapped_column(Text)
    document_type: Mapped[str | None] = mapped_column(String(64))  # e.g. "tender_pack", "drawing_set"
    checksum_sha256: Mapped[str] = mapped_column(String(64), index=True)
    storage_uri: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(String(128), default="application/pdf")
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    total_pages: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="registered")  # engineer-facing status key
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()

    versions: Mapped[list[DocumentVersion]] = relationship(back_populates="document", cascade="all,delete")


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    id: Mapped[uuid.UUID] = _pk()
    document_id: Mapped[uuid.UUID] = _fk("documents.id")
    version_label: Mapped[str] = mapped_column(String(64), default="v1")
    revision: Mapped[str | None] = mapped_column(String(64))
    checksum: Mapped[str] = mapped_column(String(64))
    source_uri: Mapped[str] = mapped_column(Text)
    # When this file is a slice of a bigger pack: pack page number = page_offset + page_number
    page_offset: Mapped[int] = mapped_column(Integer, default=0)
    processing_profile_id: Mapped[uuid.UUID | None] = _fk("processing_profiles.id", True, "SET NULL")
    status: Mapped[str] = mapped_column(String(32), default="registered")
    stage_status: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # stage -> summary
    # Frozen = immutable input: set when the first extraction run starts. A frozen version's source file and
    # registration cannot change and it cannot be deleted while a run is active; re-processing is a new run.
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    frozen_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()

    document: Mapped[Document] = relationship(back_populates="versions")


class TocNode(Base):
    """The organised backbone. Tree: pack -> section -> document (-> subsection). Page ranges are inclusive."""

    __tablename__ = "toc_nodes"
    id: Mapped[uuid.UUID] = _pk()
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    parent_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True)
    node_type: Mapped[str] = mapped_column(String(32))  # pack | section | document | subsection
    order_index: Mapped[int] = mapped_column(Integer, default=0)
    depth: Mapped[int] = mapped_column(Integer, default=0)
    doc_number: Mapped[str | None] = mapped_column(String(128), index=True)
    doc_number_normalized: Mapped[str | None] = mapped_column(String(128), index=True)
    revision: Mapped[str | None] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text)
    title_normalized: Mapped[str | None] = mapped_column(Text)
    doc_kind: Mapped[str | None] = mapped_column(String(64), index=True)  # taxonomy: pid, datasheet, spec...
    discipline: Mapped[str | None] = mapped_column(String(64), index=True)
    section_key: Mapped[str | None] = mapped_column(String(64), index=True)
    # Page numbers within the DocumentVersion file (1-based). pack_* = numbers printed in the source TOC.
    start_page: Mapped[int | None] = mapped_column(Integer)
    end_page: Mapped[int | None] = mapped_column(Integer)
    pack_start_page: Mapped[int | None] = mapped_column(Integer)
    pack_end_page: Mapped[int | None] = mapped_column(Integer)
    in_file: Mapped[bool] = mapped_column(Boolean, default=True)  # False when range lies outside this slice
    source: Mapped[str] = mapped_column(String(32))  # printed_toc | bookmarks | derived | manual
    toc_page_number: Mapped[int | None] = mapped_column(Integer)
    toc_bbox_normalized: Mapped[dict | None] = mapped_column(JSONB)
    confidence: Mapped[float | None] = mapped_column(Float)
    verification_status: Mapped[str] = mapped_column(String(32), default="unverified")
    verification: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # checks vs pages
    # Enrichment after Stage 2 (content-aware routing): summary + key identifiers/terms
    summary: Mapped[str | None] = mapped_column(Text)
    key_terms: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    stats: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    extraction_run_id: Mapped[uuid.UUID | None] = _fk("extraction_runs.id", True, "SET NULL")
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()

    __table_args__ = (Index("ix_toc_range", "document_version_id", "start_page", "end_page"),)


class Page(Base):
    __tablename__ = "pages"
    id: Mapped[uuid.UUID] = _pk()
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    document_id: Mapped[uuid.UUID] = _fk("documents.id")
    toc_node_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True, "SET NULL")
    page_number: Mapped[int] = mapped_column(Integer)  # 1-based within file
    pdf_page_index: Mapped[int] = mapped_column(Integer)  # 0-based
    pack_page_number: Mapped[int | None] = mapped_column(Integer, index=True)  # e.g. from "Page X of N" stamp
    printed_label: Mapped[str | None] = mapped_column(String(64))  # the document's own "Page 3 of 12" / "Sheet 2"
    width: Mapped[float] = mapped_column(Float)  # points, as displayed (rotation applied)
    height: Mapped[float] = mapped_column(Float)
    rotation: Mapped[int] = mapped_column(Integer, default=0)
    dpi: Mapped[int | None] = mapped_column(Integer)
    image_uri: Mapped[str | None] = mapped_column(Text)
    thumb_uri: Mapped[str | None] = mapped_column(Text)
    # Triage (cheap, rule-based): family = toc | drawing | datasheet | text | table | cover | scan_text ...
    page_family: Mapped[str | None] = mapped_column(String(64), index=True)
    text_layer: Mapped[str | None] = mapped_column(String(32))  # none | good | poor | ocr_existing
    is_scanned: Mapped[bool | None] = mapped_column(Boolean)
    triage: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    page_classifications: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    classification_confidence: Mapped[float | None] = mapped_column(Float)
    summary: Mapped[str | None] = mapped_column(Text)
    processing_status: Mapped[str] = mapped_column(String(32), default="registered")
    stage_status: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    docling_reference: Mapped[dict | None] = mapped_column(JSONB)
    full_text: Mapped[str | None] = mapped_column(Text)  # text layer (or OCR) in reading order
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()

    __table_args__ = (UniqueConstraint("document_version_id", "page_number"),)


class PageAsset(Base):
    __tablename__ = "page_assets"
    id: Mapped[uuid.UUID] = _pk()
    page_id: Mapped[uuid.UUID] = _fk("pages.id")
    asset_type: Mapped[str] = mapped_column(String(32))  # render | thumb | words | docling_json | ...
    storage_uri: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(String(64))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    dpi: Mapped[int | None] = mapped_column(Integer)
    transformation_metadata: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("page_id", "asset_type"),)


# ----------------------------------------------------------------------------------------------------------
# Regions and information objects
# ----------------------------------------------------------------------------------------------------------
class Region(Base):
    __tablename__ = "regions"
    id: Mapped[uuid.UUID] = _pk()
    page_id: Mapped[uuid.UUID] = _fk("pages.id")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    toc_node_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True, "SET NULL")
    parent_region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True)
    region_type: Mapped[str] = mapped_column(String(64), index=True)  # title_block, notes, table, diagram...
    region_subtype: Mapped[str | None] = mapped_column(String(64))
    discipline: Mapped[str | None] = mapped_column(String(64))
    label: Mapped[str | None] = mapped_column(Text)
    bbox_source: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    bbox_normalized: Mapped[dict] = mapped_column(JSONB)
    coordinate_system: Mapped[str] = mapped_column(String(32), default="norm_tl")
    reading_order: Mapped[int | None] = mapped_column(Integer)
    crop_uri: Mapped[str | None] = mapped_column(Text)
    detector: Mapped[str] = mapped_column(String(64))  # docling | rules:<ruleset> | vlm | manual
    route: Mapped[str | None] = mapped_column(String(64))  # processing route chosen
    confidence: Mapped[float | None] = mapped_column(Float)
    is_boilerplate: Mapped[bool] = mapped_column(Boolean, default=False)
    extraction_run_id: Mapped[uuid.UUID | None] = _fk("extraction_runs.id", True, "SET NULL")
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()


class RegionAsset(Base):
    __tablename__ = "region_assets"
    id: Mapped[uuid.UUID] = _pk()
    region_id: Mapped[uuid.UUID] = _fk("regions.id")
    asset_type: Mapped[str] = mapped_column(String(32))
    storage_uri: Mapped[str] = mapped_column(Text)
    transformation_metadata: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class InformationObject(Base):
    __tablename__ = "information_objects"
    id: Mapped[uuid.UUID] = _pk()
    document_id: Mapped[uuid.UUID] = _fk("documents.id")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    page_id: Mapped[uuid.UUID] = _fk("pages.id")
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    toc_node_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True, "SET NULL")
    parent_object_id: Mapped[uuid.UUID | None] = _fk("information_objects.id", True)
    object_type: Mapped[str] = mapped_column(String(64), index=True)  # == normalized_type (kept for queries)
    object_subtype: Mapped[str | None] = mapped_column(String(64), index=True)
    # observed_type = what the producer called it (docling label, VLM type, reader kind); normalized_type =
    # our taxonomy key (versioned by taxonomy_version); type_candidates = [{type, confidence, source}] when
    # ambiguous. status: observed | normalized | inferred | needs_review | rejected
    observed_type: Mapped[str | None] = mapped_column(String(64))
    normalized_type: Mapped[str | None] = mapped_column(String(64))
    type_candidates: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    taxonomy_version: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="observed", server_default="observed")
    discipline: Mapped[str | None] = mapped_column(String(64), index=True)
    title: Mapped[str | None] = mapped_column(Text)
    content_text: Mapped[str | None] = mapped_column(Text)
    normalized_text: Mapped[str | None] = mapped_column(Text)
    structured_content: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    bbox_source: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    bbox_normalized: Mapped[dict | None] = mapped_column(JSONB)
    source_ref: Mapped[str | None] = mapped_column(Text)  # e.g. docling self_ref "#/texts/12"
    extraction_method: Mapped[str] = mapped_column(String(32))  # docling | rules | vlm | hybrid | manual
    extraction_run_id: Mapped[uuid.UUID | None] = _fk("extraction_runs.id", True, "SET NULL")
    confidence: Mapped[float | None] = mapped_column(Float)
    verification_status: Mapped[str] = mapped_column(String(32), default="unverified")
    evidence_completeness: Mapped[str] = mapped_column(String(16), default="complete")
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ObjectEvidence(Base):
    __tablename__ = "object_evidence"
    id: Mapped[uuid.UUID] = _pk()
    information_object_id: Mapped[uuid.UUID] = _fk("information_objects.id")
    document_id: Mapped[uuid.UUID] = _fk("documents.id")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    page_id: Mapped[uuid.UUID] = _fk("pages.id")
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    evidence_type: Mapped[str] = mapped_column(String(32))  # text_span | bbox | crop | table_cell | vlm_claim
    bbox_source: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    bbox_normalized: Mapped[dict | None] = mapped_column(JSONB)
    source_text: Mapped[str | None] = mapped_column(Text)
    source_asset_uri: Mapped[str | None] = mapped_column(Text)
    source_crop_uri: Mapped[str | None] = mapped_column(Text)
    extraction_method: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[float | None] = mapped_column(Float)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()


# ----------------------------------------------------------------------------------------------------------
# Tables, formulas, calculations, references
# ----------------------------------------------------------------------------------------------------------
class ExtractedTable(Base):
    __tablename__ = "extracted_tables"
    id: Mapped[uuid.UUID] = _pk()
    information_object_id: Mapped[uuid.UUID] = _fk("information_objects.id")
    page_id: Mapped[uuid.UUID] = _fk("pages.id")
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    title: Mapped[str | None] = mapped_column(Text)
    n_rows: Mapped[int] = mapped_column(Integer, default=0)
    n_cols: Mapped[int] = mapped_column(Integer, default=0)
    header_structure: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    table_summary: Mapped[str | None] = mapped_column(Text)
    # a table continued over pages = one TableGroup with ordered fragments (each fragment keeps its own cells)
    table_group_id: Mapped[uuid.UUID | None] = _fk("table_groups.id", True, "SET NULL")
    fragment_index: Mapped[int | None] = mapped_column(Integer)
    repeated_header: Mapped[bool | None] = mapped_column(Boolean)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


class TableGroup(Base):
    """Logical table spanning one or more pages (FRAGMENT_OF_TABLE / CONTINUES_ON edges link fragments)."""

    __tablename__ = "table_groups"
    id: Mapped[uuid.UUID] = _pk()
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    toc_node_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True, "SET NULL")
    title: Mapped[str | None] = mapped_column(Text)
    table_kind: Mapped[str | None] = mapped_column(String(64))
    n_fragments: Mapped[int] = mapped_column(Integer, default=1)
    first_page: Mapped[int | None] = mapped_column(Integer)
    last_page: Mapped[int | None] = mapped_column(Integer)
    header_structure: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    method: Mapped[str] = mapped_column(String(32), default="deterministic")
    confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="confirmed")
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


class TableRow(Base):
    __tablename__ = "table_rows"
    id: Mapped[uuid.UUID] = _pk()
    table_id: Mapped[uuid.UUID] = _fk("extracted_tables.id")
    row_index: Mapped[int] = mapped_column(Integer)
    row_type: Mapped[str] = mapped_column(String(16), default="body")  # header | body | footer
    row_data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # header -> value
    source_bbox: Mapped[dict | None] = mapped_column(JSONB)
    normalized_bbox: Mapped[dict | None] = mapped_column(JSONB)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


class TableCell(Base):
    __tablename__ = "table_cells"
    id: Mapped[uuid.UUID] = _pk()
    table_row_id: Mapped[uuid.UUID] = _fk("table_rows.id")
    table_id: Mapped[uuid.UUID] = _fk("extracted_tables.id")
    row_index: Mapped[int] = mapped_column(Integer)
    column_index: Mapped[int] = mapped_column(Integer)
    row_span: Mapped[int] = mapped_column(Integer, default=1)
    col_span: Mapped[int] = mapped_column(Integer, default=1)
    header_path: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    value_raw: Mapped[str | None] = mapped_column(Text)
    value_normalized: Mapped[str | None] = mapped_column(Text)
    unit: Mapped[str | None] = mapped_column(String(64))
    cell_type: Mapped[str] = mapped_column(String(16), default="data")  # header | data | empty
    bbox_source: Mapped[dict | None] = mapped_column(JSONB)
    bbox_normalized: Mapped[dict | None] = mapped_column(JSONB)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


class Formula(Base):
    __tablename__ = "formulas"
    id: Mapped[uuid.UUID] = _pk()
    information_object_id: Mapped[uuid.UUID] = _fk("information_objects.id")
    formula_text: Mapped[str] = mapped_column(Text)
    normalized_formula: Mapped[str | None] = mapped_column(Text)
    variables: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    units: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


class Calculation(Base):
    __tablename__ = "calculations"
    id: Mapped[uuid.UUID] = _pk()
    information_object_id: Mapped[uuid.UUID] = _fk("information_objects.id")
    calculation_type: Mapped[str | None] = mapped_column(String(64))
    inputs: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    formula_refs: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    outputs: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    assumptions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    constraints: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


class DocumentReference(Base):
    """A reference found in the content to another document (drawing no., spec no., standard)."""

    __tablename__ = "document_references"
    id: Mapped[uuid.UUID] = _pk()
    source_information_object_id: Mapped[uuid.UUID | None] = _fk("information_objects.id", True)
    source_page_id: Mapped[uuid.UUID] = _fk("pages.id")
    source_toc_node_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True, "SET NULL")
    referenced_identifier: Mapped[str] = mapped_column(String(256), index=True)
    referenced_identifier_normalized: Mapped[str | None] = mapped_column(String(256), index=True)
    referenced_toc_node_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True, "SET NULL")
    referenced_document_id: Mapped[uuid.UUID | None] = _fk("documents.id", True, "SET NULL")
    reference_type: Mapped[str] = mapped_column(String(64))  # drawing | specification | standard | ...
    resolution_status: Mapped[str] = mapped_column(String(32), default="unresolved")
    resolution_candidates: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    bbox_normalized: Mapped[dict | None] = mapped_column(JSONB)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


# ----------------------------------------------------------------------------------------------------------
# Entities and relationships (canonical graph in PostgreSQL)
# ----------------------------------------------------------------------------------------------------------
class Entity(Base):
    __tablename__ = "entities"
    id: Mapped[uuid.UUID] = _pk()
    document_version_id: Mapped[uuid.UUID | None] = _fk("document_versions.id", True)  # null = cross-doc
    entity_type: Mapped[str] = mapped_column(String(64), index=True)
    entity_subtype: Mapped[str | None] = mapped_column(String(64))
    canonical_name: Mapped[str] = mapped_column(Text)
    canonical_identifier: Mapped[str | None] = mapped_column(String(256), index=True)  # tag no., doc no.
    discipline: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    resolution_status: Mapped[str] = mapped_column(String(32), default="unresolved")
    occurrence_count: Mapped[int] = mapped_column(Integer, default=0)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ObjectEntity(Base):
    __tablename__ = "object_entities"
    id: Mapped[uuid.UUID] = _pk()
    information_object_id: Mapped[uuid.UUID] = _fk("information_objects.id")
    entity_id: Mapped[uuid.UUID] = _fk("entities.id")
    association_type: Mapped[str] = mapped_column(String(32), default="mentions")
    confidence: Mapped[float | None] = mapped_column(Float)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("information_object_id", "entity_id", "association_type"),)


class Relationship(Base):
    __tablename__ = "relationships"
    id: Mapped[uuid.UUID] = _pk()
    source_entity_id: Mapped[uuid.UUID] = _fk("entities.id")
    target_entity_id: Mapped[uuid.UUID] = _fk("entities.id")
    relationship_type: Mapped[str] = mapped_column(String(64), index=True)
    relationship_direction: Mapped[str] = mapped_column(String(16), default="directed")
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    source_information_object_id: Mapped[uuid.UUID | None] = _fk("information_objects.id", True, "SET NULL")
    document_id: Mapped[uuid.UUID] = _fk("documents.id")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    page_id: Mapped[uuid.UUID | None] = _fk("pages.id", True)
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    extraction_method: Mapped[str] = mapped_column(String(32))
    extraction_run_id: Mapped[uuid.UUID | None] = _fk("extraction_runs.id", True, "SET NULL")
    confidence: Mapped[float | None] = mapped_column(Float)
    verification_status: Mapped[str] = mapped_column(String(32), default="unverified")
    created_at: Mapped[datetime] = _created()


class RelationshipEvidence(Base):
    __tablename__ = "relationship_evidence"
    id: Mapped[uuid.UUID] = _pk()
    relationship_id: Mapped[uuid.UUID] = _fk("relationships.id")
    page_id: Mapped[uuid.UUID] = _fk("pages.id")
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    evidence_type: Mapped[str] = mapped_column(String(32))
    bbox_source: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    bbox_normalized: Mapped[dict | None] = mapped_column(JSONB)
    source_asset_uri: Mapped[str | None] = mapped_column(Text)
    source_crop_uri: Mapped[str | None] = mapped_column(Text)
    source_text: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


class EntityResolution(Base):
    __tablename__ = "entity_resolution"
    id: Mapped[uuid.UUID] = _pk()
    candidate_entity_id: Mapped[uuid.UUID] = _fk("entities.id")
    canonical_entity_id: Mapped[uuid.UUID] = _fk("entities.id")
    resolution_method: Mapped[str] = mapped_column(String(64))
    confidence: Mapped[float | None] = mapped_column(Float)
    verification_status: Mapped[str] = mapped_column(String(32), default="unverified")
    evidence: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()


class ReviewAction(Base):
    """Human corrections are stored separately from model output."""

    __tablename__ = "review_actions"
    id: Mapped[uuid.UUID] = _pk()
    target_table: Mapped[str] = mapped_column(String(64))
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    action: Mapped[str] = mapped_column(String(32))  # confirm | reject | correct | flag | annotate
    before: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    after: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    comment: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(128), default="engineer")
    created_at: Mapped[datetime] = _created()


# ----------------------------------------------------------------------------------------------------------
# Unified graph layer: typed edges between ANY node kinds (+ evidence), page<->section membership,
# coverage accounting and the review queue.
#
# Nodes are the typed rows above, addressed as (kind, id): document_version | toc_node | page | region |
# object | table | table_group | row | cell | formula | entity | reference | run | coverage | review.
# FK-implied structural edges (HAS_PAGE, REGION_OF_PAGE, CONTAINS_OBJECT, HAS_ROW, ...) are NOT stored; the
# SQL view graph_edges_all unions them with graph_edges (see eidos.graph.sql).
# ----------------------------------------------------------------------------------------------------------
EDGE_TIERS = ("EXTRACTED", "INFERRED", "AMBIGUOUS")
EDGE_STATUS = ("confirmed", "candidate", "needs_review", "rejected")
EDGE_METHODS = ("deterministic", "docling", "vlm", "llm", "human_review")


class GraphEdge(Base):
    __tablename__ = "graph_edges"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)  # stable_id("edge", ...)
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    rel_type: Mapped[str] = mapped_column(String(64), index=True)
    src_kind: Mapped[str] = mapped_column(String(32))
    src_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    tgt_kind: Mapped[str] = mapped_column(String(32))
    tgt_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    qualifier: Mapped[str | None] = mapped_column(String(128))  # distinguishes parallel edges of one type
    method: Mapped[str] = mapped_column(String(16))  # deterministic | docling | vlm | llm | human_review
    tier: Mapped[str] = mapped_column(String(16))  # EXTRACTED | INFERRED | AMBIGUOUS
    confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16))  # confirmed | candidate | needs_review | rejected
    stage: Mapped[str] = mapped_column(String(64), index=True)  # producing stage (idempotent re-runs)
    page_id: Mapped[uuid.UUID | None] = _fk("pages.id", True)  # page the edge was found on (if any)
    run_id: Mapped[uuid.UUID | None] = _fk("extraction_runs.id", True, "SET NULL")
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    also_seen: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")  # collapsed duplicates
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()
    __table_args__ = (Index("ix_ge_src", "src_id", "rel_type"), Index("ix_ge_tgt", "tgt_id", "rel_type"),
                      Index("ix_ge_ver_stage", "document_version_id", "stage"))


class GraphEdgeEvidence(Base):
    __tablename__ = "graph_edge_evidence"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    edge_id: Mapped[uuid.UUID] = _fk("graph_edges.id")
    page_id: Mapped[uuid.UUID | None] = _fk("pages.id", True)
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    evidence_type: Mapped[str] = mapped_column(String(32))  # text_span | bbox | crop | rule | vlm_claim | ...
    bbox_normalized: Mapped[dict | None] = mapped_column(JSONB)
    source_text: Mapped[str | None] = mapped_column(Text)
    source_crop_uri: Mapped[str | None] = mapped_column(Text)
    object_evidence_id: Mapped[uuid.UUID | None] = _fk("object_evidence.id", True, "SET NULL")
    rule: Mapped[str | None] = mapped_column(String(128))  # ruleset/rule id that produced the edge
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict, server_default="{}")


class PageSection(Base):
    """Every page <-> TOC node membership (primary leaf document, nested subsection, derived/heading)."""

    __tablename__ = "page_sections"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    page_id: Mapped[uuid.UUID] = _fk("pages.id")
    toc_node_id: Mapped[uuid.UUID] = _fk("toc_nodes.id")
    role: Mapped[str] = mapped_column(String(16))  # primary | ancestor | nested | derived
    method: Mapped[str] = mapped_column(String(32))  # printed_toc | nested_toc | headings | derived | manual
    confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="confirmed")
    stage: Mapped[str] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("page_id", "toc_node_id"),)


class PageCoverage(Base):
    """Per page and stage: what was expected, what was found, what is left over / failed / skipped.
    metrics: word_coverage, ink_coverage, docling_item_coverage (0..1), residual_words, residual_ink, ..."""

    __tablename__ = "page_coverage"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    page_id: Mapped[uuid.UUID] = _fk("pages.id")
    stage: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))  # complete | partial | failed | skipped
    expected_kinds: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    detected_counts: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    gaps: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")  # [{kind, detail, bbox?}]
    review_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = _updated()
    __table_args__ = (UniqueConstraint("page_id", "stage"),)


class ReviewItem(Base):
    """Open questions for a human: unresolved TOC spans, ambiguous edges/merges, unreadable regions,
    low coverage, conflicting values. Distinct from review_actions (what the human did)."""

    __tablename__ = "review_items"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    page_id: Mapped[uuid.UUID | None] = _fk("pages.id", True)
    issue_type: Mapped[str] = mapped_column(String(64), index=True)
    severity: Mapped[str] = mapped_column(String(16), default="medium")  # low | medium | high
    target_kind: Mapped[str] = mapped_column(String(32))  # node kind or "edge"
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    summary: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    state: Mapped[str] = mapped_column(String(16), default="open")  # open | resolved | dismissed
    stage: Mapped[str] = mapped_column(String(64))
    resolution: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# ----------------------------------------------------------------------------------------------------------
# Runs, jobs, vector refs
# ----------------------------------------------------------------------------------------------------------
class ExtractionRun(Base):
    __tablename__ = "extraction_runs"
    id: Mapped[uuid.UUID] = _pk()
    document_id: Mapped[uuid.UUID] = _fk("documents.id")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    page_id: Mapped[uuid.UUID | None] = _fk("pages.id", True)
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    stage: Mapped[str] = mapped_column(String(64), index=True)
    provider: Mapped[str | None] = mapped_column(String(64))  # docling | rules | vlm:<provider_key>
    model_name: Mapped[str | None] = mapped_column(String(128))
    model_version: Mapped[str | None] = mapped_column(String(128))
    configuration_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    prompt_version_id: Mapped[uuid.UUID | None] = _fk("prompt_templates.id", True, "SET NULL")
    raw_output_uri: Mapped[str | None] = mapped_column(Text)
    validated_output_uri: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="running")
    error_details: Mapped[dict | None] = mapped_column(JSONB)
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    started_at: Mapped[datetime] = _created()
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"
    id: Mapped[uuid.UUID] = _pk()
    document_id: Mapped[uuid.UUID] = _fk("documents.id")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    page_id: Mapped[uuid.UUID | None] = _fk("pages.id", True)
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    toc_node_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True, "SET NULL")
    stage: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    input_reference: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    output_reference: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    error_details: Mapped[dict | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_jobs_claim", "status", "priority", "created_at"),)


class VectorIndexReference(Base):
    __tablename__ = "vector_index_references"
    id: Mapped[uuid.UUID] = _pk()
    information_object_id: Mapped[uuid.UUID | None] = _fk("information_objects.id", True)
    toc_node_id: Mapped[uuid.UUID | None] = _fk("toc_nodes.id", True, "SET NULL")  # TOC rebuilds keep refs
    entity_id: Mapped[uuid.UUID | None] = _fk("entities.id", True)
    qdrant_collection: Mapped[str] = mapped_column(String(128))
    qdrant_point_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    vector_type: Mapped[str] = mapped_column(String(32))  # text | visual
    representation: Mapped[str] = mapped_column(String(64))  # toc_entry | paragraph | table_row | ...
    model_name: Mapped[str] = mapped_column(String(128))
    model_version: Mapped[str | None] = mapped_column(String(64))
    payload_version: Mapped[int] = mapped_column(Integer, default=1)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    indexing_status: Mapped[str] = mapped_column(String(16), default="indexed")  # indexed | failed | skipped |
    #                                                          not_applicable | stale
    indexed_at: Mapped[datetime] = _created()
    # ---- representation / coverage ledger (visual units: page images, view crops; Evidence RAG) ----------
    document_version_id: Mapped[uuid.UUID | None] = _fk("document_versions.id", True)
    page_id: Mapped[uuid.UUID | None] = _fk("pages.id", True)
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    unit_kind: Mapped[str | None] = mapped_column(String(32))  # page_image | view_crop (text rows: None)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    config_hash: Mapped[str | None] = mapped_column(String(64))  # model + preprocessing; != current -> stale
    vector_count: Mapped[int | None] = mapped_column(Integer)  # multivector length (tokens / patches)
    vector_dim: Mapped[int | None] = mapped_column(Integer)
    source_asset_uri: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())
    __table_args__ = (UniqueConstraint("qdrant_collection", "qdrant_point_id"),)


class QueryLog(Base):
    __tablename__ = "query_logs"
    id: Mapped[uuid.UUID] = _pk()
    document_version_id: Mapped[uuid.UUID | None] = _fk("document_versions.id", True)
    query_text: Mapped[str] = mapped_column(Text)
    plan: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # route trace
    results: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    answer: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    feedback: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created()


# ----------------------------------------------------------------------------------------------------------
# Configuration (DB-driven; no domain logic / prompts in code)
# ----------------------------------------------------------------------------------------------------------
class ModelProvider(Base):
    __tablename__ = "model_providers"
    id: Mapped[uuid.UUID] = _pk()
    provider_key: Mapped[str] = mapped_column(String(64), unique=True)  # e.g. "default_vlm"
    kind: Mapped[str] = mapped_column(String(32))  # vlm | llm | embedding | docling | ocr
    adapter: Mapped[str] = mapped_column(String(64))  # openai_compatible | fastembed | docling_serve
    base_url: Mapped[str | None] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(String(256))
    secret_ref: Mapped[str | None] = mapped_column(String(128))  # env reference, never the secret itself
    params: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # extra_body, temperature...
    timeout_s: Mapped[float] = mapped_column(Float, default=120)
    max_concurrency: Mapped[int] = mapped_column(Integer, default=4)
    retry_policy: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    supports_vision: Mapped[bool] = mapped_column(Boolean, default=False)
    supports_json_schema: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ProcessingProfile(Base):
    __tablename__ = "processing_profiles"
    id: Mapped[uuid.UUID] = _pk()
    profile_key: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(256))
    domain: Mapped[str | None] = mapped_column(String(64))
    # enabled stages, dpi policy, provider keys, ruleset keys, thresholds, concurrency, qdrant mapping...
    settings: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("profile_key", "version"),)


class TaxonomyType(Base):
    """Configurable vocabularies: page_family, doc_kind, discipline, section, region_type, object_type,
    entity_type, relationship_type ... (taxonomy = which vocabulary)."""

    __tablename__ = "taxonomy_types"
    id: Mapped[uuid.UUID] = _pk()
    taxonomy: Mapped[str] = mapped_column(String(64), index=True)
    key: Mapped[str] = mapped_column(String(128))
    label: Mapped[str] = mapped_column(String(256))
    parent_key: Mapped[str | None] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # synonyms, patterns
    version: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("taxonomy", "key", "version"),)


class ConfigRuleSet(Base):
    """Declarative, safe rules (no code execution): matchers -> outputs. Interpreted by eidos.registry.rules."""

    __tablename__ = "config_rulesets"
    id: Mapped[uuid.UUID] = _pk()
    ruleset_key: Mapped[str] = mapped_column(String(64))  # toc_sections, page_triage, routing, title_block...
    version: Mapped[int] = mapped_column(Integer, default=1)
    description: Mapped[str | None] = mapped_column(Text)
    rules: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("ruleset_key", "version"),)


class PromptTemplate(Base):
    __tablename__ = "prompt_templates"
    id: Mapped[uuid.UUID] = _pk()
    prompt_key: Mapped[str] = mapped_column(String(128), index=True)
    name: Mapped[str] = mapped_column(String(256))
    purpose: Mapped[str | None] = mapped_column(Text)
    stage: Mapped[str] = mapped_column(String(64))
    domain: Mapped[str | None] = mapped_column(String(64))
    object_type: Mapped[str | None] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer, default=1)
    system_prompt: Mapped[str] = mapped_column(Text)
    user_prompt_template: Mapped[str] = mapped_column(Text)
    output_schema: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    input_variables: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    status: Mapped[str] = mapped_column(String(16), default="active")  # draft | active | retired
    created_by: Mapped[str] = mapped_column(String(128), default="seed")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()
    __table_args__ = (UniqueConstraint("prompt_key", "version"),)


class PromptAssignment(Base):
    __tablename__ = "prompt_assignments"
    id: Mapped[uuid.UUID] = _pk()
    prompt_key: Mapped[str] = mapped_column(String(128), index=True)
    domain: Mapped[str | None] = mapped_column(String(64))
    object_type: Mapped[str | None] = mapped_column(String(64))
    processing_profile_id: Mapped[uuid.UUID | None] = _fk("processing_profiles.id", True)
    prompt_template_id: Mapped[uuid.UUID] = _fk("prompt_templates.id")
    priority: Mapped[int] = mapped_column(Integer, default=100)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PromptExecutionRecord(Base):
    __tablename__ = "prompt_execution_records"
    id: Mapped[uuid.UUID] = _pk()
    extraction_run_id: Mapped[uuid.UUID] = _fk("extraction_runs.id")
    prompt_template_id: Mapped[uuid.UUID] = _fk("prompt_templates.id")
    prompt_version: Mapped[int] = mapped_column(Integer)
    input_variables_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    rendered_prompt_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()


class ConfigAudit(Base):
    __tablename__ = "config_audit"
    id: Mapped[uuid.UUID] = _pk()
    table_name: Mapped[str] = mapped_column(String(64))
    row_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    action: Mapped[str] = mapped_column(String(16))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(128), default="admin")
    created_at: Mapped[datetime] = _created()


# ----------------------------------------------------------------------------------------------------------
# Chat (standalone web app; written by eidos.api, see docs/FRONTEND_CONTRACTS.md "Chat sessions")
# ----------------------------------------------------------------------------------------------------------
class Project(Base):
    """ChatGPT-style project: a named workspace with its own files (document versions), instructions and chats."""

    __tablename__ = "projects"
    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str] = mapped_column(String(256))
    description: Mapped[str | None] = mapped_column(Text)
    instructions: Mapped[str | None] = mapped_column(Text)  # custom instructions added to every chat answer
    color: Mapped[str | None] = mapped_column(String(16))
    icon: Mapped[str | None] = mapped_column(String(32))
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now(), index=True)


class ProjectDocument(Base):
    """A file (document version) that belongs to a project. A version can belong to several projects."""

    __tablename__ = "project_documents"
    id: Mapped[uuid.UUID] = _pk()
    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    source: Mapped[str] = mapped_column(String(16), default="upload")  # upload | chat | link
    added_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("project_id", "document_version_id"),)


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    id: Mapped[uuid.UUID] = _pk()
    project_id: Mapped[uuid.UUID | None] = _fk("projects.id", True, "CASCADE")  # None = not in a project
    title: Mapped[str] = mapped_column(Text, default="New chat", server_default="New chat")
    scope_version_id: Mapped[uuid.UUID | None] = _fk("document_versions.id", True, "SET NULL")  # None = all docs
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # locked = protected: cannot be deleted, renamed, moved or archived until unlocked (bulk delete skips it)
    locked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # answer engine of the chat: toc (TOC-first ask(), default) | evidence (agentic multimodal Evidence RAG)
    engine: Mapped[str] = mapped_column(String(16), default="toc", server_default="toc")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now(), index=True)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    id: Mapped[uuid.UUID] = _pk()
    session_id: Mapped[uuid.UUID] = _fk("chat_sessions.id")  # indexed, ON DELETE CASCADE
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    content: Mapped[str] = mapped_column(Text, default="", server_default="")
    sources: Mapped[list] = _json(list)
    meta: Mapped[dict] = _json(dict)  # intent, latency_ms, uncertain, error, question_used
    created_at: Mapped[datetime] = _created()

    __table_args__ = (Index("ix_chat_messages_session_created", "session_id", "created_at"),)


class ChatAttachment(Base):
    """A file uploaded inside a chat (ChatGPT-style "+"). It is a document version processed like any upload;
    the chat's answer scope = its attachments + its project's documents (+ an explicit scope)."""

    __tablename__ = "chat_attachments"
    id: Mapped[uuid.UUID] = _pk()
    session_id: Mapped[uuid.UUID] = _fk("chat_sessions.id")
    message_id: Mapped[uuid.UUID | None] = _fk("chat_messages.id", True, "SET NULL")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    filename: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("session_id", "document_version_id"),)


# ----------------------------------------------------------------------------------------------------------
# Pipeline runs: background extraction with pause / resume / kill
# ----------------------------------------------------------------------------------------------------------
RUN_STATES = ("queued", "running", "pausing", "paused", "killing", "killed", "completed", "failed")


class PipelineRun(Base):
    """One extraction run of a (frozen) document version, executed by a background worker process.

    control_request is the channel from the UI to the worker: pause | kill | none. The worker checks it at every
    checkpoint (before each stage and each page job). Pause stops at the next checkpoint (the interrupted page is
    redone on resume); kill terminates the worker process. Resume starts a new worker for the remaining stages;
    finished pages are skipped. config_snapshot freezes providers/profile/prompts at start so Admin edits only
    affect new runs."""

    __tablename__ = "pipeline_runs"
    id: Mapped[uuid.UUID] = _pk()
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    project_id: Mapped[uuid.UUID | None] = _fk("projects.id", True, "SET NULL")
    preset: Mapped[str | None] = mapped_column(String(32))  # full | toc | extract | retry | custom
    stages: Mapped[list] = _json(list)  # ordered stage names of this run
    pages: Mapped[str | None] = mapped_column(String(256))  # page spec, e.g. "1-200"
    force: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    workers: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued", index=True)
    control_request: Mapped[str | None] = mapped_column(String(16))  # pause | kill
    current_stage: Mapped[str | None] = mapped_column(String(64))
    completed_stages: Mapped[list] = _json(list)
    progress: Mapped[dict] = _json(dict)  # {stage: {done, failed, total}}, overall pct
    pid: Mapped[int | None] = mapped_column(Integer)
    job_id: Mapped[str | None] = mapped_column(String(128))  # background job (log file) of the current worker
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # 1 + number of resumes
    config_snapshot: Mapped[dict] = _json(dict)
    error: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_runs_version_created", "document_version_id", "created_at"),)


class RunEvent(Base):
    """Audit trail of a run: queued, started, stage_started/finished, pause_requested, paused, resumed,
    kill_requested, killed, completed, failed, worker_exit ..."""

    __tablename__ = "run_events"
    id: Mapped[uuid.UUID] = _pk()
    run_id: Mapped[uuid.UUID] = _fk("pipeline_runs.id")
    event: Mapped[str] = mapped_column(String(32))
    stage: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict] = _json(dict)
    at: Mapped[datetime] = _created()


class AppSecret(Base):
    """API keys entered in Admin, encrypted at rest (Fernet; key from EIDOS_SECRET_KEY or data/.secret_key).
    model_providers.secret_ref points here (name) or to env EIDOS_SECRET_<REF>."""

    __tablename__ = "app_secrets"
    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = _updated()


class AuditLog(Base):
    """User-facing audit trail of actions taken in the app (chat/project/file/document deletes, renames, moves,
    run pause/resume/kill, Admin changes). details keeps what is needed to understand what was removed (titles,
    counts, filenames) - never secrets. Config edits are also kept in config_audit (before/after)."""

    __tablename__ = "audit_log"
    id: Mapped[uuid.UUID] = _pk()
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    actor: Mapped[str] = mapped_column(String(128), default="user", server_default="user")
    action: Mapped[str] = mapped_column(String(64), index=True)  # e.g. chat.delete, run.kill, admin.model_update
    target_kind: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64), index=True)
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    details: Mapped[dict] = _json(dict)
    client: Mapped[dict] = _json(dict)  # ip, user_agent


# ----------------------------------------------------------------------------------------------------------
# Evidence RAG: domain classification + reusable knowledge base (projections of the evidence; never mutate it)
class DomainAssignment(Base):
    """One domain label for one evidence unit. Multi-label = several rows. Inherited labels are resolved at
    query time (not stored). id = stable_id("domain_assignment", target_kind, target_id, domain, method,
    taxonomy_version)."""

    __tablename__ = "domain_assignments"
    id: Mapped[uuid.UUID] = _pk()
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    target_kind: Mapped[str] = mapped_column(String(16))  # toc_node | page | region | object | entity
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    domain: Mapped[str] = mapped_column(String(32), index=True)  # piping | instrumentation | civil | electrical |
    #                                                               shared | unknown
    status: Mapped[str] = mapped_column(String(16), default="classified")  # classified | multi_domain |
    #                                                        ambiguous | unclassified | needs_review
    method: Mapped[str] = mapped_column(String(16))  # rule | small_model | inherited | human_review
    confidence: Mapped[float | None] = mapped_column(Float)  # None for rules; model value is uncalibrated
    rule_id: Mapped[str | None] = mapped_column(String(128))
    provider_key: Mapped[str | None] = mapped_column(String(64))
    model_name: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[int | None] = mapped_column(Integer)
    taxonomy_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    input_hash: Mapped[str | None] = mapped_column(String(64))
    cues: Mapped[list] = _json(list)  # short supporting cues (never chain-of-thought)
    evidence_refs: Mapped[list] = _json(list)  # [{kind, id, page_id, bbox}]
    inherited_from: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())
    __table_args__ = (Index("ix_domain_assignments_version_domain", "document_version_id", "domain"),)


class KbConcept(Base):
    """Reusable knowledge item (legend symbol, abbreviation, term, tag pattern) - always backed by KbSource rows.
    id = stable_id("kb", scope, scope_id, kind, normalized_label)."""

    __tablename__ = "kb_concepts"
    id: Mapped[uuid.UUID] = _pk()
    kind: Mapped[str] = mapped_column(String(32), index=True)  # legend_symbol | abbreviation | term | tag_pattern
    label: Mapped[str] = mapped_column(Text)
    normalized_label: Mapped[str] = mapped_column(String(256), index=True)
    aliases: Mapped[list] = _json(list)
    domains: Mapped[list] = _json(list)
    scope: Mapped[str] = mapped_column(String(32), default="document_version")  # document_version | project | global
    scope_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    status: Mapped[str] = mapped_column(String(16), default="candidate")  # candidate | conflicting | reviewed | stale
    applicability: Mapped[dict] = _json(dict)  # {document_version_id, revision, project, doc_number}
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())


class KbSource(Base):
    """Provenance of a KbConcept definition: exact source text + document/version/page/region/bbox."""

    __tablename__ = "kb_sources"
    id: Mapped[uuid.UUID] = _pk()
    concept_id: Mapped[uuid.UUID] = _fk("kb_concepts.id")
    document_version_id: Mapped[uuid.UUID] = _fk("document_versions.id")
    object_id: Mapped[uuid.UUID | None] = _fk("information_objects.id", True)
    page_id: Mapped[uuid.UUID | None] = _fk("pages.id", True)
    region_id: Mapped[uuid.UUID | None] = _fk("regions.id", True, "SET NULL")
    bbox: Mapped[dict | None] = mapped_column(JSONB)  # norm_tl
    exact_text: Mapped[str | None] = mapped_column(Text)
    definition_text: Mapped[str | None] = mapped_column(Text)
    normalized_definition: Mapped[str | None] = mapped_column(Text)
    extraction_method: Mapped[str | None] = mapped_column(String(64))
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _created()


# ----------------------------------------------------------------------------------------------------------
# BOQ Copilot: workbook -> requirements -> query plans -> evidence answers -> HITL -> Excel write-back.
# PostgreSQL is authoritative; Qdrant is only a retrieval index. Original workbooks are never modified.
class Workbook(Base):
    __tablename__ = "copilot_workbooks"
    id: Mapped[uuid.UUID] = _pk()
    project_id: Mapped[uuid.UUID | None] = _fk("projects.id", True, "SET NULL")
    filename: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    storage_uri: Mapped[str] = mapped_column(Text)  # immutable original copy
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sheets: Mapped[list] = _json(list)  # [{name, dims, max_row, max_col, merged, formulas}]
    status: Mapped[str] = mapped_column(String(24), default="uploaded")  # uploaded | profiled | proposed |
    #                      approved | normalized | running | answered | reviewed | exported | failed
    evidence_version_ids: Mapped[list] = _json(list)  # document versions used as evidence corpus
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())


class WorkbookProfile(Base):
    """Deterministic profile + AI schema proposal + approved schema (versions). kind: profile | proposal | approved."""

    __tablename__ = "copilot_workbook_profiles"
    id: Mapped[uuid.UUID] = _pk()
    workbook_id: Mapped[uuid.UUID] = _fk("copilot_workbooks.id")
    version: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="draft")  # draft | proposed | approved | superseded
    body: Mapped[dict] = _json(dict)  # WorkbookProfile / WorkbookSchemaProposal (contracts in docs/COPILOT_CONTRACTS.md)
    header_signature: Mapped[str | None] = mapped_column(String(64), index=True)  # template reuse
    model_name: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = _created()
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SheetProfile(Base):
    __tablename__ = "copilot_sheet_profiles"
    id: Mapped[uuid.UUID] = _pk()
    workbook_profile_id: Mapped[uuid.UUID] = _fk("copilot_workbook_profiles.id")
    sheet_name: Mapped[str] = mapped_column(Text)
    table_type: Mapped[str | None] = mapped_column(String(32))  # location_matrix | hierarchical | multi_area |
    #                                    attribute_rich | weight_breakup | comparison | notes | ignore
    mapping: Mapped[dict] = _json(dict)  # column roles, header rows, dimensions, hierarchy rules
    scope: Mapped[dict] = _json(dict)  # selected target columns / row ranges (HITL #1)
    status: Mapped[str] = mapped_column(String(16), default="proposed")


class EngineeringRequirement(Base):
    """One target cell: row x target dimension (location / area / revision / tank ...).
    id = stable_id("requirement", workbook_id, sheet, target_cell)."""

    __tablename__ = "copilot_requirements"
    id: Mapped[uuid.UUID] = _pk()
    workbook_id: Mapped[uuid.UUID] = _fk("copilot_workbooks.id")
    workbook_profile_id: Mapped[uuid.UUID | None] = _fk("copilot_workbook_profiles.id", True, "SET NULL")
    sheet_name: Mapped[str] = mapped_column(Text)
    source_row: Mapped[int] = mapped_column(Integer)
    source_cells: Mapped[dict] = _json(dict)  # {description, unit, dimension_header, target, ...}
    discipline: Mapped[str | None] = mapped_column(String(32), index=True)
    item_code: Mapped[str | None] = mapped_column(String(64))  # serial as displayed (text, never float)
    description_raw: Mapped[str] = mapped_column(Text)
    description_normalized: Mapped[str | None] = mapped_column(Text)
    unit_raw: Mapped[str | None] = mapped_column(String(64))
    unit_normalized: Mapped[str | None] = mapped_column(String(32))
    dimension: Mapped[dict] = _json(dict)  # {kind: location|area|revision|tank|none, label, column}
    parent_context: Mapped[list] = _json(list)  # section headings / parent items, outermost first
    attributes: Mapped[dict] = _json(dict)  # discipline attributes from the approved schema
    remarks: Mapped[str | None] = mapped_column(Text)
    existing: Mapped[dict | None] = mapped_column(JSONB)  # {value, formula, kind: value|formula|error} - preserved
    target: Mapped[dict] = _json(dict)  # {field, cell, writable: bool}
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending | planned |
    #               retrieved | answered | skipped_existing | not_applicable | failed
    content_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())
    __table_args__ = (Index("ix_copilot_req_wb_sheet", "workbook_id", "sheet_name", "source_row"),)


class QueryPlanCache(Base):
    __tablename__ = "copilot_query_plan_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    plan: Mapped[dict] = _json(dict)
    inputs: Mapped[dict] = _json(dict)  # normalized description/unit/discipline/context/location/attributes
    versions: Mapped[dict] = _json(dict)  # schema, ontology, prompt, model
    hits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    approved: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = _created()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RetrievalCache(Base):
    __tablename__ = "copilot_retrieval_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    plan_key: Mapped[str] = mapped_column(String(64), index=True)
    corpus: Mapped[dict] = _json(dict)  # version ids + graph / text index / colqwen / config versions
    results: Mapped[list] = _json(list)  # serialized evidence candidates (refs + scores + channels)
    created_at: Mapped[datetime] = _created()


class EngineeringAnswer(Base):
    """Current answer for a requirement (superseded rows kept for audit)."""

    __tablename__ = "copilot_answers"
    id: Mapped[uuid.UUID] = _pk()
    requirement_id: Mapped[uuid.UUID] = _fk("copilot_requirements.id")
    value: Mapped[dict | None] = mapped_column(JSONB)  # {value, unit} - None when not found (never 0)
    status: Mapped[str] = mapped_column(String(16), index=True)  # pending | supported | calculated |
    #                      needs_review | conflict | not_found | approved | rejected
    basis: Mapped[str | None] = mapped_column(String(24))  # direct_extraction | calculated | aggregated | not_found
    confidence: Mapped[float | None] = mapped_column(Float)
    validation: Mapped[dict] = _json(dict)  # {unit_valid, location_valid, revision_valid, evidence_sufficient, ...}
    calculation: Mapped[dict | None] = mapped_column(JSONB)  # {formula, inputs:[{value, unit, evidence_id}]}
    reasoning: Mapped[str | None] = mapped_column(Text)  # short explanation (no chain-of-thought)
    plan_key: Mapped[str | None] = mapped_column(String(64))
    retrieval_key: Mapped[str | None] = mapped_column(String(64))
    answer_key: Mapped[str | None] = mapped_column(String(64), index=True)  # answer-cache key
    models: Mapped[dict] = _json(dict)
    reviewed_by: Mapped[str | None] = mapped_column(String(128))
    review_note: Mapped[str | None] = mapped_column(Text)
    corrected_value: Mapped[dict | None] = mapped_column(JSONB)
    superseded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())


class AnswerEvidence(Base):
    __tablename__ = "copilot_answer_evidence"
    id: Mapped[uuid.UUID] = _pk()
    answer_id: Mapped[uuid.UUID] = _fk("copilot_answers.id")
    ref_kind: Mapped[str | None] = mapped_column(String(16))  # EvidenceRef.kind
    ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    document_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    doc_number: Mapped[str | None] = mapped_column(String(128))
    revision: Mapped[str | None] = mapped_column(String(32))
    page_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    page_number: Mapped[int | None] = mapped_column(Integer)
    region_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    bbox: Mapped[dict | None] = mapped_column(JSONB)
    source_type: Mapped[str | None] = mapped_column(String(32))  # table | text | drawing_view | page_image | ...
    source_text: Mapped[str | None] = mapped_column(Text)
    graph_node_ids: Mapped[list] = _json(list)
    graph_edge_ids: Mapped[list] = _json(list)
    retrieval_method: Mapped[str | None] = mapped_column(String(32))  # docling_graph | lexical | text | visual | vlm
    score: Mapped[float | None] = mapped_column(Float)
    role: Mapped[str] = mapped_column(String(16), default="support")  # support | calc_input | conflict | rejected
    # extracted fields, source locator (document filename / title, crop + page links), rejection reasons, raw ids
    details: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()


class HitlApproval(Base):
    __tablename__ = "copilot_hitl_approvals"
    id: Mapped[uuid.UUID] = _pk()
    workbook_id: Mapped[uuid.UUID] = _fk("copilot_workbooks.id")
    stage: Mapped[str] = mapped_column(String(16))  # schema | results
    target_kind: Mapped[str] = mapped_column(String(24))  # workbook_profile | sheet_profile | answer
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    action: Mapped[str] = mapped_column(String(16))  # approve | change | reject | correct
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(128), default="engineer")
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class CopilotRun(Base):
    """Background fill run over a workbook's requirements (pause / resume / kill like pipeline runs)."""

    __tablename__ = "copilot_runs"
    id: Mapped[uuid.UUID] = _pk()
    workbook_id: Mapped[uuid.UUID] = _fk("copilot_workbooks.id")
    state: Mapped[str] = mapped_column(String(16), default="queued")  # queued | running | paused | completed |
    #                                                                   failed | killed
    control_request: Mapped[str | None] = mapped_column(String(16))  # pause | kill
    phase: Mapped[str | None] = mapped_column(String(32))  # plan | retrieve | answer | validate
    options: Mapped[dict] = _json(dict)  # {requirement_ids?, sheets?, force?, concurrency?}
    progress: Mapped[dict] = _json(dict)  # {total, done, failed, by_status}
    error: Mapped[str | None] = mapped_column(Text)
    pid: Mapped[int | None] = mapped_column(Integer)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CopilotRunEvent(Base):
    __tablename__ = "copilot_run_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[uuid.UUID] = _fk("copilot_runs.id")
    ts: Mapped[datetime] = _created()
    kind: Mapped[str] = mapped_column(String(24))
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = _json(dict)


class CellProvenance(Base):
    """Durable record of how one workbook cell was filled - written by the fill (answers.persist) and updated by every
    review. The explanation is captured when the value is produced, never reconstructed later from the workbook.
    One current row per (workbook, sheet, cell); `history` keeps every previous state (AI result, edits, flags)."""

    __tablename__ = "copilot_cell_provenance"
    id: Mapped[uuid.UUID] = _pk()  # stable_id("cell_provenance", workbook_id, sheet, cell)
    workbook_id: Mapped[uuid.UUID] = _fk("copilot_workbooks.id")
    sheet_name: Mapped[str] = mapped_column(Text)
    cell_address: Mapped[str] = mapped_column(String(16))
    requirement_id: Mapped[uuid.UUID | None] = _fk("copilot_requirements.id", True, "SET NULL")
    answer_id: Mapped[uuid.UUID | None] = _fk("copilot_answers.id", True, "SET NULL")
    field_name: Mapped[str | None] = mapped_column(String(64))  # e.g. quantity / location_quantity / revision_quantity
    value: Mapped[dict | None] = mapped_column(JSONB)  # current {value, unit} (engineer edit wins); None = no value
    original_ai_value: Mapped[dict | None] = mapped_column(JSONB)  # the Copilot's value, never overwritten by edits
    fill_method: Mapped[str] = mapped_column(String(16))  # extracted | calculated | aggregated | inferred | manual |
    #                                                       not_found (mapping in ruleset copilot_viewer)
    status: Mapped[str] = mapped_column(String(16), index=True)  # answer status (supported .. approved/rejected)
    evidence_ids: Mapped[list] = _json(list)  # copilot_answer_evidence ids frozen at fill time
    calculation: Mapped[dict | None] = mapped_column(JSONB)  # {expression, inputs:[{name, value, unit, evidence_id}]}
    validation: Mapped[dict] = _json(dict)  # {unit_check, source_support, arithmetic_check, ...: passed|failed|n/a}
    model: Mapped[dict] = _json(dict)  # {provider, model_name, run_id, prompt_versions}
    review: Mapped[dict] = _json(dict)  # {decision, reviewer, comment, at}
    dependents: Mapped[list] = _json(list)  # [{sheet, cell, formula, reason}] cells whose formulas use this cell
    needs_recheck: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # a precedent changed
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    history: Mapped[list] = _json(list)  # [{version, at, actor, action, value, status, comment}]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())
    __table_args__ = (UniqueConstraint("workbook_id", "sheet_name", "cell_address"),)


class AgentMemoryEntry(Base):
    """Long-term agent memory (eidos.memory): one short note on HOW to find or read things in a scope - never a fact
    used as an answer (answers always come from cited document evidence). Rendered read-only into the agents'
    /memories/<scope_kind>/AGENTS.md. Scopes: pack (document_id), template (workbook header signature), user (user
    key), global ("global"), thread (chat session id: running conversation summary).
    Lifecycle: proposed (agent / rule) -> active (HITL-confirmed or admin-approved) | rejected; active -> disabled."""

    __tablename__ = "agent_memory_entries"
    id: Mapped[uuid.UUID] = _pk()  # stable_id("agent_memory", scope_kind, scope_key, topic, normalized content)
    scope_kind: Mapped[str] = mapped_column(String(16), index=True)  # pack | template | user | global | thread
    scope_key: Mapped[str] = mapped_column(String(128), index=True)
    topic: Mapped[str] = mapped_column(String(64), default="general", server_default="general")
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), index=True, default="proposed")  # proposed|active|rejected|disabled
    source: Mapped[dict] = _json(dict)  # {kind: agent_proposal|hitl_schema|hitl_correction|alias|admin|system|
    #                                     conversation, refs:{...}, reason_code?}
    created_by: Mapped[str | None] = mapped_column(String(128))
    reviewed_by: Mapped[str | None] = mapped_column(String(128))
    review_comment: Mapped[str | None] = mapped_column(Text)
    hits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # times the same note was proposed
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    history: Mapped[list] = _json(list)  # [{version, at, actor, action, status, content?, comment?}]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now())
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_agent_memory_scope_status", "scope_kind", "scope_key", "status"),)


# ----------------------------------------------------------------------------------------------------------
# Usage telemetry (eidos.usage): append-only, written by the failure-proof recorder, read by /api/usage/*
# ----------------------------------------------------------------------------------------------------------
class UsageEvent(Base):
    """One usage event: a model call (llm_call / embedding), a retrieval channel run, a cache lookup, an agent step
    ... (kind). Never updated or deleted by the app; ids are plain strings (no foreign keys) so deleting a chat or a
    run never touches telemetry. Contract: docs/USAGE_CONTRACTS.md."""

    __tablename__ = "usage_events"
    id: Mapped[uuid.UUID] = _pk()
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    kind: Mapped[str] = mapped_column(String(24), index=True)  # llm_call | embedding | retrieval | cache | agent_step
    source: Mapped[str | None] = mapped_column(String(16))  # chat | copilot | pipeline | admin | api | None
    role: Mapped[str | None] = mapped_column(String(32))  # reasoning | vision | verifier | classifier | embedding ...
    provider: Mapped[str | None] = mapped_column(String(64))  # provider key (default_llm, colqwen, ...)
    model: Mapped[str | None] = mapped_column(String(160))
    name: Mapped[str | None] = mapped_column(String(64))  # retrieval channel / tool / cache name / call site
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    count: Mapped[int | None] = mapped_column(Integer)  # results returned / vectors / texts embedded
    ok: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    error: Mapped[str | None] = mapped_column(Text)
    chat_id: Mapped[str | None] = mapped_column(String(64))
    message_id: Mapped[str | None] = mapped_column(String(64), index=True)
    run_id: Mapped[str | None] = mapped_column(String(64))
    version_id: Mapped[str | None] = mapped_column(String(64))
    extra: Mapped[dict] = _json(dict)
    __table_args__ = (Index("ix_usage_events_kind_at", "kind", "at"),)
