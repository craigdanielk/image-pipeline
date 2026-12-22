"""Renders each brand template once with sample copy, so a logo that is too small, a font of the wrong weight or a slot
that cannot hold one short line is found when the brand is provisioned, not after a picture was paid for."""
from __future__ import annotations

import hashlib
import io

from PIL import Image

from ..composition import fontinfo
from ..composition.assets import MemoryAssetSource
from ..composition.canonical import artifact_sha256
from ..composition.errors import CompositionError
from ..composition.renderer import render_artboard
from ..composition.validate import validate_composition
from . import layout, template_layout

CANVASES = {"1:1": ("square_1080", 1080, 1080), "4:5": ("portrait_1080x1350", 1080, 1350),
            "9:16": ("story_1080x1920", 1080, 1920), "16:9": ("landscape_1920x1080", 1920, 1080)}
SAMPLE = {"headline": "Sample", "body": "Sample", "cta": "Sample", "disclaimer": "Sample"}
_AT = "2026-01-01T00:00:00Z"


def stub_package(system_document: dict) -> dict:
    """The smallest valid brand package, for rendering a registry that brings its own logo, fonts and palette."""
    ws, uid, zero = system_document["workspace_id"], layout.u5("preview", "package"), "0" * 64
    guide = {"authority": "brand-ci-studio", "workspace_id": ws, "kind": "brand_guide", "id": uid, "version_id": uid,
             "revision": 1, "sha256": zero}
    return {"schema_version": "brand-package-v1", "id": uid, "version_id": uid, "revision": 1, "workspace_id": ws,
            "created_at": _AT, "created_by": uid, "sha256": zero, "authority": "brand-ci-studio", "brand_id": uid,
            "brand_name": system_document["brand_name"],
            "source": {"bci_version_id": uid, "bci_revision": 1, "document_digest": zero,
                       "document_digest_algorithm": "sha256", "document_jcs_sha256": zero, "approval_receipt_id": uid,
                       "guide_document": guide, "approved_pdf": {"authority": "brand-ci-studio", "workspace_id": ws, "asset_id": uid,
                                        "asset_version_id": uid, "revision": 1, "sha256": zero,
                                        "mime_type": "application/pdf"}, "document_created_by": uid},
            "approval": {"receipt_id": uid, "authority": "brand-ci-studio", "workspace_id": ws, "subject": guide,
                         "decision": "approved", "actor_id": uid, "actor_role": "owner", "approved_at": _AT,
                         "policy_revision": "preview", "sha256": zero},
            "assets": [], "logos": [], "palette": [], "typography": [],
            "imagery": {"principles": [], "reference_assets": [], "prohibited": []},
            "voice": {"principles": ["preview"], "preferred_terms": [], "prohibited_terms": []},
            "usage_rules": [], "unresolved_decisions": []}


def preview(system: dict, template: dict, canvas: str, files: dict[str, bytes], package: dict) -> bytes:
    """PNG bytes. ``files``: asset_version_id -> bytes. ``package``: the effective brand package. Raises
    CompositionError."""
    ws = system["style_set"][0]["asset"]["workspace_id"] if system["style_set"] else package["workspace_id"]
    preset, width, height = CANVASES[canvas]
    source = MemoryAssetSource()
    for item in system["style_set"]:
        source.put(item["asset"], files[item["asset"]["asset_version_id"]])
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "#808080").save(buf, "PNG")
    scene = {"authority": "creative-studio", "workspace_id": ws, "asset_id": layout.u5("preview", "a"),
             "asset_version_id": layout.u5("preview", "v"), "revision": 1,
             "sha256": hashlib.sha256(buf.getvalue()).hexdigest(), "mime_type": "image/png"}
    source.put(scene, buf.getvalue())
    slots = template["slots"]
    copy = {k: [{"id": k, "text": v}] for k, v in SAMPLE.items() if slots[k]}
    fonts = {}
    for name in copy:
        refs = [fa for t in package["typography"] if t["role"] == slots[name]["font_role"] for fa in t["font_assets"]
                if fontinfo.inspect(files[fa["asset_version_id"]]).weight_class == slots[name]["weight"]]
        if not refs:
            raise CompositionError("font_weight_missing", f"{name}: no font file is weight {slots[name]['weight']}")
        fonts[name] = refs[0]
    logo = next(l for l in package["logos"] if l["role"] == slots["logo"]["logo_role"])
    styles = {i["id"]: i["asset"] for i in system["style_set"]}
    palette = {p["token"]: p["hex"].upper() for p in package["palette"]}
    zone = layout.safe_zone_for(preset, width, height)
    sizes = {name: slots[name]["size_ratio"] for name in copy}
    while True:
        layers = template_layout.build_layers(
            template, width=width, height=height, scene=scene, logo=logo["asset"], logo_id=logo["id"], palette=palette,
            fonts=fonts, textures={t["style_id"]: styles[t["style_id"]] for t in template["textures"]}, copy=copy,
            sizes=sizes)
        ref = {"authority": "creative-studio", "workspace_id": ws, "kind": "recipe", "id": layout.u5("preview", "r"),
               "version_id": layout.u5("preview", "rv"), "revision": 1, "sha256": "0" * 64}
        doc = layout.composition_doc(
            workspace_id=ws, run_id="preview", canvas=canvas, created_at=_AT, created_by=layout.u5("preview", "by"),
            recipe=ref, artboard_id="preview", width=width, height=height, layers=layers,
            layout_version=template_layout.TEMPLATE_LAYOUT_VERSION, background=palette[template["background"]])
        doc["sha256"] = artifact_sha256(doc)
        try:
            validate_composition(doc)
            return render_artboard(doc, "preview", brand_package=package, assets=source, safe_zone=zone).data
        except CompositionError as err:
            name = (err.related_ids or [""])[0].split("-")[0]
            nxt = template_layout.smaller(slots[name], sizes[name]) if err.code == "text_overflow" and name in sizes else None
            if nxt is None:
                raise
            sizes[name] = nxt
