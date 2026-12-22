-- Workspace brand systems (2026-12-22, additive; docs/creative-studio/contracts/brand-system-v1.schema.json).
-- The declared look of a workspace (style set, templates, palette, fonts, logos, visual policy), provisioned from a
-- committed manifest by scripts/ops/provision_brand.py. NOT applied to production by the change that adds it.
--   * public.cs_brand_systems              insert-only revisions; the highest revision is the one in force
--   * public.cs_provision_brand_system     operator/deployment only (no runtime grant), idempotent per document
--   * public.cs_post_brand_system          worker: the exact revision a run's plan pinned, plus its stored files
-- CS slot ...28xxxx (VERSION_RANGES.md).

create table if not exists public.cs_brand_systems (
  workspace_id    uuid not null references public.cs_workspaces(id),
  revision        integer not null check (revision > 0),
  sha256          text not null check (sha256 ~ '^[0-9a-f]{64}$'),
  manifest_sha256 text not null check (manifest_sha256 ~ '^[0-9a-f]{64}$'),
  document        jsonb not null check (jsonb_typeof(document) = 'object'),
  applied_by      text not null check (applied_by ~ '^[A-Za-z0-9_.:-]{1,100}$'),
  created_at      timestamptz not null default now(),
  primary key (workspace_id, revision),
  check (document ->> 'schema_version' = 'cs-brand-system-v1' and document ->> 'sha256' = sha256
         and document ->> 'workspace_id' = workspace_id::text and document ->> 'manifest_sha256' = manifest_sha256)
);
create index if not exists cs_brand_systems_sha on public.cs_brand_systems(workspace_id, sha256);

alter table public.cs_brand_systems enable row level security;
alter table public.cs_brand_systems force row level security;
revoke all on table public.cs_brand_systems from public, anon, authenticated, cs_api, cs_worker;
drop policy if exists cs_brand_system_api_select on public.cs_brand_systems;
create policy cs_brand_system_api_select on public.cs_brand_systems for select to cs_api
  using (cs_private.cs_can(workspace_id, 'read'));
grant select on public.cs_brand_systems to cs_api;
drop trigger if exists cs_brand_systems_immutable on public.cs_brand_systems;
create trigger cs_brand_systems_immutable before update or delete on public.cs_brand_systems
  for each row execute function cs_private.cs_reject_mutation();

-- p_files: [{asset_id, asset_version_id, label, sha256, mime_type, size_bytes, width, height}]. The bytes are already
-- in private storage at the exact key derived here. Re-applying the document in force changes nothing.
create or replace function public.cs_provision_brand_system(
  p_workspace_id uuid, p_environment_id text, p_document jsonb, p_canonical text, p_files jsonb, p_applied_by text)
returns table (revision integer, sha256 text, changed boolean)
language plpgsql security definer set search_path = public, pg_temp as $$
#variable_conflict use_column
declare
  v_sha text;
  v_account uuid;
  v_head public.cs_brand_systems;
  v_ext text;
  v_bad text;
  f jsonb;
