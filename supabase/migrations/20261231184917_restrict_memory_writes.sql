-- Defer API grants until the final guardrails migration.
SET local check_function_bodies = off;

DROP POLICY "partition_insert" ON "public"."memory_partitions";

DROP POLICY "partition_read" ON "public"."memory_partitions";

DROP POLICY "partition_update" ON "public"."memory_partitions";

DROP POLICY "record_owner" ON "public"."memory_records";

DROP POLICY "version_owner" ON "public"."memory_versions";

CREATE OR REPLACE FUNCTION public.memory_commit (
  expected bigint,
  changes  jsonb,
  removals jsonb
)
  RETURNS boolean
  LANGUAGE plpgsql
  SECURITY DEFINER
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

CREATE OR REPLACE FUNCTION public.memory_session_allowed()
  RETURNS boolean
  LANGUAGE sql
  STABLE
  SECURITY DEFINER
  SET search_path TO ''
  AS $function$
  select exists (
    select 1
    from public.memory_memberships m
    join auth.sessions s on s.user_id = m.user_id
    where m.user_id = auth.uid() and s.id = (auth.jwt()->>'session_id')::uuid
      and coalesce(auth.jwt()->>'is_anonymous', 'false') = 'false'
      and (s.not_after is null or s.not_after > now())
      and m.space = current_setting('request.headers', true)::jsonb->>'x-ocm-space'
  )
$function$;

REVOKE ALL ON FUNCTION "public"."memory_session_allowed"() FROM PUBLIC, "anon";

CREATE OR REPLACE FUNCTION public.memory_tenant()
  RETURNS text
  LANGUAGE sql
  STABLE
  SET search_path TO ''
  AS $function$
  select case
    when auth.uid() is not null and public.memory_session_allowed()
      then 'auth:' || auth.uid()::text || ':' ||
           (current_setting('request.headers', true)::jsonb->>'x-ocm-space')
    when auth.uid() is null and auth.jwt()->>'session_id' is null
      and auth.jwt()->>'iss' = 'ocm-local-native'
      and auth.jwt()->>'ocm_native' ~ '^[0-9a-f]{64}$'
      then auth.jwt()->>'ocm_native'
  end
$function$;

CREATE POLICY "partition_insert" ON "public"."memory_partitions"
  FOR INSERT
  TO "authenticated"
  WITH CHECK (((partition_key = ( SELECT (auth.jwt() ->> 'ocm_partition'::text)
  WHERE ((auth.uid() IS NULL) AND ((auth.jwt() ->> 'session_id'::text) IS NULL) AND ((auth.jwt() ->> 'iss'::text) = 'ocm-local-snapshot'::text)))) AND (revision = 1)));

CREATE POLICY "partition_read" ON "public"."memory_partitions"
  FOR SELECT
  TO "authenticated"
  USING ((partition_key = ( SELECT (auth.jwt() ->> 'ocm_partition'::text)
  WHERE ((auth.uid() IS NULL) AND ((auth.jwt() ->> 'session_id'::text) IS NULL) AND ((auth.jwt() ->> 'iss'::text) = 'ocm-local-snapshot'::text)))));

CREATE POLICY "partition_update" ON "public"."memory_partitions"
  FOR UPDATE
  TO "authenticated"
  USING ((partition_key = ( SELECT (auth.jwt() ->> 'ocm_partition'::text)
  WHERE ((auth.uid() IS NULL) AND ((auth.jwt() ->> 'session_id'::text) IS NULL) AND ((auth.jwt() ->> 'iss'::text) = 'ocm-local-snapshot'::text)))))
  WITH CHECK ((partition_key = ( SELECT (auth.jwt() ->> 'ocm_partition'::text)
  WHERE ((auth.uid() IS NULL) AND ((auth.jwt() ->> 'session_id'::text) IS NULL) AND ((auth.jwt() ->> 'iss'::text) = 'ocm-local-snapshot'::text)))));

CREATE POLICY "record_owner" ON "public"."memory_records"
  FOR SELECT
  TO "authenticated"
  USING ((tenant = ( SELECT public.memory_tenant() AS memory_tenant)));

CREATE POLICY "version_owner" ON "public"."memory_versions"
  FOR SELECT
  TO "authenticated"
  USING ((tenant = ( SELECT public.memory_tenant() AS memory_tenant)));

REVOKE ALL ON FUNCTION "public"."memory_session_allowed"() FROM PUBLIC, "authenticated";

REVOKE ALL ON FUNCTION "public"."memory_session_allowed"() FROM "postgres";

GRANT EXECUTE ON FUNCTION "public"."memory_session_allowed"() TO "postgres";

REVOKE ALL ON FUNCTION "public"."memory_session_allowed"() FROM PUBLIC, "service_role";

REVOKE ALL ON TABLE "public"."memory_records" FROM "authenticated";

REVOKE ALL ON TABLE "public"."memory_records" FROM PUBLIC, "authenticated";

REVOKE ALL ON TABLE "public"."memory_versions" FROM "authenticated";

REVOKE ALL ON TABLE "public"."memory_versions" FROM PUBLIC, "authenticated";
