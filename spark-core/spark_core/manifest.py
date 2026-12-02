"""Workspace-relative asset catalog. Call save() to commit in-memory edits."""
import hashlib
import json
import warnings
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Tuple

from PIL import Image

from ._storage import atomic_write, json_bytes

GATE_STATUSES = ("PASS", "WARN", "BLOCKED", "UNVERIFIED")
_UNSET = object()


class ControlledVocab:
    def __init__(self, allowed: Dict[str, List[str]]):
        self._allowed = {}
        for key, values in allowed.items():
            if not isinstance(key, str) or not isinstance(values, list) or not all(
                isinstance(v, str) for v in values
            ):
                raise ValueError("Expected an allowlist of strings for each tag key")
            self._allowed[key] = tuple(dict.fromkeys(values))

    def validate(self, tags: Dict[str, Any], strict: bool = True) -> Tuple[Dict[str, List[str]], List[str]]:
        """Return accepted values and diagnostics. Lenient mode silently drops unknown tags."""
        clean, errors = {}, []
        if not isinstance(tags, dict):
            return {}, ["tags must be an object"]
        for key, values in tags.items():
            if key not in self._allowed:
                if strict:
                    errors.append(f"Unknown tag key: {key}")
                continue
            if isinstance(values, str):
                values = [values]
            if not isinstance(values, list):
                errors.append(f"{key}: expected string or list")
                continue
            accepted = []
            for value in values:
                if not isinstance(value, str) or value not in self._allowed[key]:
                    if strict:
                        errors.append(f"{key}: disallowed value {value!r}")
                elif value not in accepted:
                    accepted.append(value)
            if accepted:
                clean[key] = accepted
        return clean, errors

    def to_dict(self):
        return {k: list(v) for k, v in self._allowed.items()}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_dominant_colors(path, max_colors=5):
    """Return the most frequent median-cut colors of a bounded pixel sample."""
    if not 1 <= max_colors <= 256:
        raise ValueError("max_colors must be between 1 and 256")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                image.thumbnail((64, 64), Image.Resampling.NEAREST)
                rgba = image.convert("RGBA")
        pixels = [p[:3] for p in rgba.getdata() if p[3] >= 32]
        sample = rgba.convert("RGB")
        if pixels:
            sample = Image.new("RGB", (len(pixels), 1))
            sample.putdata(pixels)
        indexed = sample.quantize(colors=max_colors, method=Image.Quantize.MEDIANCUT)
        palette = indexed.getpalette()
        counts = sorted(indexed.getcolors(), key=lambda pair: (-pair[0], pair[1]))
        return list(dict.fromkeys("#" + bytes(palette[i*3:i*3+3]).hex() for _, i in counts))
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        return []


def inspect_media_file(path: Path, *, include_library=False, workspace_root=None) -> Dict[str, Any]:
    """Inspect media. Opt into palette, folder and timestamps for a library view."""
    path = Path(path)
    if workspace_root is not None:
        path = Path(workspace_root) / path
        parent = path.resolve().relative_to(Path(workspace_root).resolve()).parent
        return _inspect(path, parent, {}, include_library)
    parent = path.parent
    if path.is_absolute():
        try:
            parent = parent.relative_to(Path.cwd())
        except ValueError:
            parent = Path(".")
    return _inspect(path, parent, {}, include_library)


def _inspect(path, parent, old, include_library=True):
    path = Path(path)
    ext = path.suffix.lower()
    info = dict(exists=path.is_file(), bytes=0, sha256=None, sha256_short=None,
                width=None, height=None, format=ext[1:].upper() or None, ext=ext)
    if include_library:
        info.update(folder="" if parent == Path(".") else parent.as_posix(),
                    mtime_ts=None, mtime_iso=None, dominant_colors=[])
    if info["exists"]:
        digest = sha256_file(path)
        stat = path.stat()
        info.update(bytes=stat.st_size, sha256=digest, sha256_short=digest[:12])
        if include_library:
            info.update(mtime_ts=stat.st_mtime,
                        mtime_iso=datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat())
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(path) as image:
                    width, height = image.size
                    fmt = image.format
                    image.verify()
                info.update(width=width, height=height, format=fmt)
                if not include_library:
                    return info
                cached = old.get("dominant_colors")
                if old.get("sha256") == digest and isinstance(cached, list) and cached:
                    info["dominant_colors"] = cached.copy()
                else:
                    info["dominant_colors"] = extract_dominant_colors(path)
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError,
                Image.DecompressionBombWarning):
            pass
    return info


