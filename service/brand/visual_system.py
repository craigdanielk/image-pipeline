"""The workspace brand system: what a picture must carry, decided in one place (pure; no database, clock or network).

A workspace declares its look as a ``cs-brand-system-v1`` document (provisioned from a manifest) or, failing that,
through the ``style_set`` / ``templates`` / ``visual_policy`` of its imported BrandPackage. The registry wins. Once a
workspace declares ANY of the three, nothing falls back: a request without usable style references, a template for its
canvas, or a stated model rule is refused with the gap named. A workspace that declares nothing is unchanged here and
reported as not ready by ``readiness``.
"""
from __future__ import annotations

import re
from datetime import datetime

from service.postrun.layout import STORY_SAFE
from service.requests.canonical import jcs_sha256

from .errors import InputRefusal

SOURCE_NONE = {"source": "none", "sha256": None, "style_set": [], "templates": [], "visual_policy": None,
               "palette": [], "logos": [], "typography": [], "assets": []}
# Library pictures are reused in adverts, so they follow the advert rule.
AD_SAFE_USES = ("ad", "library")
READY_CANVASES = ("1:1", "4:5", "9:16")
SFNT = ("font/ttf", "font/otf")
RASTER = ("image/png", "image/jpeg", "image/webp")
TEXT_SLOTS = ("headline", "body", "cta", "disclaimer")


def _refuse(code: str, message: str, path: str):
    raise InputRefusal(code, message, [path])


def template_sha256(template: dict) -> str:
    return jcs_sha256({k: v for k, v in template.items() if k != "sha256"})


# -- resolving what is in force --------------------------------------------------------------------------------------
def from_document(document: dict) -> dict:
    return {"source": "registry", **{k: document[k] for k in SOURCE_NONE if k != "source"}}


def from_package(package: dict, mirrors: list[dict] | None = None) -> dict:
    """The package's own declaration. Its files are Marketing OS assets; ``mirrors`` maps them to Studio copies."""
    if not any(package.get(k) for k in ("style_set", "templates", "visual_policy")):
        return SOURCE_NONE
    local = {(m["source_asset_version_id"], m["source_sha256"]): m["ref"] for m in mirrors or []}

    def studio(ref: dict) -> dict:
        return local.get((ref["asset_version_id"], ref["sha256"]), ref)
    return {"source": "package", "sha256": package["sha256"],
            "style_set": [{**i, "asset": studio(i["asset"])} for i in package.get("style_set") or []],
            "templates": package.get("templates") or [], "visual_policy": package.get("visual_policy"),
            "palette": package["palette"], "logos": package["logos"], "typography": package["typography"],
            "assets": [{**a, "ref": studio(a["ref"])} for a in package["assets"]]}


def declared(system: dict | None) -> bool:
    return bool(system) and bool(system["style_set"] or system["templates"] or system["visual_policy"])


def public_view(system: dict) -> dict:
    return {k: system[k] for k in ("source", "sha256", "style_set", "templates", "visual_policy", "palette")}


def effective_package(package: dict, system: dict) -> dict:
    """The brand package as composition sees it: a registry palette/logo/font declaration replaces the imported one."""
    if system["source"] != "registry":
        return package
    never_drawn = {i["asset"]["asset_version_id"] for i in system["style_set"] if i["role"] in ("style_reference", "template")}
    out = {**package, "assets": package["assets"] + [a for a in system["assets"]
                                                     if a["ref"]["asset_version_id"] not in never_drawn]}
    for key in ("palette", "logos", "typography"):
        if system[key]:
            out[key] = system[key]
    return out


