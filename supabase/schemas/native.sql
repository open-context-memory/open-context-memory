create table public.memory_memberships (
  user_id uuid not null references auth.users(id) on delete cascade,
  space text not null check (space ~ '^[a-zA-Z0-9_-]{1,64}$'),
  primary key (user_id, space)
);
alter table public.memory_memberships enable row level security;
revoke all on public.memory_memberships from public, anon, authenticated;

-- The sole privileged session lookup has no arguments and discloses one boolean.
create function public.memory_session_allowed() returns boolean language sql stable
security definer set search_path = '' as $$
  select exists (
    select 1
    from public.memory_memberships m
    join auth.sessions s on s.user_id = m.user_id
    where m.user_id = auth.uid() and s.id = (auth.jwt()->>'session_id')::uuid
      and coalesce(auth.jwt()->>'is_anonymous', 'false') = 'false'
      and (s.not_after is null or s.not_after > now())
      and m.space = current_setting('request.headers', true)::jsonb->>'x-ocm-space'
  )
$$;
revoke execute on function public.memory_session_allowed() from public, anon, service_role;
grant execute on function public.memory_session_allowed() to authenticated;

create function public.memory_tenant() returns text language sql stable
security invoker set search_path = '' as $$
  select case
    when auth.uid() is not null and public.memory_session_allowed()
      then 'auth:' || auth.uid()::text || ':' ||
           (current_setting('request.headers', true)::jsonb->>'x-ocm-space')
    when exists (select 1 from public.memory_local_compat) and auth.uid() is null and auth.jwt()->>'session_id' is null
      and auth.jwt()->>'iss' = 'ocm-local-native'
      and auth.jwt()->>'ocm_native' ~ '^[0-9a-f]{64}$'
      then auth.jwt()->>'ocm_native'
  end
$$;
revoke execute on function public.memory_tenant() from public, anon, service_role;
grant execute on function public.memory_tenant() to authenticated;

create table public.memory_versions (
  tenant text primary key, revision bigint not null check (revision > 0)
);
create table public.memory_records (
  tenant text not null references public.memory_versions(tenant),
  collection text not null, item text not null, position integer not null,
  content text not null, primary key (tenant, collection, item)
);
alter table public.memory_versions enable row level security;
alter table public.memory_records enable row level security;
revoke all on public.memory_versions, public.memory_records from public, anon, authenticated;
grant select on public.memory_versions to authenticated;
grant select on public.memory_records to authenticated;
create policy version_owner on public.memory_versions for select to authenticated
  using (tenant = (select public.memory_tenant()));
create policy record_owner on public.memory_records for select to authenticated
  using (tenant = (select public.memory_tenant()));

create function public.memory_commit(expected bigint, changes jsonb, removals jsonb)
returns boolean language plpgsql security definer set search_path = '' as $$
declare owner_key text := public.memory_tenant();
  entry jsonb; payload jsonb; is_map boolean;
begin
  if owner_key is null then
    raise insufficient_privilege using message = 'Space access denied';
  end if;
  if expected is null or expected < 0
     or jsonb_typeof(changes) is distinct from 'array'
     or jsonb_typeof(removals) is distinct from 'array'
     or octet_length(changes::text) + octet_length(removals::text) > 33554432 then
    raise invalid_parameter_value using message = 'Invalid commit envelope';
  end if;
  if jsonb_array_length(changes) + jsonb_array_length(removals) > 20000 then
    raise invalid_parameter_value using message = 'Too many records';
  end if;
  if owner_key like 'auth:%' then
    for entry in select value from jsonb_array_elements(changes || removals) loop
      if jsonb_typeof(entry) is distinct from 'object'
         or jsonb_typeof(entry->'collection') is distinct from 'string'
         or entry->>'collection' not in ('sessions','documents','requests','scopes','vectors','enrichment','schemas','traces','rows','judgements')
         or jsonb_typeof(entry->'item') is distinct from 'string'
         or entry->>'item' !~ '^([0-9a-f]{64}(:[0-9]{1,10})?)?$' then
        raise invalid_parameter_value using message = 'Invalid record key';
      end if;
    end loop;
    for entry in select value from jsonb_array_elements(changes) loop
      if jsonb_typeof(entry->'content') is distinct from 'string'
         or jsonb_typeof(entry->'pos') is distinct from 'number'
         or entry - array['collection','item','content','pos'] <> '{}'::jsonb then
        raise invalid_parameter_value using message = 'Invalid change';
      end if;
      payload := (entry->>'content')::jsonb;
      is_map := entry->>'collection' in ('sessions','documents','requests','scopes','vectors','enrichment','schemas');
      if entry->>'item' = '' then
        if entry->>'pos' <> '-1' or payload <> (case when is_map then '["map"]' else '["list"]' end)::jsonb then
          raise invalid_parameter_value using message = 'Invalid collection marker';
        end if;
      elsif entry->>'pos' !~ '^[0-9]{1,9}$'
         or (not is_map and jsonb_typeof(payload) <> 'object')
         or (is_map and (jsonb_typeof(payload) <> 'array' or jsonb_typeof(payload->0) is distinct from 'string'
             or payload->1 is null or payload->2 is not null
             or jsonb_typeof(payload->1) <> case entry->>'collection'
               when 'scopes' then 'boolean' when 'requests' then 'array' else 'object' end)) then
        raise invalid_parameter_value using message = 'Invalid record value';
      end if;
    end loop;
    if exists (select 1 from jsonb_array_elements(removals) r
               where r - array['collection','item'] <> '{}'::jsonb)
       or exists (select 1 from jsonb_array_elements(changes || removals) r
                  group by r->>'collection', r->>'item' having count(*) > 1) then
      raise invalid_parameter_value using message = 'Invalid or duplicate mutation';
    end if;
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
$$;
revoke execute on function public.memory_commit(bigint,jsonb,jsonb) from public, anon, service_role;
grant execute on function public.memory_commit(bigint,jsonb,jsonb) to authenticated;
