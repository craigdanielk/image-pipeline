"""SQL calls for CS-B2 documents (all as cs_api inside the caller's actor transaction)."""
from __future__ import annotations

import json

from ..brand import visual_system
from . import documents


def _row(cur):
    row = cur.fetchone()
    return dict(row) if row is not None else None


def save_request(cur, workspace_id: str, doc: dict, *, if_match: str | None, key: str, digest: str) -> dict:
    cur.execute("select * from public.cs_save_creative_request(%s,%s,%s,%s,%s,%s,%s)",
                (workspace_id, json.dumps(doc), documents.canonical_for_db(doc), documents.request_semantic(doc),
                 if_match, key, digest))
    return _row(cur)


def save_treatment(cur, workspace_id: str, doc: dict, *, if_match: str | None, key: str, digest: str) -> dict:
    cur.execute("select * from public.cs_save_treatment(%s,%s,%s,%s,%s,%s,%s)",
                (workspace_id, json.dumps(doc), documents.canonical_for_db(doc), documents.treatment_semantic(doc),
                 if_match, key, digest))
    return _row(cur)


def accept_treatment(cur, workspace_id: str, doc: dict, *, if_match: str, key: str, digest: str) -> dict:
    cur.execute("select * from public.cs_accept_treatment(%s,%s,%s,%s,%s,%s,%s)",
                (workspace_id, json.dumps(doc), documents.canonical_for_db(doc), documents.treatment_semantic(doc),
                 if_match, key, digest))
    return _row(cur)


def save_draft(cur, workspace_id: str, doc: dict, expected_revision: int) -> dict:
    cur.execute("select * from public.cs_save_authoring_draft(%s,%s,%s,%s)",
                (workspace_id, json.dumps(doc), documents.canonical_for_db(doc), expected_revision))
    return _row(cur)


def get_version(cur, table: str, workspace_id: str, object_id: str, version_id: str | None = None):
    assert table in ("cs_creative_request_versions", "cs_treatment_versions")
    if version_id:
        cur.execute(f"select payload, semantic_sha256 from public.{table} where workspace_id = %s and object_id = %s "
                    "and version_id = %s", (workspace_id, object_id, version_id))
    else:
        cur.execute(f"select payload, semantic_sha256 from public.{table} where workspace_id = %s and object_id = %s "
                    "order by revision desc limit 1", (workspace_id, object_id))
    return _row(cur)


def get_package(cur, workspace_id: str, version_id: str):
    cur.execute("""select payload, source_version_id, binding_id from public.cs_source_imports
                    where workspace_id = %s and version_id = %s""", (workspace_id, version_id))
    return _row(cur)


def package_for_source(cur, workspace_id: str, binding_id: str, source_artifact_id: str):
    cur.execute("""select payload, source_version_id from public.cs_source_imports
                    where workspace_id = %s and binding_id = %s and source_kind = 'BrandKit'
                      and source_version_id = %s""", (workspace_id, binding_id, source_artifact_id))
    return _row(cur)


def brand_system(cur, workspace_id: str, package: dict | None) -> dict:
    """The visual system in force: the provisioned registry, else what the brand package itself declares."""
    cur.execute("select document from public.cs_brand_systems where workspace_id = %s order by revision desc limit 1",
                (workspace_id,))
    row = cur.fetchone()
    if row is not None:
        return visual_system.from_document(row["document"])
    if package is None:
        return visual_system.SOURCE_NONE
    cur.execute("""select m.source_asset_version_id::text as source_asset_version_id, m.source_sha256,
                          jsonb_build_object('authority', 'creative-studio', 'workspace_id', v.workspace_id,
                            'asset_id', v.asset_id, 'asset_version_id', v.id, 'revision', v.revision,
                            'sha256', v.sha256, 'mime_type', v.mime_type) as ref
                     from public.cs_source_asset_mirrors m
                     join public.cs_asset_versions v on v.workspace_id = m.workspace_id and v.id = m.asset_version_id
                    where m.workspace_id = %s""", (workspace_id,))
    return visual_system.from_package(package, cur.fetchall())


def eligibility(cur, workspace_id: str, version_id: str, action: str, channel: str | None = None) -> dict:
    cur.execute("select public.cs_brand_package_eligibility(%s,%s,%s,%s) as e", (workspace_id, version_id, action,
                                                                                 channel))
    return cur.fetchone()["e"]