# -- integrity of a declaration (run when it is provisioned or imported) ----------------------------------------------
def _template_problems(t: dict, look: dict, style_set: list[dict]) -> list[str]:
    """What stops template ``t`` being composed with this palette, these logos and these fonts."""
    where, slots, problems = f"template {t['id']}", t["slots"], []
    tokens = {p["token"] for p in look["palette"]}
    logo_roles = {l["role"] for l in look["logos"]}
    weights: dict = {}
    for ty in look["typography"]:
        weights.setdefault(ty["role"], set()).update(ty["weights"])
    roles = {i["id"]: i["role"] for i in style_set}
    if t["sha256"] != template_sha256(t):
        problems.append(f"{where}: sha256 does not match its content")
    colours = [t["background"]] + [p["fill"] for p in t["panels"]]
    boxes = [("image", slots["image"]["box"]), ("logo", slots["logo"]["box"])]
    boxes += [(f"panel {p['id']}", p["box"]) for p in t["panels"]]
    for name in TEXT_SLOTS:
        slot = slots[name]
        if slot is None:
            continue
        boxes.append((name, slot["box"]))
        colours += [slot["color"]] + ([slot["fill"]] if "fill" in slot else [])
        if slot["weight"] not in weights.get(slot["font_role"], ()):
            problems.append(f"{where}: {name} needs font role {slot['font_role']!r} weight {slot['weight']}, "
                            "which typography does not declare")
        if slot["min_size_ratio"] > slot["size_ratio"]:
            problems.append(f"{where}: {name} min_size_ratio is larger than size_ratio")
    if slots["logo"]["logo_role"] not in logo_roles:
        problems.append(f"{where}: no logo with role {slots['logo']['logo_role']!r}")
    for tex in t["textures"]:
        boxes.append((f"texture {tex['style_id']}", tex["box"]))
        if roles.get(tex["style_id"]) != "texture":
            problems.append(f"{where}: {tex['style_id']!r} is not a texture in the style set")
    problems += [f"{where}: colour token {c!r} is not in the palette" for c in sorted(set(colours) - tokens)]
    problems += [f"{where}: {n} box leaves the canvas" for n, b in boxes
                 if b["x"] + b["w"] > 1 + 1e-9 or b["y"] + b["h"] > 1 + 1e-9]
    if "9:16" in t["canvases"]:                # the renderer refuses copy or a logo under the story interface
        lo, hi = STORY_SAFE["top_pct"] / 100, 1 - STORY_SAFE["bottom_pct"] / 100
        problems += [f"{where}: {n} box is outside the 9:16 safe zone ({lo:.2f} to {hi:.2f} of the height)"
                     for n, b in boxes if n in ("logo", *TEXT_SLOTS)
                     and (b["y"] < lo - 1e-9 or b["y"] + b["h"] > hi + 1e-9)]
    return problems


