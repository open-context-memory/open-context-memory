-- Defer API grants until the final guardrails migration.
SET local check_function_bodies = off;

DROP POLICY "record_owner" ON "public"."memory_records";

DROP POLICY "version_owner" ON "public"."memory_versions";

CREATE TABLE "public"."memory_memberships" (
  "user_id" uuid NOT NULL,
  "space"   text NOT NULL,
  CONSTRAINT "memory_memberships_pkey" PRIMARY KEY (user_id, space),
  CONSTRAINT "memory_memberships_space_check" CHECK ((space ~ '^[a-zA-Z0-9_-]{1,64}$'::text))
);

ALTER TABLE "public"."memory_memberships"
  ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE "public"."memory_memberships" FROM "anon", "authenticated";

CREATE OR REPLACE FUNCTION public.memory_commit (
  expected bigint,
  changes  jsonb,
  removals jsonb
)
  RETURNS boolean
  LANGUAGE plpgsql
  SET search_path TO ''
  AS $function$
declare owner_key text := public.memory_tenant();
begin
  if owner_key is null then
    raise insufficient_privilege using message = 'Space access denied';
  end if;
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

CREATE OR REPLACE FUNCTION public.memory_tenant()
  RETURNS text
  LANGUAGE sql
  STABLE
  SECURITY DEFINER
  SET search_path TO ''
  AS $function$
  select case when auth.uid() is null then
    case when auth.jwt()->>'ocm_native' ~ '^[0-9a-f]{64}$' then auth.jwt()->>'ocm_native' end
  else (
    select 'auth:' || m.user_id::text || ':' || m.space
    from public.memory_memberships m
    join auth.sessions s on s.user_id = m.user_id
    where m.user_id = auth.uid() and s.id = (auth.jwt()->>'session_id')::uuid
      and (s.not_after is null or s.not_after > now())
      and m.space = current_setting('request.headers', true)::jsonb->>'x-ocm-space'
  ) end
$function$;

REVOKE ALL ON FUNCTION "public"."memory_tenant"() FROM PUBLIC, "anon";

ALTER TABLE "public"."memory_memberships"
  ADD CONSTRAINT "memory_memberships_user_id_fkey" FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;

CREATE POLICY "record_owner" ON "public"."memory_records"
  FOR ALL
  TO "authenticated"
  USING ((tenant = ( SELECT public.memory_tenant() AS memory_tenant)))
  WITH CHECK ((tenant = ( SELECT public.memory_tenant() AS memory_tenant)));

CREATE POLICY "version_owner" ON "public"."memory_versions"
  FOR ALL
  TO "authenticated"
  USING ((tenant = ( SELECT public.memory_tenant() AS memory_tenant)))
  WITH CHECK ((tenant = ( SELECT public.memory_tenant() AS memory_tenant)));

REVOKE ALL ON FUNCTION "public"."memory_tenant"() FROM PUBLIC, "authenticated";

REVOKE ALL ON FUNCTION "public"."memory_tenant"() FROM "postgres";

GRANT EXECUTE ON FUNCTION "public"."memory_tenant"() TO "postgres";

REVOKE ALL ON FUNCTION "public"."memory_tenant"() FROM PUBLIC, "service_role";

REVOKE ALL ON TABLE "public"."memory_memberships" FROM "postgres";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE "public"."memory_memberships" TO "postgres";

REVOKE ALL ON TABLE "public"."memory_memberships" FROM PUBLIC, "service_role";
