"""Workspace brand system on real PostgreSQL 17: provision -> intake -> compile -> render -> export.

Reuses the CS-17b harness (real SQL, real Storage RLS, mocked provider transport, fake MOS). The point of the suite is the
OUTPUT: the bytes sent to the provider and the exported picture are checked, not only the plan."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import uuid
from unittest import mock

import psycopg2
from PIL import Image

from scripts.ops import provision_brand
from service.brand import provision
from tests.creative_studio import b2_mos_fixtures as fx
from tests.creative_studio import test_b2_real_db as _b2
from tests.creative_studio import test_cs17b_real_db as _p
from tests.creative_studio.b4_support import FIXTURES, asset_bytes
from tests.creative_studio.pg_harness import MIGRATIONS_DIR, claims_json
from tests.creative_studio.test_b2_real_db import call

MIGRATION = "20261222284100_cs_brand_systems.sql"
MANIFEST = FIXTURES / "brand_manifest.example.json"


class HashingProvider:
    """The harness's fake provider, also recording the sha256 of every reference file it is handed."""

    def __init__(self, inner):
        self.inner, self.references = inner, []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def __call__(self, cmd, **kw):
        for arg in cmd:             # uploaded or passed inline, depending on the model's surface
            if os.path.basename(arg).startswith("ref-") and os.path.isfile(arg):
                with open(arg, "rb") as fh:
                    self.references.append(hashlib.sha256(fh.read()).hexdigest())
        return self.inner(cmd, **kw)


