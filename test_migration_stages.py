"""Replay the release one migration at a time on an empty disposable local CLI stack."""

import os
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.mark.skipif(
    os.getenv("TEST_MIGRATION_STAGES") != "1", reason="needs isolated empty CLI stack"
)
def test_stages(tmp_path):
    root = Path(__file__).resolve().parent
    work = tmp_path
    project = "ocm-stage-" + uuid4().hex[:12]
    config = (root / "supabase/config.jsonc").read_text()
    assert '"project_id": "ocm-local-dev"' in config
    (work / "supabase").mkdir()
    (work / "supabase/config.jsonc").write_text(
        config.replace("ocm-local-dev", project).replace("5432", "5832")
    )
    assert (
        subprocess.check_output(
            [
                "docker",
                "network",
                "inspect",
                "-f",
                '{{index .Options "com.docker.network.bridge.host_binding_ipv4"}}',
                "ocm-loopback",
            ],
            text=True,
        ).strip()
        == "127.0.0.1"
    )
    try:
        subprocess.run(
            [
                "supabase",
                "start",
                "--network-id",
                "ocm-loopback",
                "-x",
                "studio,imgproxy,logflare,vector,realtime,storage-api,edge-runtime,mailpit,postgres-meta,supavisor",
            ],
            cwd=work,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        verify_stages(root, work, project)
    finally:
        subprocess.run(
            ["supabase", "stop", "--project-id", project, "--no-backup"],
            cwd=work,
            check=True,
            capture_output=True,
        )


def verify_stages(root, work, project):
    assert not (work / "supabase/.temp/project-ref").exists()
    container = "supabase_db_" + project

    def sql(query):
        return subprocess.check_output(
            [
                "docker",
                "exec",
                container,
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                "-Atc",
                query,
            ],
            text=True,
        ).strip()

    assert (
        subprocess.check_output(
            ["docker", "port", container, "5432/tcp"], text=True
        ).strip()
        == "127.0.0.1:58322"
    )
    assert (
        sql(
            "select count(*) from pg_class where relnamespace='public'::regnamespace and relkind='r'"
        )
        == "0"
    )
    folder = work / "supabase/migrations"
    folder.mkdir(exist_ok=True)
    assert not list(folder.glob("*.sql"))
    files = sorted((root / "supabase/migrations").glob("*.sql"))
    for n, file in enumerate(files, 1):
        shutil.copyfile(file, folder / file.name)
        subprocess.run(
            ["supabase", "migration", "up"], cwd=work, check=True, capture_output=True
        )
        assert sql("select count(*) from supabase_migrations.schema_migrations") == str(
            n
        )
        assert (
            sql(
                "select count(*) from pg_class where relnamespace='public'::regnamespace and relkind='r' and not relrowsecurity"
            )
            == "0"
        )
        assert (
            sql("""select count(*) from pg_proc p join pg_roles r on r.oid=p.proowner
          where pronamespace='public'::regnamespace and proname like 'memory_%' and prosecdef
          and (rolname <> 'postgres' or not coalesce(proconfig @> array['search_path=""'],false))""")
            == "0"
        )
        if file.name < "20261231190714":
            assert (
                sql("""select count(*) from pg_class c cross join pg_roles r
              where c.relnamespace='public'::regnamespace and c.relkind='r'
              and r.rolname in ('anon','authenticated','service_role')
              and has_table_privilege(r.oid,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')""")
                == "0"
            )
            assert (
                sql("""select count(*) from pg_proc p cross join pg_roles r
              where pronamespace='public'::regnamespace and proname like 'memory_%'
              and r.rolname in ('anon','authenticated','service_role')
              and has_function_privilege(r.oid,p.oid,'EXECUTE')""")
                == "0"
            )
    assert (
        sql("""select count(*) from pg_proc where pronamespace='public'::regnamespace and proname like 'memory_%'
      and has_function_privilege('authenticated',oid,'execute') and not has_function_privilege('anon',oid,'execute')
      and not has_function_privilege('service_role',oid,'execute')""")
        == "3"
    )
    assert (
        sql("""select count(*) from pg_class where relnamespace='public'::regnamespace and relname in ('memory_records','memory_versions')
      and has_table_privilege('authenticated',oid,'SELECT') and not has_table_privilege('authenticated',oid,'INSERT,UPDATE,DELETE,TRUNCATE')""")
        == "2"
    )
    assert sql("select count(*) from public.memory_local_compat") == "0"
