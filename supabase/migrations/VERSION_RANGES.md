# Migration version ranges (shared `supabase_migrations.schema_migrations`)

Marketing OS and Creative Studio share ONE `supabase_migrations.schema_migrations` table; `version` is its primary key,
so two files with the same version collide at apply time.

- Creative Studio versions for 2026-10-31 onwards live in `20261031240000` and above (`…24xxxx`+).
- Marketing OS used `…23xxxx` and below on 2026-10-31.
- Before choosing a version, run `select version from supabase_migrations.schema_migrations` and list the other
  repo's `supabase/migrations`. Never assume a slot is free.

## Changelog
- CS-17d: `20261031230100_cs_17b_post_run_pipeline.sql` renamed to `20261031240100_cs_17b_post_run_pipeline.sql`
  (the old version was already live as Marketing OS `mos_awaiting_user_and_spend_switch`).
- CS-19: `20261031280100_cs_19_byok_funding.sql` (CS slot `…28xxxx`; Marketing OS ENG-19 uses `…27xxxx`, S3 uses `…29xxxx`).
- MOS image library: `20261105284100_cs_mos_image_library.sql` (CS slot `…28xxxx`; Marketing OS used `20261105090000`–`20261105130000` that day).
- Funding budget read-back: `20261105294100_cs_funding_budget_readback.sql` (CS slot `…29xxxx`).
- Bucket brand file types: `20261105294200_cs_bucket_brand_file_types.sql` (CS slot `…29xxxx`).
- Credit balance read-back: `20261105294300_cs_credit_balance.sql` (CS slot `…29xxxx`).
- Retry finishing (blocked post-run stage re-queue): `20261105294400_cs_retry_post_run.sql` (CS slot `…29xxxx`).
- Re-finish a delivered library image: `20261105294500_cs_refinish_delivered.sql` (CS slot `…29xxxx`).
- Admission queues a plan's drafts (active_run_limit 40): `20261105300000_cs_active_run_limit_queues_batches.sql` (CS slot `…30xxxx`).
- Workspace brand systems (style set, templates, visual policy): `20261222284100_cs_brand_systems.sql` (CS slot `…28xxxx`).
