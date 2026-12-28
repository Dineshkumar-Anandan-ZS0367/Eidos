"""Read-only deepagents backend over rendered memory files (eidos.memory.service.render). Contract:
docs/MEMORY_CONTRACTS.md (A.1).

MemoryFilesBackend(files) serves {"/memories/<kind>/AGENTS.md": text, ...} to the Evidence agent:
- ls / read / glob / grep / download_files work over the rendered files;
- write / edit / delete / upload_files always return an error result (memory changes only through
  eidos.memory.service: proposals, HITL notes, admin review).

The backend is meant to sit behind a CompositeBackend route, which strips the route prefix before calling it
("/memories/pack/AGENTS.md" arrives as "/pack/AGENTS.md") and puts it back on returned paths:

    CompositeBackend(default=StateBackend(), routes={MEMORY_ROUTE: MemoryFilesBackend(files)})

Paths are accepted in both forms (with or without the route prefix); returned paths are route-relative.
"""

from __future__ import annotations

from typing import Any

from deepagents.backends.protocol import (
    BackendProtocol,
    DeleteResult,
    EditResult,
    FileDownloadResponse,
    FileInfo,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.utils import create_file_data, grep_matches_from_files, slice_read_response

MEMORY_ROUTE = "/memories/"
READ_ONLY = "memory files are read-only"


class MemoryFilesBackend(BackendProtocol):
    """deepagents BackendProtocol over a fixed {path: text} mapping (read-only)."""

    def __init__(self, files: dict[str, str], route: str = MEMORY_ROUTE):
        self.route = route if route.endswith("/") else route + "/"
        self._files: dict[str, Any] = {self._key(p): create_file_data(str(t)) for p, t in (files or {}).items()}

    # -- paths
    def _key(self, path: str | None) -> str:
        """Route-relative absolute path ("/memories/pack/AGENTS.md" and "/pack/AGENTS.md" -> "/pack/AGENTS.md")."""
        p = "/" + str(path or "/").lstrip("/")
        root = self.route.rstrip("/")
        if p == root:
            return "/"
        if p.startswith(self.route):
            p = "/" + p[len(self.route):]
        return p

    @property
    def paths(self) -> list[str]:
        return sorted(self._files)

    # -- reads
    def ls(self, path: str) -> LsResult:
        base = self._key(path)
        base = base if base.endswith("/") else base + "/"
        infos: list[FileInfo] = []
        dirs: set[str] = set()
        for k, fd in self._files.items():
            if not k.startswith(base):
                continue
            rel = k[len(base):]
            if "/" in rel:
                dirs.add(base + rel.split("/")[0] + "/")
                continue
            infos.append({"path": k, "is_dir": False, "size": len(fd["content"].encode("utf-8")),
                          "modified_at": fd.get("modified_at", "")})
        infos.extend(FileInfo(path=d, is_dir=True, size=0, modified_at="") for d in sorted(dirs))
        infos.sort(key=lambda x: x.get("path", ""))
        return LsResult(entries=infos)

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        fd = self._files.get(self._key(file_path))
        if fd is None:
            return ReadResult(error=f"File '{file_path}' not found")
        return slice_read_response(fd, offset, limit)

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None, *,
             max_count: int | None = None) -> GrepResult:
        return grep_matches_from_files(self._files, pattern, self._key(path) if path is not None else "/", glob,
                                       max_count=max_count)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        from deepagents.backends.utils import InvalidGlobPatternError, _glob_search_files

        try:
            res = _glob_search_files(self._files, pattern, self._key(path) if path is not None else None)
        except InvalidGlobPatternError as e:
            return GlobResult(error=str(e))
        if res == "No files found":
            return GlobResult(matches=[])
        out: list[FileInfo] = []
        for p in res.split("\n"):
            fd = self._files.get(p)
            out.append({"path": p, "is_dir": False, "size": len(fd["content"].encode("utf-8")) if fd else 0,
                        "modified_at": fd.get("modified_at", "") if fd else ""})
        return GlobResult(matches=out)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        out = []
        for p in paths:
            fd = self._files.get(self._key(p))
            if fd is None:
                out.append(FileDownloadResponse(path=p, content=None, error="file_not_found"))
            else:
                out.append(FileDownloadResponse(path=p, content=fd["content"].encode("utf-8"), error=None))
        return out

    # -- writes: always refused
    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(error=f"Error: {READ_ONLY}; cannot write '{file_path}'")

    def edit(self, file_path: str, old_string: str, new_string: str,
             replace_all: bool = False) -> EditResult:
        return EditResult(error=f"Error: {READ_ONLY}; cannot edit '{file_path}'")

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(error=f"Error: {READ_ONLY}; cannot delete '{file_path}'")

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(path=p, error="permission_denied") for p, _ in files]


def memory_backend(files: dict[str, str]):
    """The agent's backend: in-state scratch space (StateBackend) + the read-only memory files under /memories/."""
    from deepagents.backends import CompositeBackend, StateBackend

    return CompositeBackend(default=StateBackend(), routes={MEMORY_ROUTE: MemoryFilesBackend(files)})


__all__ = ["MEMORY_ROUTE", "MemoryFilesBackend", "memory_backend"]