class ProjectManifest:
    def __init__(self, workspace_root: Path, manifest_path: Path, vocab: ControlledVocab):
        self.workspace_root = Path(workspace_root).resolve()
        self.manifest_path = self.workspace_root / manifest_path
        self.vocab = vocab
        self._assets = {}

    def _id(self, path):
        candidate = Path(path)
        if not str(path) or ".." in candidate.parts or (PureWindowsPath(path).drive and not candidate.is_absolute()):
            raise ValueError(f"Invalid asset path: {path}")
        rel = (self.workspace_root / candidate).resolve().relative_to(self.workspace_root)
        if rel == Path("."):
            raise ValueError("Expected a workspace file")
        return rel.as_posix()

    def _validated(self, record):
        clean, errors = self.vocab.validate(record["tags"])
        if errors:
            raise ValueError(", ".join(errors))
        record["tags"] = clean
        if record["gate_status"] not in GATE_STATUSES:
            raise ValueError("Invalid gate_status")
        for field in ("provenance", "metadata"):
            if not isinstance(record[field], dict):
                raise ValueError(f"{field} must be an object")
        if not isinstance(record["provenance"].get("params"), dict):
            raise ValueError("provenance.params must be an object")
        if record.get("compare_pair_id") is not None:
            record["compare_pair_id"] = self._id(record["compare_pair_id"])
        json_bytes(record)
        return record

    def upsert_asset(self, asset_id, *, title=None, redacted_title=None, version=None,
                     tags=None, provenance=None, gate_status=None, qa_summary=None,
                     compare_pair_id=_UNSET, preview_url=_UNSET, metadata=None):
        """Refresh measured fields. Omitted fields retain their previous values."""
        key = self._id(asset_id)
        old = self._assets.get(key, {})
        info = _inspect(self.workspace_root / key, Path(key).parent, old)
        if not info.pop("exists"):
            raise FileNotFoundError(key)
        record = dict(asset_id=key, rel_path=key, title=Path(key).stem, redacted_title="",
                      version="1", tags={}, gate_status="UNVERIFIED", qa_summary={},
                      compare_pair_id=None, preview_url=None, metadata={})
        record.update(deepcopy(old))
        if old.get("sha256") != info["sha256"] or (version is not None and old.get("version") != version):
            record.update(gate_status="UNVERIFIED", qa_summary={})
        record.update(info)
        fields = dict(title=title, redacted_title=redacted_title, version=version, tags=tags,
                      gate_status=gate_status, qa_summary=qa_summary, metadata=metadata)
        record.update({k: deepcopy(v) for k, v in fields.items() if v is not None})
        if compare_pair_id is not _UNSET:
            record["compare_pair_id"] = compare_pair_id
        if preview_url is not _UNSET:
            record["preview_url"] = preview_url
        origin = dict(source="", script="", params={})
        origin.update(old.get("provenance", {}))
        if provenance is not None:
            if not isinstance(provenance, dict):
                raise ValueError("provenance must be an object")
            origin.update(deepcopy(provenance))
        if provenance is None or "updated_at" not in provenance:
            origin["updated_at"] = datetime.now(timezone.utc).isoformat()
        record["provenance"] = origin
        self._assets[key] = self._validated(record)
        return deepcopy(record)

    def update_gate_status(self, asset_id, gate_status, qa_summary):
        key = self._id(asset_id)
        record = dict(self._assets[key], gate_status=gate_status, qa_summary=deepcopy(qa_summary))
        self._assets[key] = self._validated(record)
        return deepcopy(record)

    def get(self, asset_id):
        return deepcopy(self._assets.get(self._id(asset_id)))

    def search(self, query="", tags=None, gate_status=None, limit=200):
        """Substring search, with AND across facets and OR within each facet."""
        if limit < 0:
            raise ValueError("limit must be nonnegative")
        filters, errors = self.vocab.validate({} if tags is None else tags)
        if errors:
            return []
        needle = query.casefold()
        hits = []
        for key, row in sorted(self._assets.items()):
            if len(hits) >= limit:
                break
            if gate_status and row["gate_status"] != gate_status:
                continue
            if any(not set(values).intersection(row["tags"].get(k, [])) for k, values in filters.items()):
                continue
            words = [key, row["title"], row["redacted_title"], *(v for vs in row["tags"].values() for v in vs)]
            if any(needle in word.casefold() for word in words if isinstance(word, str)):
                hits.append(deepcopy(row))
        return hits

    def list_facets(self):
        """Observed counts keyed by tag category and value."""
        counts = {k: {} for k in self.vocab.to_dict()}
        for row in self._assets.values():
            for key, values in row["tags"].items():
                for value in values:
                    counts[key][value] = counts[key].get(value, 0) + 1
        return counts

    def to_dict(self, redacted: bool = False):
        rows = [deepcopy(self._assets[k]) for k in sorted(self._assets)]
        if redacted:
            for row in rows:
                row["title"] = row.get("redacted_title") or row["title"]
        return dict(assets=rows, vocab=self.vocab.to_dict(), redacted=redacted)

    def save(self):
        atomic_write(self.manifest_path, json_bytes(self.to_dict()))

    def load(self):
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        assets = {}
        for row in data["assets"]:
            key = self._id(row["asset_id"])
            if key in assets or key != row["asset_id"] or key != row["rel_path"]:
                raise ValueError(f"Inconsistent asset ID: {key}")
            assets[key] = self._validated(row)
        self._assets = assets
        return self
