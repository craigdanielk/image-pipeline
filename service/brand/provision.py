"""Turns a committed brand manifest (cs-brand-manifest-v1) into the brand system a workspace enforces.

Operator/deployment code behind scripts/ops/provision_brand.py; no HTTP route reaches it. Everything is derived from the
manifest and its files (ids are uuid5), so applying the same manifest twice changes nothing. Files are read and checked,
and every template is rendered once with sample copy, before a byte is uploaded.
"""
from __future__ import annotations

import hashlib
import io
import json
import uuid
from pathlib import Path

from PIL import Image

from ..composition import fontinfo
from ..composition.errors import CompositionError
from ..composition.renderer import MAX_SOURCE_EDGE
from ..errors import ServiceError
from ..postrun import template_preview
from ..requests.canonical import artifact_preimage, canonical_bytes, jcs_sha256
from ..requests.contracts import validate
from . import visual_system
from .errors import InputRefusal
from .mos_brandkit import slug

_NS = uuid.UUID("7d0c3f52-6a0e-4f0b-9a53-0b5e2d284100")
_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
MAX_FILE_BYTES = 45_000_000


def _refuse(message: str, path: str = "/assets"):
    raise InputRefusal("brand_system_invalid", message, [path])


def _u5(*parts: str) -> str:
    return str(uuid.uuid5(_NS, "|".join(parts)))


def _read(root: Path, asset: dict) -> dict:
    """Bytes and measured facts of one declared file. The declaration must match the file exactly."""
    path = (root / asset["file"]).resolve()
    if not path.is_relative_to(root.resolve()):
        _refuse(f"{asset['id']}: {asset['file']} is outside the manifest folder")
    if not path.is_file():
        _refuse(f"{asset['id']}: {asset['file']} does not exist")
    data = path.read_bytes()
    if not 0 < len(data) <= MAX_FILE_BYTES:
        _refuse(f"{asset['id']}: file size {len(data)} is not accepted")
    if hashlib.sha256(data).hexdigest() != asset["sha256"]:
        _refuse(f"{asset['id']}: sha256 of {asset['file']} differs from the manifest")
    is_font = asset["mime_type"] in visual_system.SFNT
    if is_font != (asset["role"] == "font"):
        _refuse(f"{asset['id']}: a {asset['role']} cannot be {asset['mime_type']}")
    width = height = None
    if is_font:
        try:
            fontinfo.inspect(data)
        except CompositionError as err:
            _refuse(f"{asset['id']}: {err.message}")
    else:
        try:
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                (width, height), fmt = im.size, im.format
        except Exception:
            _refuse(f"{asset['id']}: {asset['file']} is not a readable image")
        if _FORMATS.get(fmt) != asset["mime_type"]:
            _refuse(f"{asset['id']}: {asset['file']} is {fmt}, the manifest says {asset['mime_type']}")
        if max(width, height) > MAX_SOURCE_EDGE:
            _refuse(f"{asset['id']}: longest edge {max(width, height)}px is over {MAX_SOURCE_EDGE}px")
    return {"data": data, "width": width, "height": height}


def _rights(workspace_id: str, asset: dict, declared: dict) -> dict:
    out = {**declared, "receipt_id": _u5("rights", workspace_id, asset["id"], asset["sha256"], jcs_sha256(declared)),
           "revision": 1, "evidence": []}
    return {**out, "sha256": jcs_sha256(out)}


