"""Provision a workspace's brand system from a committed manifest (operator step, never a runtime role).

  python3 scripts/ops/provision_brand.py --manifest <file> --workspace <uuid> --dry-run [--preview-dir <dir>]
  DATABASE_URL=... CS_*=... python3 scripts/ops/provision_brand.py --manifest <file> --workspace <uuid>

--dry-run checks the manifest and its files, renders every template once with sample copy and prints what is declared and
every readiness gap. It writes nothing. With DATABASE_URL set it also reads the imported brand package, so gaps the
package fills are not reported, and says whether an apply would change anything.
Applying uploads the files as the storage worker (the service's CS_* settings), then saves one new revision. The same
manifest twice changes nothing. Exit code: 0 applied/checked, 1 refused, 2 applied or checked but not ready.
"""
import argparse, json, os, sys, uuid
from pathlib import Path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from service.brand import provision, visual_system  # noqa: E402
from service.brand.errors import InputRefusal  # noqa: E402
from service.errors import ServiceError  # noqa: E402
from service.requests.contracts import ContractViolation  # noqa: E402


def _current(cur, workspace_id):
    cur.execute("select payload from public.cs_source_imports where workspace_id = %s and kind = 'brand_package' "
                "order by created_at desc, revision desc limit 1", (workspace_id,))
    package = cur.fetchone()
    cur.execute("select sha256 from public.cs_brand_systems where workspace_id = %s order by revision desc limit 1",
                (workspace_id,))
    head = cur.fetchone()
    return package and package[0], head and head[0]


def main(argv=None, store=None, environment_id=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--workspace", required=True, type=lambda v: str(uuid.UUID(v)))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--preview-dir")
    args = ap.parse_args(argv)
    conn, package, head = None, None, None
    if os.environ.get("DATABASE_URL"):
        import psycopg2
        conn = psycopg2.connect(os.environ["DATABASE_URL"])
    elif not args.dry_run:
        ap.error("DATABASE_URL is required to apply")
    try:
        if conn:
            with conn, conn.cursor() as cur:
                package, head = _current(cur, args.workspace)
        document, files = provision.build(args.manifest, args.workspace)
        previews = provision.check(document, files, package)
        if args.preview_dir:
            os.makedirs(args.preview_dir, exist_ok=True)
            for name, data in previews.items():
                (Path(args.preview_dir) / f"{name}.png").write_bytes(data)
        ready = visual_system.readiness(visual_system.from_document(document), package)
        out = {"workspace_id": args.workspace, "files": len(files), "sample_renders": len(previews),
               "would_change": document["sha256"] != head if conn else None, "readiness": ready}
        if not args.dry_run:
            if store is None:
                from service.config import load
                from service.storage import make_storage_store
                settings = load()
                store, environment_id = make_storage_store(settings), settings.environment_id
            provision.upload(store, environment_id, args.workspace, files)
            with conn, conn.cursor() as cur:
                out["applied"] = provision.apply(cur, environment_id=environment_id, document=document, files=files,
                                                 applied_by="operator:provision_brand")
        print(json.dumps(out, indent=2))
        return 0 if ready["ready"] else 2
    except (InputRefusal, ContractViolation, ServiceError) as err:
        print(json.dumps({"refused": getattr(err, "code", "invalid_contract"),
                          "detail": getattr(err, "message", None) or getattr(err, "detail", None) or str(err)}, indent=2))
        return 1
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
