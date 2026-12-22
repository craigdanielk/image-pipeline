"""Workspace brand system, no database: every gap is a named refusal and the plan carries what the brand declares."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from service.brand import provision, visual_system
from service.brand.errors import InputRefusal
from service.errors import ServiceError
from service.plans import compiler
from service.providers.contracts import validate as validate_plan
from service.requests import mos_intake
from service.requests.canonical import request_semantic_sha256
from service.requests.contracts import ContractViolation, validate
from tests.creative_studio import b2_mos_fixtures as fx
from tests.creative_studio.b4_support import FIXTURES
from tests.creative_studio import cs16_support
from tests.creative_studio.test_cs16_unit import build as build_undeclared, load
from tests.creative_studio.test_shot_compile import ASSISTANT_POSITIVE, _spec

MANIFEST = FIXTURES / "brand_manifest.example.json"
SHAPE = "home-services-square"


def catalogue():
    """The CS-16 entries, able to take reference images."""
    out = cs16_support.catalogue()
    for e in out:
        e["entry"]["reference_roles"] = [{"role": "image", "field": "image_references", "max_count": 14}]
    return out


def world(**edit):
    """(request with two style references and a template, treatment, package, system) for a declared workspace."""
    request, treatment, package = copy.deepcopy(load(SHAPE))
    document, _ = provision.build(MANIFEST, request["workspace_id"])
    system = visual_system.from_document(document)
    request["references"] = [reference(system, "kitchen"), reference(system, "porch")]
    request["template_id"] = "split"
    for key, value in edit.items():
        request[key] = value
    return request, treatment, package, system


def reference(system, style_id, role="style"):
    item = next(i for i in system["style_set"] if i["id"] == style_id)
    return {"id": style_id, "role": role, "asset": item["asset"], "required": True, "strength": None}


def compile_(request, treatment, package, system, tier="draft", cat=None):
    return compiler.compile_plan(request=request, treatment=treatment, package=package, catalogue=cat or catalogue(),
                                 tier=tier, revision=1, system=system)


class Refusals(unittest.TestCase):
    def refused(self, code, fn):
        with self.assertRaises((InputRefusal, ServiceError)) as ctx:
            fn()
        self.assertEqual(ctx.exception.code, code)
        return ctx.exception

    def compile_refused(self, code, change=None, tier="draft", cat=None, **edit):
        w = world(**edit)
        if change:
            change(*w)
        return self.refused(code, lambda: compile_(*w, tier=tier, cat=cat))

    def test_no_references(self):
        self.compile_refused("references_required", references=[])

    def test_fewer_references_than_the_policy_asks(self):
        self.compile_refused("references_required", lambda r, t, p, s: r["references"].pop())

    def test_a_style_set_requires_a_reference_even_when_the_policy_says_zero(self):
        def change(r, t, p, s):
            r["references"] = []
            s["visual_policy"]["min_references"] = 0
            s["visual_policy"]["uses"]["ad"]["min_references"] = 0
        self.compile_refused("references_required", change)

    def test_too_many_references(self):
        self.compile_refused("too_many_references",
                             lambda r, t, p, s: s["visual_policy"]["uses"]["ad"].update(max_references=1, min_references=1))

    def test_packshot_never_reaches_an_advert(self):
        def change(r, t, p, s):
            r["references"].append(reference(s, "packshot"))
        self.compile_refused("reference_not_ad_safe", change)
        # nor by calling it something other than a style reference
        self.compile_refused("reference_not_ad_safe",
                             lambda r, t, p, s: r["references"].append(reference(s, "packshot", role="subject")))
        # nor through the image library, whose pictures are reused in adverts
        self.refused("reference_not_ad_safe", lambda: visual_system.check_references(
            world()[3], "library", [reference(world()[3], "packshot")], "2026-12-01T00:00:00Z"))

    def test_a_paid_placement_is_an_advert_whatever_the_request_calls_it(self):
        for channel in ("meta_ads", "google_pmax", "tiktok_spark", "paid_social", "instagram,meta_ads"):
            with self.subTest(channel):
                self.compile_refused("use_channel_mismatch",
                                     lambda r, t, p, s: r["formats"][0].update(channel=channel), use="organic")
        self.assertEqual(visual_system.use_of("organic", "marketing-os", [{"channel": "instagram"}]), "organic")

    def test_reference_for_another_use(self):
        def change(r, t, p, s):
            next(i for i in s["style_set"] if i["id"] == "porch")["allowed_uses"] = ["website"]
        self.compile_refused("reference_use_not_allowed", change)

    def test_reference_outside_the_style_set(self):
        def change(r, t, p, s):
            r["references"][0]["asset"] = {**r["references"][0]["asset"], "sha256": "0" * 64}
        self.compile_refused("reference_unknown", change)
        self.compile_refused("reference_unknown", lambda r, t, p, s: r["references"].append(reference(s, "lines")))

    def test_reference_with_expired_rights(self):
        def change(r, t, p, s):
            s["assets"][0]["rights"]["expires_at"] = "2026-01-02T00:00:00Z"
        self.compile_refused("rights_denied", change)

    def test_no_template_or_the_wrong_one(self):
        def without(r, t, p, s):
            del r["template_id"]
        self.assertIn("split", self.compile_refused("template_required", without).message)
        self.compile_refused("template_unknown", template_id="poster")
        self.compile_refused("template_canvas_unsupported", template_id="story-split")
        self.compile_refused("template_use_not_allowed",
                             lambda r, t, p, s: [x.update(uses=["organic"]) for x in s["templates"]])
        self.compile_refused("source_revision_changed", template_sha256="0" * 64)

    def test_template_without_room_for_regulated_wording(self):
        def change(r, t, p, s):
            s["templates"][0]["slots"]["disclaimer"] = None
            s["templates"][0]["sha256"] = visual_system.template_sha256(s["templates"][0])
            r["exact_copy"].append({**r["exact_copy"][0], "id": "legal", "role": "disclaimer", "text": "Terms apply"})
        self.compile_refused("template_slot_missing", change)

    def test_template_the_current_look_cannot_carry(self):
        def change(r, t, p, s):
            s["palette"] = [c for c in s["palette"] if c["token"] != "accent"]
        self.assertIn("accent", self.compile_refused("brand_system_invalid", change).message)

    def test_no_model_policy(self):
        self.compile_refused("model_policy_required", lambda r, t, p, s: s.update(visual_policy=None))
        self.compile_refused("model_policy_required", use="website")

    def test_pinned_model_is_never_substituted(self):
        def change(r, t, p, s):
            s["visual_policy"]["uses"]["ad"]["draft"] = {"selection": "pinned", "provider": "higgsfield",
                                                        "model_id": "not-in-the-catalogue"}
        self.assertIn("not-in-the-catalogue", str(self.compile_refused("catalogue_unavailable", change).detail))

    def test_model_that_cannot_take_the_references(self):
        cat = copy.deepcopy(catalogue())
        for e in cat:
            e["entry"]["reference_roles"] = []
        self.compile_refused("catalogue_unavailable", cat=cat)


class PlanCarriesTheBrand(unittest.TestCase):
    def test_references_template_and_brand_reach_the_plan(self):
        request, treatment, package, system = world()
        plan, summary, key, _ = compile_(request, treatment, package, system)
        validate_plan("execution-plan-v1.schema.json", plan)
        validate(request, "cs-creative-request-v1")
        want = [r["asset"]["sha256"] for r in request["references"]]
        call = plan["program"]["nodes"][0]["provider_call"]
        for sha in want:
            self.assertIn(sha, json.dumps(plan['program']['nodes'][0]['inputs']))
        self.assertEqual(len(call['media_bindings']), 2)
        self.assertIn(system['palette'][2]['hex'], call['positive_prompt'])
        self.assertNotIn(package['palette'][0]['hex'], call['positive_prompt'])
        self.assertEqual([a["sha256"] for a in plan["program"]["asset_inputs"]], want)
        template = system["templates"][0]
        self.assertEqual(plan["program"]["template_sha256"], template["sha256"])
        self.assertEqual(plan["sources"]["composition"]["sha256"],
                         plan["program"]["source_semantics"]["composition_sha256"])
        self.assertIn(template["scene_note"], call["positive_prompt"])
        self.assertIn("do not copy the subjects", call["positive_prompt"])
        self.assertEqual(summary["brand_system"], {"source": "registry", "sha256": system["sha256"], "use": "ad"})
        self.assertEqual([r["id"] for r in summary["references"]["style"]], ["kitchen", "porch"])
        self.assertEqual(summary["brand_elements"]["logos"][0]["sha256"], system["logos"][0]["asset"]["sha256"])

    def test_same_inputs_same_plan_and_a_changed_brand_changes_the_key(self):
        a, b = compile_(*world()), compile_(*world())
        self.assertEqual((a[0]["sha256"], a[2]), (b[0]["sha256"], b[2]))
        request, treatment, package, system = world()
        self.assertNotEqual(compile_(request, treatment, package, {**system, "sha256": "1" * 64})[2], a[2])

    def test_model_follows_the_policy_not_the_price(self):
        cat = copy.deepcopy(catalogue())
        base = next(e for e in cat if e["tier"] == "draft")
        dear = {**copy.deepcopy(base), "entry_id": "dear", "model_id": "brand-choice",
                "unit_cost_micros": base["unit_cost_micros"] + 1000}
        request, treatment, package, system = world()
        cheap = compile_(request, treatment, package, system, cat=cat + [dear])
        self.assertEqual(cheap[1]["model_selection"], {"basis": "visual_policy", "selection": "cheapest"})
        self.assertEqual([e["model_id"] for e in cheap[3]], [base["model_id"]])
        system["visual_policy"]["uses"]["ad"]["draft"] = {"selection": "pinned", "provider": base["provider"],
                                                         "model_id": "brand-choice"}
        self.assertEqual([e["model_id"] for e in compile_(request, treatment, package, system, cat=cat + [dear])[3]],
                         ["brand-choice"])

    def test_the_shot_route_carries_references_and_a_template_too(self):
        request, treatment, package, system = world(shot_spec=_spec(canvas="1:1"))
        plan, summary, _, _ = compile_(request, treatment, package, system)
        prompt = plan["program"]["nodes"][0]["provider_call"]["positive_prompt"]
        self.assertIn(_spec()["slots"]["subject"], prompt)
        self.assertIn(system["templates"][0]["scene_note"], prompt)
        self.assertEqual([a["sha256"] for a in plan["program"]["asset_inputs"]],
                         [r["asset"]["sha256"] for r in request["references"]])
        self.assertEqual(summary["template"]["id"], "split")
        request["references"] = []
        with self.assertRaises(InputRefusal):
            compile_(request, treatment, package, system)

    def test_what_was_added_to_the_written_prompt_is_declared(self):
        words = ASSISTANT_POSITIVE
        request, treatment, package, system = world(
            shot_spec=_spec(canvas="1:1", prompt={"positive": words, "negative": "text, logos"}))
        plan, summary, _, _ = compile_(request, treatment, package, system)
        prompt = summary["canvases"][0]["prompt"]
        self.assertEqual(prompt["written"], words)
        self.assertEqual([a["source"] for a in prompt["additions"]], ["reference_note", "template_scene_note"])
        self.assertEqual(prompt["additions"][1]["text"], system["templates"][0]["scene_note"])
        self.assertEqual(prompt["positive"], " ".join([words, *(a["text"] for a in prompt["additions"])]))
        self.assertEqual(plan["program"]["nodes"][0]["provider_call"]["positive_prompt"], prompt["positive"])

    def test_undeclared_workspace_compiles_exactly_as_before(self):
        request, treatment, package = load(SHAPE)
        self.assertEqual(compile_(request, treatment, package, visual_system.SOURCE_NONE, cat=cs16_support.catalogue())[0], build_undeclared(SHAPE)[0])


class Intake(unittest.TestCase):
    def setUp(self):
        self.biz, self.camp = fx.home_services()
        self.package = load(SHAPE)[2]
        self.system = world()[3]
        self.sha = {i["id"]: i["asset"]["sha256"] for i in self.system["style_set"]}

    def visual(self, *ids, **extra):
        return {**self.camp.visual_request(), "references": [
            {"role": "style_reference", "id": i, "sha256": self.sha[i]} for i in ids], **extra}

    def fields(self, visual):
        base = {"references": [], "exact_copy": [], "origin": {"kind": "marketing-os"}, "formats": [{"kind": "image", "channel": "instagram"}]}
        return mos_intake._with_brand_system(base, visual, self.system, "2026-12-01T00:00:00Z")

    def refused(self, code, visual):
        with self.assertRaises(InputRefusal) as ctx:
            self.fields(visual)
        self.assertEqual(ctx.exception.code, code)

    def test_choices_are_carried(self):
        out = self.fields(self.visual("kitchen", "porch", template_id="split", use="organic"))
        self.assertEqual([(r["id"], r["role"], r["required"]) for r in out["references"]],
                         [("kitchen", "style", True), ("porch", "style", True)])
        self.assertEqual((out["use"], out["template_id"], out["template_sha256"]),
                         ("organic", "split", self.system["templates"][0]["sha256"]))

    def test_gaps_are_refused_at_the_door(self):
        self.refused("references_required", self.visual(template_id="split"))
        self.refused("template_required", self.visual("kitchen", "porch"))
        self.refused("model_policy_required", self.visual("kitchen", "porch", template_id="split", use="website"))
        bad = self.visual("kitchen", "porch", template_id="split")
        bad["references"][0]["sha256"] = "0" * 64
        self.refused("source_revision_changed", bad)
        bad["references"][0]["id"] = "nope"
        self.refused("reference_unknown", bad)

    def test_ad_safe_is_read_from_the_registry_not_the_request(self):
        visual = self.visual("kitchen", "porch", "packshot", template_id="split")
        visual["references"][2]["ad_safe"] = True
        self.refused("reference_not_ad_safe", visual)


class Contract(unittest.TestCase):
    def test_optional_fields_do_not_change_old_request_hashes(self):
        request = load(SHAPE)[0]
        before = request_semantic_sha256(request)
        self.assertNotEqual(request_semantic_sha256({**request, "template_id": "split"}), before)
        self.assertEqual(request_semantic_sha256(copy.deepcopy(request)), before)

    def test_schema_refuses_a_style_set_with_no_minimum(self):
        document, _ = provision.build(MANIFEST, load(SHAPE)[0]["workspace_id"])
        document["visual_policy"]["min_references"] = 0
        with self.assertRaises(ContractViolation):
            validate(document, "cs-brand-system-v1")

    def test_package_may_declare_the_same_three_things(self):
        package = load(SHAPE)[2]
        validate(package, "brand-package-v1")
        system = world()[3]
        validate({**package, **{k: system[k] for k in ("style_set", "templates", "visual_policy")}}, "brand-package-v1")

    def test_the_registry_wins_over_the_package(self):
        package, system = load(SHAPE)[2], world()[3]
        look = visual_system.effective_package(package, system)
        self.assertEqual((look["palette"], look["logos"]), (system["palette"], system["logos"]))
        self.assertEqual((look["version_id"], look["sha256"]), (package["version_id"], package["sha256"]))


class Readiness(unittest.TestCase):
    def codes(self, system, package=None):
        out = visual_system.readiness(system, package)
        self.assertEqual(out["ready"], not out["gaps"])
        return [g["code"] for g in out["gaps"]]

    def test_ready_and_each_gap(self):
        system = world()[3]
        self.assertEqual(self.codes(system), [])
        none = self.codes(visual_system.SOURCE_NONE)
        for code in ("style_references_missing", "ad_safe_style_references_missing", "template_missing",
                     "visual_policy_missing", "palette_missing", "fonts_missing", "logo_missing"):
            self.assertIn(code, none)
        self.assertEqual(self.codes({**system, "templates": system["templates"][:1]}), ["template_missing"])
        only = [i for i in system["style_set"] if i["id"] != "porch"]
        self.assertEqual(self.codes({**system, "style_set": only}), ["ad_safe_style_references_missing"])


class Provisioning(unittest.TestCase):
    WS = "7ce1d687-6011-58b9-b109-4f72a5a3e337"

    def edited(self, change):
        manifest = json.loads(MANIFEST.read_text())
        change(manifest)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "assets").symlink_to(FIXTURES / "assets")
        root = Path(tmp.name) / "real"
        root.mkdir()
        (root / "assets").mkdir()
        for f in (FIXTURES / "assets").iterdir():
            (root / "assets" / f.name).write_bytes(f.read_bytes())
        (root / "m.json").write_text(json.dumps(manifest))
        return root / "m.json"

    def refused(self, contains, change):
        with self.assertRaises((InputRefusal, ContractViolation)) as ctx:
            document, files = provision.build(self.edited(change), self.WS)
            provision.check(document, files)
        self.assertIn(contains, str(ctx.exception))

    def test_same_manifest_same_document_and_every_template_renders(self):
        a, files = provision.build(MANIFEST, self.WS)
        self.assertEqual(a, provision.build(MANIFEST, self.WS)[0])
        self.assertEqual(sorted(provision.check(a, files)), ["split-1x1", "split-4x5", "story-split-9x16"])
        self.assertNotEqual(a["assets"][0]["ref"]["asset_id"],
                            provision.build(MANIFEST, fx.uid("other"))[0]["assets"][0]["ref"]["asset_id"])

    def test_problems_are_named_before_anything_is_stored(self):
        self.refused("differs from the manifest", lambda m: m["assets"][0].update(sha256="0" * 64))
        self.refused("outside the manifest folder", lambda m: m["assets"][0].update(file="../../etc/hosts"))
        self.refused("does not exist", lambda m: m["assets"][0].update(file="assets/none.png"))
        self.refused("the manifest says", lambda m: m["assets"][0].update(mime_type="image/jpeg"))
        self.refused("not in the palette", lambda m: m["templates"][0].update(background="mauve"))
        self.refused("safe zone", lambda m: m["templates"][1]["slots"]["logo"]["box"].update(y=0.02))
        self.refused("logo_below_min_width", lambda m: m["logos"][0].update(min_width_px=900))
        self.refused("which typography does not declare", lambda m: m["templates"][0]["slots"]["body"].update(weight=700))
        self.refused("font_weight_missing", lambda m: (m["fonts"][1].update(weights=[400, 700]),
                                                       m["templates"][0]["slots"]["body"].update(weight=700)))
        self.refused("min_references", lambda m: m["visual_policy"].update(min_references=0))


if __name__ == "__main__":
    unittest.main()
