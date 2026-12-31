-- Defer API grants until the final guardrails migration.
SET local check_function_bodies = off;

CREATE TABLE "public"."memory_records" (
  "tenant"     text    NOT NULL,
  "collection" text    NOT NULL,
  "item"       text    NOT NULL,
  "position"   integer NOT NULL,
  "content"    text    NOT NULL,
  CONSTRAINT "memory_records_pkey" PRIMARY KEY (tenant, collection, item)
);

ALTER TABLE "public"."memory_records"
  ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE "public"."memory_records" FROM "anon";

CREATE TABLE "public"."memory_versions" (
  "tenant"   text   NOT NULL,
  "revision" bigint NOT NULL,
  CONSTRAINT "memory_versions_pkey" PRIMARY KEY (tenant),
  CONSTRAINT "memory_versions_revision_check" CHECK ((revision > 0))
);

ALTER TABLE "public"."memory_versions"
  ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE "public"."memory_versions" FROM "anon";

CREATE OR REPLACE FUNCTION public.memory_commit (
  expected bigint,
  changes  jsonb,
  removals jsonb
)
  RETURNS boolean
  LANGUAGE plpgsql
  SET search_path TO ''
  AS $function$
declare owner_key text := auth.jwt()->>'ocm_native';
begin
  if expected = 0 then
    insert into public.memory_versions values (owner_key, 1) on conflict do nothing;
  else
    update public.memory_versions set revision = revision + 1
    where tenant = owner_key and revision = expected;
  end if;
  if not found then return false; end if;

  delete from public.memory_records r using jsonb_to_recordset(removals)
    as d(collection text, item text)
    where r.tenant = owner_key and r.collection = d.collection and r.item = d.item;
  insert into public.memory_records
    select owner_key, c.collection, c.item, c.pos, c.content
    from jsonb_to_recordset(changes) as c(collection text, item text, pos integer, content text)
    on conflict (tenant, collection, item) do update
      set position = excluded.position, content = excluded.content;
  return true;
end;
$function$;

REVOKE ALL ON FUNCTION "public"."memory_commit"(bigint, jsonb, jsonb) FROM PUBLIC, "anon";

ALTER TABLE "public"."memory_records"
  ADD CONSTRAINT "memory_records_tenant_fkey" FOREIGN KEY (tenant) REFERENCES public.memory_versions(tenant);

CREATE POLICY "record_owner" ON "public"."memory_records"
  FOR ALL
  TO "authenticated"
  USING ((tenant = ( SELECT (auth.jwt() ->> 'ocm_native'::text))))
  WITH CHECK ((tenant = ( SELECT (auth.jwt() ->> 'ocm_native'::text))));

CREATE POLICY "version_owner" ON "public"."memory_versions"
  FOR ALL
  TO "authenticated"
  USING ((tenant = ( SELECT (auth.jwt() ->> 'ocm_native'::text))))
  WITH CHECK ((tenant = ( SELECT (auth.jwt() ->> 'ocm_native'::text))));

REVOKE ALL ON FUNCTION "public"."memory_commit"(bigint, jsonb, jsonb) FROM PUBLIC, "authenticated";

REVOKE ALL ON FUNCTION "public"."memory_commit"(bigint, jsonb, jsonb) FROM "postgres";

GRANT EXECUTE ON FUNCTION "public"."memory_commit"(bigint, jsonb, jsonb) TO "postgres";

REVOKE ALL ON FUNCTION "public"."memory_commit"(bigint, jsonb, jsonb) FROM PUBLIC, "service_role";

REVOKE ALL ON TABLE "public"."memory_records" FROM "authenticated";

REVOKE ALL ON TABLE "public"."memory_records" FROM PUBLIC, "authenticated";

REVOKE ALL ON TABLE "public"."memory_records" FROM "postgres";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE "public"."memory_records" TO "postgres";

REVOKE ALL ON TABLE "public"."memory_records" FROM PUBLIC, "service_role";

REVOKE ALL ON TABLE "public"."memory_versions" FROM "authenticated";

REVOKE ALL ON TABLE "public"."memory_versions" FROM PUBLIC, "authenticated";

REVOKE ALL ON TABLE "public"."memory_versions" FROM "postgres";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE "public"."memory_versions" TO "postgres";

REVOKE ALL ON TABLE "public"."memory_versions" FROM PUBLIC, "service_role";
