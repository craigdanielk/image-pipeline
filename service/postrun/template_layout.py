"""Lays a brand template (brand-system-v1) onto a canvas: every position, size, colour and font comes from the template
and the brand palette, none from a default. Pure; the same inputs give the same layers and so identical bytes.

Order, back to front: background colour, picture, panels, textures, logo, copy. A copy role the template has no slot for
is listed as not rendered, except disclaimers: those are never dropped (visual_system.check_copy refuses earlier).
"""
from __future__ import annotations

import math

from .layout import _text

TEMPLATE_LAYOUT_VERSION = "cs-template-layout-v1"
SHRINK = 0.9                       # a slot whose copy overflows is retried at 90%, down to its own min_size_ratio
SLOTS = ("headline", "body", "cta", "disclaimer")


def slot_copy(template: dict, chosen: dict) -> tuple[dict, list[str]]:
    """({slot: [copy entries]}, ids of picked copy with no slot)."""
    picked = {"headline": [chosen["headline"]], "body": [chosen["body"]], "cta": [chosen["cta"]],
              "disclaimer": list(chosen["disclaimers"])}
    picked = {k: [c for c in v if c] for k, v in picked.items()}
    return ({k: v for k, v in picked.items() if v and template["slots"][k]},
            sorted(c["id"] for k, v in picked.items() for c in v if not template["slots"][k]))


def smaller(slot: dict, ratio: float) -> float | None:
    """The next size to try, or None when the slot is already at its declared minimum."""
    return None if ratio <= slot["min_size_ratio"] else max(slot["min_size_ratio"], ratio * SHRINK)


def _px(box: dict, width: int, height: int) -> tuple[int, int, int, int]:
    """Rounded inwards, so a box declared on the safe-zone edge never lands a pixel outside it."""
    eps = 1e-6
    x0, y0 = math.ceil(box["x"] * width - eps), math.ceil(box["y"] * height - eps)
    x1, y1 = math.floor((box["x"] + box["w"]) * width + eps), math.floor((box["y"] + box["h"]) * height + eps)
    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)


def _layer(lid: str, name: str, kind: str, box: tuple, content: dict, opacity: float = 1, locked: bool = False) -> dict:
    return {"id": lid, "name": name, "type": kind, "order": 0, "locked": locked, "content": content,
            "transform": {"x": box[0], "y": box[1], "width": box[2], "height": box[3], "rotation_deg": 0,
                          "opacity": opacity}}


def _rect(lid: str, name: str, box: tuple, fill: str, radius_ratio: float, opacity: float = 1) -> dict:
    return _layer(lid, name, "shape", box, {
        "shape": "rectangle", "fill": fill, "stroke": None, "stroke_width_px": 0,
        "corner_radius_px": round(min(box[2], box[3]) * radius_ratio)}, opacity)


def build_layers(template: dict, *, width: int, height: int, scene: dict, logo: dict, logo_id: str, palette: dict,
                 fonts: dict, textures: dict, copy: dict, sizes: dict) -> list[dict]:
    """palette: token -> hex. fonts: slot -> asset ref. textures: style id -> asset ref. copy: from slot_copy.
    sizes: slot -> size as a fraction of the canvas width."""
    slots = template["slots"]
    layers = [_layer("scene", "Generated scene", "image", _px(slots["image"]["box"], width, height),
                     {"asset": scene, "fit": slots["image"]["fit"], "crop": None}, locked=True)]
    for p in template["panels"]:
        layers.append(_rect(f"panel-{p['id']}", f"Panel {p['id']}", _px(p["box"], width, height), palette[p["fill"]],
                            p["radius_ratio"], p["opacity"]))
    for i, tex in enumerate(template["textures"], 1):
        layers.append(_layer(f"texture-{i}", f"Texture {tex['style_id']}", "image", _px(tex["box"], width, height),
                             {"asset": textures[tex["style_id"]], "fit": "cover", "crop": None}, tex["opacity"]))
    layers.append(_layer("logo", "Logo", "logo", _px(slots["logo"]["box"], width, height),
                         {"asset": logo, "brand_logo_id": logo_id, "fit": "contain"}))
    for name in SLOTS:
        entries = copy.get(name) or []
        if not entries:
            continue
        slot = slots[name]
        x, y, w, h = _px(slot["box"], width, height)
        if name == "cta":
            layers.append(_rect("cta-bg", "CTA button", (x, y, w, h), palette[slot["fill"]], slot["radius_ratio"]))
        each = h // len(entries)               # several disclaimers share their box evenly
        for i, entry in enumerate(entries):
            lid = name if name != "disclaimer" else f"disclaimer-{i + 1}"
            layer = _text(lid, lid.replace("-", " ").capitalize(), 0, (x, y + i * each, w, each), entry, fonts[name],
                          max(1, round(sizes[name] * width)), slot["weight"], palette[slot["color"]], slot["align"],
                          slot["valign"])
            layer["content"]["style"]["line_height"] = slot["line_height"]
            layers.append(layer)
    for order, layer in enumerate(layers):
        layer["order"] = order
    return layers
