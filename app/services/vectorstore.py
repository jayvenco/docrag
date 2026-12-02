"""Minimal Qdrant REST client (no gRPC/numpy dependencies)."""

from __future__ import annotations

import struct
from pathlib import Path

import httpx

from app.config import settings as env
from app.services import settings_store

MAGIC = b"DRV1"


class VectorStoreError(Exception):
    pass


class Qdrant:
    def __init__(self, url: str | None = None, api_key: str | None = None, collection: str | None = None):
        self.url = (url or settings_store.get("qdrant_url")).rstrip("/")
        key = api_key if api_key is not None else settings_store.get("qdrant_api_key")
        self.headers = {"api-key": key} if key else {}
        self.collection = collection or env.qdrant_collection

    def _req(self, method: str, path: str, timeout: float = 30, **kw) -> dict:
        try:
            r = httpx.request(method, f"{self.url}{path}", headers=self.headers, timeout=timeout, **kw)
        except httpx.HTTPError as exc:
            raise VectorStoreError(f"Qdrant is unreachable at {self.url} ({exc.__class__.__name__})") from None
        if r.status_code == 404:
            raise KeyError(path)
        if r.status_code >= 400:
            raise VectorStoreError(f"Qdrant HTTP {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else {}

    # Collection ------------------------------------------------------------
    def status(self) -> dict:
        try:
            self._req("GET", "/collections", timeout=4)
        except (VectorStoreError, KeyError) as exc:
            return {"ok": False, "url": self.url, "error": str(exc)}
        info = self.collection_info()
        return {"ok": True, "url": self.url, "collection": self.collection, **(info or {"exists": False})}

    def collection_info(self) -> dict | None:
        try:
            res = self._req("GET", f"/collections/{self.collection}", timeout=5)["result"]
        except KeyError:
            return None
        vectors = res.get("config", {}).get("params", {}).get("vectors", {})
        return {"exists": True, "points": res.get("points_count") or 0, "vector_size": vectors.get("size")}

    def ensure_collection(self, size: int) -> None:
        info = self.collection_info()
        if info and info.get("vector_size") == size:
            return
        if info:
            self.drop_collection()
        self._req("PUT", f"/collections/{self.collection}",
                  json={"vectors": {"size": size, "distance": "Cosine"}, "on_disk_payload": True})
        for field in ("project_id", "document_id"):
            self._req("PUT", f"/collections/{self.collection}/index?wait=true",
                      json={"field_name": field, "field_schema": "integer"})

    def drop_collection(self) -> None:
        try:
            self._req("DELETE", f"/collections/{self.collection}")
        except KeyError:
            pass

    # Points ----------------------------------------------------------------
    def upsert(self, points: list[dict]) -> None:
        if points:
            self._req("PUT", f"/collections/{self.collection}/points?wait=true", json={"points": points}, timeout=120)

    def delete_by(self, field: str, value: int) -> None:
        try:
            self._req("POST", f"/collections/{self.collection}/points/delete?wait=true",
                      json={"filter": {"must": [{"key": field, "match": {"value": value}}]}})
        except KeyError:
            pass

    def search(self, vector: list[float], project_id: int, limit: int = 20) -> list[tuple[int, float]]:
        flt = {"must": [{"key": "project_id", "match": {"value": project_id}}]}
        try:
            res = self._req("POST", f"/collections/{self.collection}/points/query",
                            json={"query": vector, "limit": limit, "with_payload": False, "filter": flt})
            points = res.get("result", {}).get("points", [])
        except KeyError:
            if not self.collection_info():
                return []
            # Qdrant < 1.10 has no query API
            res = self._req("POST", f"/collections/{self.collection}/points/search",
                            json={"vector": vector, "limit": limit, "with_payload": False, "filter": flt})
            points = res.get("result", [])
        return [(int(p["id"]), float(p["score"])) for p in points]

    # Export / import (backups) --------------------------------------------
    # A compact, Qdrant-version-independent dump: header + (id, project_id, document_id, float32 vector)
    # records. Much smaller than a Qdrant snapshot, which contains preallocated segment files.
    def export_points(self, dest: Path) -> int:
        info = self.collection_info()
        if not info:
            return 0
        dim = int(info["vector_size"])
        count, offset = 0, None
        rec = struct.Struct(f"<qqq{dim}f")
        with dest.open("wb") as fh:
            fh.write(MAGIC + struct.pack("<I", dim))
            while True:
                body = {"limit": 512, "with_payload": ["project_id", "document_id"], "with_vector": True}
                if offset is not None:
                    body["offset"] = offset
                path = f"/collections/{self.collection}/points/scroll"
                res = self._req("POST", path, json=body, timeout=120)["result"]
                for pt in res.get("points", []):
                    vec = pt["vector"]
                    if isinstance(vec, dict):  # named vectors are not used, but be tolerant
                        vec = next(iter(vec.values()))
                    pl = pt.get("payload") or {}
                    fh.write(rec.pack(int(pt["id"]), int(pl.get("project_id", 0)), int(pl.get("document_id", 0)), *vec))
                    count += 1
                offset = res.get("next_page_offset")
                if offset is None:
                    break
        return count

    def import_points(self, path: Path, batch: int = 256) -> int:
        with path.open("rb") as fh:
            if fh.read(4) != MAGIC:
                raise VectorStoreError("Unknown vector dump format")
            (dim,) = struct.unpack("<I", fh.read(4))
            rec = struct.Struct(f"<qqq{dim}f")
            self.drop_collection()
            self.ensure_collection(dim)
            total, points = 0, []
            while chunk := fh.read(rec.size):
                if len(chunk) < rec.size:
                    break
                vals = rec.unpack(chunk)
                points.append({"id": vals[0], "vector": list(vals[3:]),
                               "payload": {"project_id": vals[1], "document_id": vals[2]}})
                if len(points) >= batch:
                    self.upsert(points)
                    total += len(points)
                    points = []
            if points:
                self.upsert(points)
                total += len(points)
        return total