begin
  select w.account_id into v_account from public.cs_workspaces w where w.id = p_workspace_id;
  if v_account is null then
    raise exception 'resource_unavailable: workspace' using errcode = 'CS404';
  end if;
  v_sha := cs_private.cs_assert_document_digest(p_document, p_canonical);
  if p_document ->> 'workspace_id' is distinct from p_workspace_id::text then
    raise exception 'scope_mismatch: document workspace' using errcode = 'CS403';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('cs_brand_system:' || p_workspace_id, 0));

  for f in select * from jsonb_array_elements(p_files) loop
    v_ext := cs_private.cs_extension_for_mime(f ->> 'mime_type');
    if v_ext is null then
      raise exception 'unsupported_media_type' using errcode = 'CS422';
    end if;
    insert into public.cs_assets (id, workspace_id, label, kind)
    values ((f ->> 'asset_id')::uuid, p_workspace_id, f ->> 'label', 'source') on conflict (id) do nothing;
    insert into public.cs_asset_versions (id, workspace_id, asset_id, revision, environment_id, storage_key, sha256,
      mime_type, size_bytes, width, height, runtime_principal)
    values ((f ->> 'asset_version_id')::uuid, p_workspace_id, (f ->> 'asset_id')::uuid, 1, p_environment_id,
            format('%s/%s/%s/%s/%s.%s', p_environment_id, p_workspace_id, f ->> 'asset_id', f ->> 'asset_version_id',
                   f ->> 'sha256', v_ext),
            f ->> 'sha256', f ->> 'mime_type', (f ->> 'size_bytes')::bigint, (f ->> 'width')::integer,
            (f ->> 'height')::integer, p_applied_by) on conflict (id) do nothing;
    update public.cs_assets a set latest_version_id = (f ->> 'asset_version_id')::uuid
     where a.workspace_id = p_workspace_id and a.id = (f ->> 'asset_id')::uuid and a.latest_version_id is null;
  end loop;

  -- every declared file is a stored version of this workspace with the same digest
  select string_agg(a ->> 'name', ', ') into v_bad from jsonb_array_elements(p_document -> 'assets') a
   where not exists (select 1 from public.cs_asset_versions v
                      where v.workspace_id = p_workspace_id and v.id::text = a #>> '{ref,asset_version_id}'
                        and v.asset_id::text = a #>> '{ref,asset_id}' and v.sha256 = a #>> '{ref,sha256}'
                        and v.mime_type = a #>> '{ref,mime_type}');
  if v_bad is not null then
    raise exception 'asset_unresolved: %', v_bad using errcode = 'CS422';
  end if;

  select * into v_head from public.cs_brand_systems b where b.workspace_id = p_workspace_id
   order by b.revision desc limit 1;
  if v_head.sha256 = v_sha then
    return query select v_head.revision, v_sha, false;
    return;
  end if;
  insert into public.cs_brand_systems (workspace_id, revision, sha256, manifest_sha256, document, applied_by)
  values (p_workspace_id, coalesce(v_head.revision, 0) + 1, v_sha, p_document ->> 'manifest_sha256', p_document, p_applied_by);
  insert into public.cs_audit_events (account_id, workspace_id, runtime_principal, action, input_sha256, affected_refs)
  values (v_account, p_workspace_id, p_applied_by, 'brand_system.provision', v_sha,
          jsonb_build_array(jsonb_build_object('kind', 'brand_system', 'revision', coalesce(v_head.revision, 0) + 1)));
  return query select coalesce(v_head.revision, 0) + 1, v_sha, true;
end $$;

-- The revision pinned by the run's plan (never "latest"), so a manifest change cannot restyle a run in flight.
create or replace function public.cs_post_brand_system(p_work_item_id uuid, p_lease_token uuid, p_fencing_token bigint)
returns jsonb language plpgsql security definer set search_path = public, pg_temp as $$
declare
  v public.cs_work_items;
  v_sha text;
  v_doc jsonb;
begin
  v := cs_private.cs_post_lease(p_work_item_id, p_lease_token, p_fencing_token);
  select x.summary #>> '{brand_system,sha256}' into v_sha
    from public.cs_runs r join public.cs_execution_plans x
      on x.workspace_id = r.workspace_id and x.payload ->> 'version_id' = r.plan_version_id::text
   where r.workspace_id = v.workspace_id and r.id = v.run_id;
  select b.document into v_doc from public.cs_brand_systems b
   where b.workspace_id = v.workspace_id and b.sha256 = v_sha order by b.revision limit 1;
  if v_doc is null then
    return null;
  end if;
  return jsonb_build_object('document', v_doc, 'files', (
    select coalesce(jsonb_agg(jsonb_build_object(
             'source_asset_version_id', av.id, 'source_sha256', av.sha256, 'source_ref', a -> 'ref', 'ref', a -> 'ref',
             'storage_key', av.storage_key, 'size_bytes', av.size_bytes, 'width', av.width, 'height', av.height,
             'name', a ->> 'name') order by av.id), '[]'::jsonb)
      from jsonb_array_elements(v_doc -> 'assets') a
      join public.cs_asset_versions av on av.workspace_id = v.workspace_id and av.id::text = a #>> '{ref,asset_version_id}'));
end $$;

revoke all on function public.cs_provision_brand_system(uuid, text, jsonb, text, jsonb, text)
  from public, anon, authenticated, cs_api, cs_worker;          -- operator only, like cs_publish_catalogue_entry
revoke all on function public.cs_post_brand_system(uuid, uuid, bigint) from public, anon, authenticated, cs_api, cs_worker;
grant execute on function public.cs_post_brand_system(uuid, uuid, bigint) to cs_worker;
