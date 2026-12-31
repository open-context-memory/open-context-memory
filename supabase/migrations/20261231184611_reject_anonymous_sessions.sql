SET local check_function_bodies = off;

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
      and coalesce(auth.jwt()->>'is_anonymous', 'false') = 'false'
      and (s.not_after is null or s.not_after > now())
      and m.space = current_setting('request.headers', true)::jsonb->>'x-ocm-space'
  ) end
$function$;