def check_declaration(system: dict, package: dict | None = None) -> None:
    """Cross-field rules a JSON Schema cannot state; raises with every problem listed. ``package`` supplies the
    palette, logos and fonts a registry declaration leaves to the imported brand package."""
    look = effective_package(package, system) if package else system
    problems = []
    for label, ids in (("style_set", [i["id"] for i in system["style_set"]]),
                       ("templates", [t["id"] for t in system["templates"]])):
        problems += [f"{label}: duplicate id {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
    for t in system["templates"]:
        problems += _template_problems(t, look, system["style_set"])
    for use, rule in ((system["visual_policy"] or {}).get("uses") or {}).items():
        if min_references(system, use) > rule["max_references"]:
            problems.append(f"visual_policy: {use} max_references is below its minimum")
    if problems:
        _refuse("brand_system_invalid", "; ".join(problems), "/")


def check_composable(package: dict, system: dict, template: dict) -> None:
    """Before anything is paid for: the look in force now can still carry this template (a later brand import may have
    renamed a colour or dropped a font the registry was relying on)."""
    problems = _template_problems(template, effective_package(package, system), system["style_set"])
    if problems:
        _refuse("brand_system_invalid", "; ".join(problems), "/template_id")


# -- enforcement -----------------------------------------------------------------------------------------------------
def _style_references(system: dict) -> list[dict]:
    return [i for i in system["style_set"] if i["role"] == "style_reference"]


def min_references(system: dict, use: str) -> int:
    policy = system["visual_policy"] or {}
    rule = (policy.get("uses") or {}).get(use) or {}
    stated = rule.get("min_references", policy.get("min_references", 0))
    return max(stated, 1) if _style_references(system) else stated


def policy_for(system: dict, use: str) -> dict:
    rule = ((system["visual_policy"] or {}).get("uses") or {}).get(use)
    if rule is None:
        _refuse("model_policy_required", f"the brand system states no model policy for {use} pictures", "/visual_policy")
    return rule


def model_rule(system: dict, use: str, tier: str) -> dict:
    return policy_for(system, use)[tier]


# Paid placements in Marketing OS's channel names (meta_ads, google_pmax, tiktok_spark, paid_social, ...).
_PAID = re.compile(r"(^|[_,])(ads|paid|pmax|rsa|spark)([_,]|$)|(^|,)google_")


def use_of(stated: str | None, origin_kind: str, formats: list[dict]) -> str:
    """What the picture is for. Unstated means the strictest rule, and a paid placement is an advert whatever the
    request calls it: otherwise naming another use would let a picture that is not ad-safe into an advert."""
    use = stated or ("library" if origin_kind == "marketing-os-library" else "ad")
    paid = next((f["channel"] for f in formats if _PAID.search(f["channel"])), None)
    if paid and use != "ad":
        _refuse("use_channel_mismatch", f"the request says {use}, but {paid} is a paid placement", "/use")
    return use


def usable(item: dict, use: str) -> bool:
    return use in item["allowed_uses"] and (item["ad_safe"] or use not in AD_SAFE_USES)


def _check_rights(system: dict, item: dict, at: str) -> None:
    record = next((a for a in system["assets"] if a["ref"]["asset_version_id"] == item["asset"]["asset_version_id"]), None)
    rights = (record or {}).get("rights")

    def when(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    if rights is None or rights["status"] not in ("permitted", "restricted") or "reference" not in rights["allowed_uses"] \
            or when(rights["valid_from"]) > when(at) or (rights["expires_at"] and when(rights["expires_at"]) <= when(at)):
        _refuse("rights_denied", f"rights on style reference {item['id']} do not cover use as a reference now", "/references")


def check_references(system: dict, use: str, references: list[dict], at: str) -> list[dict]:
    """The style-set entries behind a request's ``role: style`` references; refuses rather than dropping any."""
    by_asset = {(i["asset"]["asset_version_id"], i["asset"]["sha256"]): i for i in system["style_set"]}
    used = []
    for r in references:
        item = by_asset.get((r["asset"]["asset_version_id"], r["asset"]["sha256"]))
        if item is None:
            if r["role"] == "style":
                _refuse("reference_unknown", f"reference {r['id']} is not in the workspace style set", "/references")
            continue                       # the signed-off draft, a product photo: not a style-set asset
        if item["role"] != "style_reference":
            _refuse("reference_unknown", f"{item['id']} is a {item['role']}, not a style reference", "/references")
        if use in AD_SAFE_USES and not item["ad_safe"]:
            _refuse("reference_not_ad_safe", f"{item['id']} may not be used for {use} pictures", "/references")
        if use not in item["allowed_uses"]:
            _refuse("reference_use_not_allowed", f"{item['id']} is not declared for {use} pictures", "/references")
        _check_rights(system, item, at)
        if item["id"] not in {u["id"] for u in used}:
            used.append(item)
    need, most = min_references(system, use), policy_for(system, use)["max_references"]
    if len(used) < need:
        _refuse("references_required", f"{use} pictures need at least {need} style reference(s); the request carries "
                f"{len(used)} and the style set has {sum(usable(i, use) for i in _style_references(system))} usable",
                "/references")
    if len(used) > most:
        _refuse("too_many_references", f"{use} pictures take at most {most} style references, got {len(used)}", "/references")
    return used


def check_template(system: dict, use: str, canvas: str | None, template_id: str | None, sha256: str | None) -> dict | None:
    """The template to compose with. None only when the brand declares none that apply."""
    if template_id is None:
        applies = [t for t in system["templates"] if use in t["uses"]]
        if system["templates"] and (applies or use != "library"):       # a library picture is a photo, not a layout
            offer = sorted(t["id"] for t in applies if canvas in t["canvases"])
            _refuse("template_required", f"the brand declares templates; {use} {canvas} names none "
                    f"({'available: ' + ', '.join(offer) if offer else 'and none is declared for it'})", "/template_id")
        return None
    template = next((t for t in system["templates"] if t["id"] == template_id), None)
    if template is None:
        _refuse("template_unknown", f"template {template_id} is not in the workspace brand system", "/template_id")
    if sha256 is not None and sha256 != template["sha256"]:
        _refuse("source_revision_changed", f"template {template_id} changed since the request chose it", "/template_sha256")
    if use not in template["uses"]:
        _refuse("template_use_not_allowed", f"template {template_id} is not declared for {use} pictures", "/template_id")
    if canvas not in template["canvases"]:
        _refuse("template_canvas_unsupported", f"template {template_id} has no {canvas} canvas", "/template_id")
    return template


def check_copy(template: dict, exact_copy: list[dict]) -> None:
    """Regulated wording is never dropped, so it must have somewhere to go before anything is paid for."""
    if template["slots"]["disclaimer"] is None and any(c["role"] == "disclaimer" for c in exact_copy):
        _refuse("template_slot_missing", f"template {template['id']} has no disclaimer slot for this copy", "/template_id")


# -- readiness -------------------------------------------------------------------------------------------------------
def readiness(system: dict, package: dict | None = None, catalogue: list[dict] | None = None) -> dict:
    """What is declared and every named gap. ``package`` supplies palette/fonts/logo a registry leaves to it."""
    look = effective_package(package, system) if package else system
    gaps = []

    def gap(code, message, **extra):
        gaps.append({"code": code, "message": message, **extra})
    refs = _style_references(system)
    safe = [i for i in refs if usable(i, "ad")]
    policy = system["visual_policy"]
    if not refs:
        gap("style_references_missing", "no style references are declared")
    need = min_references(system, "ad")
    if len(safe) < max(need, 1):
        gap("ad_safe_style_references_missing", f"adverts need {max(need, 1)} ad-safe style reference(s); {len(safe)} declared")
    uses = sorted(u for u in ((policy or {}).get("uses") or {"ad": None}) if u in ("ad", "organic"))
    templates = {c: sum(c in t["canvases"] for t in system["templates"]) for c in (*READY_CANVASES, "16:9")}
    for canvas in READY_CANVASES:
        lacking = [u for u in uses if not any(canvas in t["canvases"] and u in t["uses"] for t in system["templates"])]
        if lacking:
            gap("template_missing", f"no {canvas} template for {', '.join(lacking)} pictures", canvas=canvas)
    if policy is None or "ad" not in policy["uses"]:
        gap("visual_policy_missing", "no model policy is declared for adverts")
    for use, rule in sorted(((policy or {}).get("uses") or {}).items()):
        for tier in ("draft", "final"):
            r = rule[tier]
            if catalogue is not None and r["selection"] == "pinned" and not any(
                    (e["provider"], e["model_id"], e["tier"]) == (r["provider"], r["model_id"], tier) for e in catalogue):
                gap("model_unavailable", f"{use} {tier}: {r['model_id']} is not in the current priced catalogue")
    palette = bool(look["palette"])
    fonts = any(a["mime_type"] in SFNT for t in look["typography"] for a in t["font_assets"])
    logo = any(l["asset"]["mime_type"] in RASTER for l in look["logos"])
    for ok, code, message in ((palette, "palette_missing", "no brand palette"),
                              (fonts, "fonts_missing", "no TTF/OTF brand font file"),
                              (logo, "logo_missing", "no PNG/JPEG/WebP logo file")):
        if not ok:
            gap(code, message)
    return {"ready": not gaps, "gaps": gaps, "source": system["source"], "sha256": system["sha256"],
            "style_references": len(refs), "ad_safe_style_references": len(safe), "templates": templates,
            "palette": palette, "fonts": fonts, "logo": logo, "visual_policy": policy is not None}
