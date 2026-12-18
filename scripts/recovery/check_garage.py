import json
import os
import secrets
import sqlite3
import sys

if sys.argv[1]:
    with open("/generation.json") as source:
        if json.load(source)["backup"] != sys.argv[1]:
            raise SystemExit("unexpected backup generation")
try:
    db = sqlite3.connect("file:/meta/db.sqlite?mode=rw", uri=True)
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
    config.write(
        '''metadata_dir = "/meta"
data_dir = "/data"
db_engine = "sqlite"
replication_factor = 1
rpc_bind_addr = "127.0.0.1:3901"
rpc_public_addr = "127.0.0.1:3901"
rpc_secret = "'''
        + secrets.token_hex(32)
        + """"
[s3_api]
api_bind_addr = "0.0.0.0:3900"
s3_region = """
        + json.dumps(os.environ["REGION"])
    )
