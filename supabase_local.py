"""Start an isolated development service using only the local CLI stack."""

import json
import os
import subprocess


def configure():
    status = json.loads(subprocess.check_output(["supabase", "status", "-o", "json"]))
    if status.get("API_URL") != "http://127.0.0.1:54321":
        raise SystemExit("Expected the default loopback API")
    names = ["API_URL", "ANON_KEY"]
    if os.getenv("OCM_SUPABASE_MODE") != "native-auth":
        subprocess.run(
            [
                "docker",
                "exec",
                "supabase_db_ocm-local-dev",
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "insert into public.memory_local_compat values (true) on conflict do nothing",
            ],
            check=True,
            capture_output=True,
        )
        names.append("JWT_SECRET")
    for name in names:
        if not status.get(name):
            raise SystemExit(f"Missing local {name}")
        key = "URL" if name == "API_URL" else name
        os.environ["OCM_SUPABASE_" + key] = status[name]


if __name__ == "__main__":
    import uvicorn

    configure()
    uvicorn.run("service:app", host="127.0.0.1", port=18120)
