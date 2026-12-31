-- Empty on new deployments. Only the loopback launcher opts in.
create table public.memory_local_compat (enabled boolean primary key check (enabled));
alter table public.memory_local_compat enable row level security;
revoke all on public.memory_local_compat from public, anon, authenticated, service_role;
grant select on public.memory_local_compat to authenticated;
create policy read_local_flag on public.memory_local_compat for select to authenticated using (true);

create table public.memory_partitions (
    partition_key text primary key,
    revision bigint not null check (revision > 0),
    payload text not null
);

alter table public.memory_partitions enable row level security;
revoke all on public.memory_partitions from public, anon, authenticated;
grant select, insert, update on public.memory_partitions to authenticated;

create policy partition_read on public.memory_partitions
    for select to authenticated
    using (partition_key = (select auth.jwt() ->> 'ocm_partition' where exists (select 1 from public.memory_local_compat) and auth.uid() is null and auth.jwt()->>'session_id' is null and auth.jwt()->>'iss' = 'ocm-local-snapshot'));
create policy partition_insert on public.memory_partitions
    for insert to authenticated
    with check (partition_key = (select auth.jwt() ->> 'ocm_partition' where exists (select 1 from public.memory_local_compat) and auth.uid() is null and auth.jwt()->>'session_id' is null and auth.jwt()->>'iss' = 'ocm-local-snapshot') and revision = 1);
create policy partition_update on public.memory_partitions
    for update to authenticated
    using (partition_key = (select auth.jwt() ->> 'ocm_partition' where exists (select 1 from public.memory_local_compat) and auth.uid() is null and auth.jwt()->>'session_id' is null and auth.jwt()->>'iss' = 'ocm-local-snapshot'))
    with check (partition_key = (select auth.jwt() ->> 'ocm_partition' where exists (select 1 from public.memory_local_compat) and auth.uid() is null and auth.jwt()->>'session_id' is null and auth.jwt()->>'iss' = 'ocm-local-snapshot'));
