"""Eidos API v1 (FastAPI): uploads, processing jobs, page images, knowledge graph and an OpenAI-compatible chat
model for the Open WebUI frontend. Contract: docs/FRONTEND_CONTRACTS.md. Run with `uv run eidos api`."""

from eidos.api.app import create_app

__all__ = ["create_app"]