def build(manifest_path: str | Path, workspace_id: str) -> tuple[dict, list[dict]]:
    """(cs-brand-system-v1 document, files). Raises InputRefusal naming what is wrong; touches nothing."""
    workspace_id = str(uuid.UUID(workspace_id))
    path = Path(manifest_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    validate(manifest, "cs-brand-manifest-v1")
    ids = [a["id"] for a in manifest["assets"]]
    if len(set(ids)) != len(ids):
        _refuse("asset ids must be unique")
    files, refs, records, style_set = [], {}, [], []
    for a in manifest["assets"]:
        found = _read(path.parent, a)
        # The content is part of the id: a changed file is a new asset and the old one stays readable for old runs.
        ref = {"authority": "creative-studio", "workspace_id": workspace_id,
               "asset_id": _u5("asset", workspace_id, a["id"], a["sha256"]),
               "asset_version_id": _u5("asset-version", workspace_id, a["id"], a["sha256"]), "revision": 1,
               "sha256": a["sha256"], "mime_type": a["mime_type"]}
        refs[a["id"]] = ref
        files.append({"asset_id": ref["asset_id"], "asset_version_id": ref["asset_version_id"],
                      "label": f"Brand {a['role'].replace('_', ' ')}: {a['id']}", "sha256": a["sha256"],
                      "mime_type": a["mime_type"], "size_bytes": len(found["data"]), "width": found["width"],
                      "height": found["height"], "data": found["data"]})
        records.append({"ref": ref, "name": a["id"], "size_bytes": len(found["data"]), "width_px": found["width"],
                        "height_px": found["height"], "duration_ms": None,
                        "rights": _rights(workspace_id, a, a.get("rights") or manifest["rights"]), "origin": "upload",
                        "source_url": None, "captured_at": None, "parent_assets": []})
        style_set.append({"id": a["id"], "role": a["role"], "asset": ref, "ad_safe": a["ad_safe"],
                          "allowed_uses": a["allowed_uses"], "default": a.get("default", False),
                          "caption": a.get("caption"), "tags": a.get("tags") or {"offers": [], "angles": [], "formats": []}})

    roles = {a["id"]: a["role"] for a in manifest["assets"]}

    def named(asset_id: str, role: str) -> dict:
        if roles.get(asset_id) != role:
            _refuse(f"{asset_id!r} is not a {role} asset of this manifest", f"/{role}s")
        return refs[asset_id]
    document = {
        "schema_version": "cs-brand-system-v1", "workspace_id": workspace_id, "manifest_sha256": jcs_sha256(manifest),
        "brand_name": manifest["brand_name"], "assets": records, "style_set": style_set,
        "logos": [{**{k: v for k, v in l.items() if k != "asset_id"}, "id": l["asset_id"],
                   "asset": named(l["asset_id"], "logo"), "allow_crop": False, "allow_distort": False}
                  for l in manifest["logos"]],
        "palette": manifest["palette"],
        "typography": [{"id": slug(f"{f['role']}-{f['family']}"), "family": f["family"], "role": f["role"],
                        "font_assets": [named(i, "font") for i in f["asset_ids"]], "weights": f["weights"],
                        "fallback_family": None} for f in manifest["fonts"]],
        "templates": [{**t, "sha256": visual_system.template_sha256(t)} for t in manifest["templates"]],
        "visual_policy": manifest["visual_policy"]}
    document["sha256"] = jcs_sha256(document)
    validate(document, "cs-brand-system-v1")
    return document, files


def check(document: dict, files: list[dict], package: dict | None = None) -> dict[str, bytes]:
    """Every rule the brand system must satisfy, including one sample render per template and canvas. Returns the
    renders by "<template>-<canvas>"; empty when logo, fonts or palette are left to the imported package (their bytes are
    not in the manifest, so there is nothing to render here)."""
    system = visual_system.from_document(document)
    visual_system.check_declaration(system, package)
    if not (system["logos"] and system["typography"] and system["palette"]):
        return {}
    look = visual_system.effective_package(package or template_preview.stub_package(document), system)
    blobs, out = {f["asset_version_id"]: f["data"] for f in files}, {}
    for t in system["templates"]:
        for canvas in t["canvases"]:
            try:
                out[f"{t['id']}-{canvas.replace(':', 'x')}"] = template_preview.preview(system, t, canvas, blobs, look)
            except CompositionError as err:
                _refuse(f"template {t['id']} does not render at {canvas}: {err.code}: {err.message}", "/templates")
    return out


def storage_key(environment_id: str, workspace_id: str, f: dict) -> str:
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "font/ttf": "ttf", "font/otf": "otf"}
    return "/".join([environment_id, workspace_id, f["asset_id"], f["asset_version_id"],
                     f"{f['sha256']}.{ext[f['mime_type']]}"])


def upload(store, environment_id: str, workspace_id: str, files: list[dict]) -> None:
    """Store every file at its exact key. Storage never overwrites, so an existing object must hold the same bytes."""
    for f in files:
        key = storage_key(environment_id, workspace_id, f)
        try:
            store.put(key, f["data"], f["mime_type"])
        except ServiceError as put_error:
            try:
                existing = store.get(key)
            except ServiceError:
                raise put_error from None
            if hashlib.sha256(existing).hexdigest() != f["sha256"]:
                raise ServiceError(409, "storage_object_differs", f["label"]) from None


def apply(cur, *, environment_id: str, document: dict, files: list[dict], applied_by: str) -> dict:
    rows = [{k: v for k, v in f.items() if k != "data"} for f in files]
    cur.execute("select * from public.cs_provision_brand_system(%s, %s, %s::jsonb, %s, %s::jsonb, %s)",
                (document["workspace_id"], environment_id, json.dumps(document),
                 canonical_bytes(artifact_preimage(document)).decode(), json.dumps(rows), applied_by))
    revision, sha, changed = cur.fetchone()
    return {"revision": revision, "sha256": sha, "changed": changed}
