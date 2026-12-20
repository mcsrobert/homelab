import json
import os
import secrets
import sqlite3
import sys

backup, base = sys.argv[1], json.loads(sys.argv[2])
if backup:
    with open("/generation.json") as source:
        if json.load(source) != json.loads(backup):
            raise SystemExit("unexpected backup generation")
try:
    db = sqlite3.connect(f"file:{base['metadata_dir']}/db.sqlite?mode=rw", uri=True)
    db.execute("PRAGMA temp_store=MEMORY")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise SystemExit("Garage metadata failed integrity check")
    objects = db.execute("SELECT count(*) FROM tree_object_COLON_table").fetchone()[0]
    db.close()
except sqlite3.DatabaseError as error:
    raise SystemExit(f"Garage metadata unreadable: {error}")
if not objects:
    raise SystemExit("Garage metadata lists no objects")
print(f"Garage metadata ok: {objects} objects", flush=True)
with open("/config/garage.toml", "w") as config:
    settings = {
        **base,
        "rpc_bind_addr": "127.0.0.1:3901",
        "rpc_public_addr": "127.0.0.1:3901",
        "rpc_secret": secrets.token_hex(32),
    }
    for key, value in settings.items():
        config.write(f"{key} = {json.dumps(value)}\n")
    config.write("[s3_api]\n")
    config.write('api_bind_addr = "0.0.0.0:3900"\n')
    config.write(f"s3_region = {json.dumps(os.environ['REGION'])}\n")