class CsBrandSystem(_p.CsPostRun):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fake = HashingProvider(cls.fake)
        cls.manifest = json.loads(MANIFEST.read_text())
        # pin the finals to a model this test catalogue really prices
        final = next(e for e in cls.q_(
            cls, "select set_config('request.jwt.claims', %s, true); select public.cs_plan_catalogue()",
            (claims_json(cls.users["owner_a"]),))[0][0] if e["tier"] == "final")
        for rule in cls.manifest["visual_policy"]["uses"].values():
            rule["final"] = {"selection": "pinned", "provider": final["provider"], "model_id": final["model_id"]}
        cls.unpriced, cls.path = MANIFEST, cls.write(cls.manifest)
        cls.sha = {a["id"]: a["sha256"] for a in cls.manifest["assets"]}

    @classmethod
    def tearDownClass(cls):
        for path in cls.written:
            path.unlink()
        super().tearDownClass()

    # -- helpers ----------------------------------------------------------------------------------------------
    written: list = []

    @classmethod
    def write(cls, manifest):
        """Next to the example manifest, because its file paths are relative to it."""
        path = MANIFEST.with_name(f"brand_manifest.{uuid.uuid4().hex}.tmp.json")
        path.write_text(json.dumps(manifest))
        cls.written.append(path)
        return path

    def provision(self, manifest=None, *flags):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DATABASE_URL": self.pg.dsn()}), contextlib.redirect_stdout(out):
            code = provision_brand.main(["--manifest", str(manifest or self.path), "--workspace", self.ws, *flags],
                                        store=self.store, environment_id="test")
        return code, json.loads(out.getvalue())

    def readiness(self, who="viewer_a"):
        return call(self.app, "GET", f"/api/v1/workspaces/{self.ws}/brand-readiness", tok=self.tok[who])

    def visual(self, *ids, **extra):
        type(self).slot += 1
        return {**self.home_camp.visual_request(slot=self.slot), "references": [
            {"role": "style_reference", "id": i, "sha256": self.sha[i]} for i in ids], **extra}

    def intake(self, visual):
        return call(self.app, "POST", f"/api/v1/workspaces/{self.ws}/creative-requests/from-marketing-os",
                    tok=self.tok["producer_a"], idem=str(uuid.uuid4()),
                    body={"connection_id": self.conn_id, "visual_request": visual})

    # -- tests (run in order) ----------------------------------------------------------------------------------
    def test_b01_migration_is_repeatable_and_closed_to_runtime_roles(self):
        self.pg.apply_file(MIGRATIONS_DIR / MIGRATION)
        self.pg.apply_file(MIGRATIONS_DIR / MIGRATION)
        fn = "public.cs_provision_brand_system(uuid,text,jsonb,text,jsonb,text)"
        for role in ("anon", "authenticated", "cs_api", "cs_worker"):
            self.assertEqual(self.q("select has_function_privilege(%s, %s, 'execute')", (role, fn)), [(False,)], role)
        self.assertEqual(self.q("select relrowsecurity and relforcerowsecurity from pg_class where relname = "
                                "'cs_brand_systems'"), [(True,)])

    def test_b02_an_undeclared_workspace_is_not_ready_and_says_why(self):
        st, body = self.readiness()
        self.assertEqual((st, body["ready"], body["source"]), (200, False, "none"))
        self.assertIn("style_references_missing", [g["code"] for g in body["gaps"]])
        self.assertIn(call(self.app, "GET", f"/api/v1/workspaces/{self.ws}/brand-readiness", tok=self.tok["owner_b"])[0],
                      (403, 404))

    def test_b03_provision_dry_run_writes_nothing_then_apply_is_idempotent(self):
        before = self.q("select count(*) from public.cs_asset_versions"), len(self.storage.blobs)
        code, out = self.provision(None, "--dry-run")
        self.assertEqual((code, out["would_change"], out["sample_renders"]), (0, True, 3))
        self.assertEqual((self.q("select count(*) from public.cs_asset_versions"), len(self.storage.blobs)), before)
        self.assertEqual(self.q("select count(*) from public.cs_brand_systems"), [(0,)])
        code, out = self.provision()
        self.assertEqual((code, out["applied"]["revision"], out["applied"]["changed"]), (0, 1, True))
        count = self.q("select count(*) from public.cs_asset_versions")
        self.assertEqual(self.provision()[1]["applied"], {**out["applied"], "changed": False})
        self.assertEqual(self.q("select count(*) from public.cs_asset_versions"), count)
        self.assertEqual(self.provision(None, "--dry-run")[1]["would_change"], False)
        st, body = self.readiness()
        self.assertEqual((st, body["ready"], body["gaps"], body["source"]), (200, True, [], "registry"))
        st, body = call(self.app, "GET", f"/api/v1/workspaces/{self.ws}/brand-packages/{self.pkg['ref']['version_id']}",
                        tok=self.tok["viewer_a"])
        self.assertEqual([i["id"] for i in body["visual_system"]["style_set"]], [a["id"] for a in self.manifest["assets"]])
        self.assertNotIn("style_set", body["package"], "the imported package itself never changes")

    def test_b04_saved_revisions_cannot_be_edited(self):
        with self.assertRaises(psycopg2.Error):
            self.q("update public.cs_brand_systems set applied_by = 'someone'")

    def test_b05_intake_refuses_each_gap(self):
        for code, visual in (("references_required", self.visual(template_id="split")),
                             ("template_required", self.visual("kitchen", "porch")),
                             ("reference_not_ad_safe", self.visual("kitchen", "porch", "packshot", template_id="split")),
                             ("template_canvas_unsupported", self.visual("kitchen", "porch", template_id="story-split"))):
            st, body = self.intake(visual)
            self.assertEqual(body.get("error"), code, body)
            self.assertIn(st, (409, 422))

    def test_b06_the_exported_picture_carries_references_template_and_brand(self):
        visual = self.visual("kitchen", "porch", template_id="split")
        with mock.patch.object(type(self.home_camp), "visual_request", lambda *_a, **_k: visual):
            self.fake.references.clear()
            plan, rid = self.produce()
        # 1. the exact approved files reached the provider
        self.assertEqual(self.fake.references, [self.sha["kitchen"], self.sha["porch"]])
        # the brand changes while the run is in flight: this run keeps the look it was planned with
        changed = json.loads(json.dumps(self.manifest))
        changed["palette"][1]["hex"] = "#00FF00"
        self.assertEqual(self.provision(self.write(changed))[1]["applied"]["revision"], 2)
        self.drain()
        self.assertEqual(self.post_state(rid), ("handoff_delivered", None))
        (comp,) = self.q("select payload from public.cs_composition_versions c join public.cs_post_run_state s "
                         "on s.composition_version_id = c.version_id where s.run_id = %s", (rid,))[0]
        board = comp["artboards"][0]
        layers = {l["id"]: l for l in board["layers"]}
        # 2. placement, fonts and colours come from the template and the brand palette
        ink, paper, accent = (p["hex"] for p in self.manifest["palette"])
        self.assertEqual((board["background"], layers["panel-copy"]["content"]["fill"]), (paper, paper))
        self.assertEqual(layers["cta-bg"]["content"]["fill"], accent)
        self.assertEqual(layers["headline"]["content"]["style"]["fill"], ink)
        self.assertEqual(layers["headline"]["content"]["font"]["sha256"], self.sha["aileron"])
        self.assertEqual(layers["logo"]["content"]["asset"]["sha256"], self.sha["mark"])
        self.assertEqual(layers["texture-1"]["content"]["asset"]["sha256"], self.sha["lines"])
        self.assertEqual(layers["scene"]["transform"]["height"], round(.55 * 1080))
        # 3. the pixels of the exported file say the same
        (manifest,) = self.q("select manifest from public.cs_exports where run_id = %s", (rid,))[0]
        data = self.store.inner.get(self.q("select storage_key from public.cs_asset_versions where id = %s",
                                           (manifest["file"]["ref"]["asset_version_id"],))[0][0])
        self.assertEqual(hashlib.sha256(data).hexdigest(), manifest["file"]["ref"]["sha256"])
        im = Image.open(io.BytesIO(data)).convert("RGB")

        def rgb(h):
            return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
        self.assertEqual(im.getpixel((1070, 1000)), rgb(paper))
        self.assertEqual(im.getpixel((100, 1080 * 84 // 100 + 38)), rgb(accent))
        self.assertIn(rgb(ink), set(im.crop((64, 626, 1015, 788)).getdata()), "headline ink")
        with Image.open(io.BytesIO(asset_bytes("logo"))) as logo:       # its most common solid colour is on the picture
            colours = logo.convert("RGBA").getcolors(1 << 20)
        brand = max((n, c[:3]) for n, c in colours if c[3] == 255)[1]
        box = layers["logo"]["transform"]
        crop = im.crop((box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"]))
        self.assertIn(brand, {c for _, c in crop.getcolors(1 << 20)}, "logo")
        self.assertEqual({c["text"] for c in manifest["exact_copy"]},
                         {l["content"]["text"] for l in board["layers"] if l["type"] == "text"})

    def test_b10_a_style_set_imported_from_marketing_os_is_enforced_the_same_way(self):
        B2 = _b2.CsB2RealDatabase
        biz, camp = fx.home_services("home-look")
        _p.real_assets(biz)
        styles = []
        for style_id, name in (("kitchen", "example-style-kitchen.png"), ("porch", "example-style-porch.png")):
            f = biz._file(f"style-{style_id}", "reference", "image/png", None, width=320, height=400)
            data = (FIXTURES / "assets" / name).read_bytes()
            f["ref"]["sha256"], f["size_bytes"] = hashlib.sha256(data).hexdigest(), len(data)
            biz.blobs[f["ref"]["asset_version_id"]] = data
            styles.append({"id": style_id, "role": "style_reference", "asset": f["ref"], "ad_safe": True,
                           "allowed_uses": ["ad", "library"], "default": True, "caption": None,
                           "tags": {"offers": [], "angles": [], "formats": []}})
        gw_ws = B2._workspace("owner_a", self.acct, "Imported look")
        biz.content["style_set"] = {"value": styles, "status": "confirmed", "origin": "owner"}
        biz.content["visual_policy"] = {"value": self.manifest["visual_policy"], "status": "confirmed", "origin": "owner"}
        self.gw.add(biz, camp)
        conn = B2._connect("owner_a", gw_ws, biz.mos_ws)
        pkg = B2._import("owner_a", gw_ws, conn, biz)
        st, body = call(self.app, "GET", f"/api/v1/workspaces/{gw_ws}/brand-packages/{pkg['ref']['version_id']}",
                        tok=self.tok["owner_a"])
        shown = body["visual_system"]
        self.assertEqual((st, shown["source"], shown["sha256"]), (200, "package", pkg["ref"]["sha256"]))
        self.assertEqual({i["asset"]["authority"] for i in shown["style_set"]}, {"creative-studio"},
                         "references point at the Studio copies the provider call can read")

        def intake(ids):
            visual = {**camp.visual_request(slot=1), "references": [
                {"role": "style_reference", "id": i, "sha256": self.sha[i]} for i in ids]}
            return call(self.app, "POST", f"/api/v1/workspaces/{gw_ws}/creative-requests/from-marketing-os",
                        tok=self.tok["owner_a"], idem=str(uuid.uuid4()), body={"connection_id": conn, "visual_request": visual})
        self.assertEqual(intake([])[1]["error"], "references_required")
        st, b = intake(["kitchen", "porch"])
        self.assertEqual(st, 201, b)
        t = b["treatment"]
        st, acc = call(self.app, "POST", f"/api/v1/workspaces/{gw_ws}/treatments/{t['id']}/accept",
                       tok=self.tok["owner_a"], idem=str(uuid.uuid4()), body={"version": t},
                       headers={"HTTP_IF_MATCH": f'"{t["sha256"]}"'})
        self.assertEqual(st, 201, acc)
        st, plan = call(self.app, "POST", f"/api/v1/workspaces/{gw_ws}/creative-requests/{b['request']['id']}/compile",
                        tok=self.tok["owner_a"], body={"treatment": {k: acc["treatment"][k] for k in ("id", "version_id")},
                                                       "tier": "draft"})
        self.assertIn(st, (200, 201), plan)
        (saved, summary), = self.q("select payload, summary from public.cs_execution_plans where workspace_id = %s", (gw_ws,))
        self.assertEqual([a["sha256"] for a in saved["program"]["asset_inputs"]], [self.sha["kitchen"], self.sha["porch"]])
        self.assertEqual(summary["brand_system"]["source"], "package")

    def test_b07_an_invalid_manifest_is_refused_and_saves_nothing(self):
        changed = json.loads(json.dumps(self.manifest))
        changed["templates"][0]["background"] = "mauve"
        code, out = self.provision(self.write(changed))
        self.assertEqual((code, out["refused"]), (1, "brand_system_invalid"))
        self.assertEqual(self.q("select max(revision) from public.cs_brand_systems"), [(2,)])

    def test_b09_a_pinned_model_that_is_not_priced_is_a_gap(self):
        self.provision(self.unpriced)
        st, body = self.readiness()
        self.assertEqual((st, {g["code"] for g in body["gaps"]}), (200, {"model_unavailable"}))

    def test_b08_a_file_that_is_not_stored_cannot_be_declared(self):
        document, files = provision.build(MANIFEST, self.ws_b)
        with self.pg.connect() as conn, self.assertRaises(psycopg2.Error) as ctx:
            provision.apply(conn.cursor(), environment_id="test", document=document, files=files[1:], applied_by="test")
        self.assertIn("asset_unresolved", str(ctx.exception))


for _name in [n for n in dir(_p.CsPostRun) if n.startswith("test_")]:     # only this file's tests run here
    setattr(CsBrandSystem, _name, None)
del _name
