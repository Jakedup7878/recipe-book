"""Run the whole app on your computer, with accounts and recipes saved between restarts.

    infra\\.venv\\Scripts\\python.exe backend\\local_dev.py            # start (or resume)
    infra\\.venv\\Scripts\\python.exe backend\\local_dev.py --reset    # wipe local data first
    infra\\.venv\\Scripts\\python.exe backend\\local_dev.py --empty    # first run without sample data

Then open http://127.0.0.1:8001/ for the website or /docs for the API. Nothing
touches AWS. Local data lives in backend/.localdata/:

  accounts.sqlite3  accounts (local_cognito.py; passwords are hashed)
  recipes.json      recipes, comments, families and preferences

Recipes run on moto's in-memory DynamoDB, which is saved to recipes.json after
every successful change and loaded back on startup. On the very first run, the
test accounts in TEST_ACCOUNTS and some sample recipes are created.

Photos are checked in this process instead of by AWS, and saved under media/ in the
data folder (uploads under media/photos/, approved copies under media/checked/, as in the
real bucket). To see a rejected photo locally, upload an image narrower than 50 pixels.

No email is sent: sign-up and password-reset codes are printed in this
terminal. In /docs or curl, an `X-Dev-User: someone` header acts as that
user without signing in.
"""

import argparse
import importlib
import json
import os
import re
import shutil
import sys
import urllib.parse
import warnings

import boto3
import uvicorn
from botocore.exceptions import ClientError
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from moto import mock_aws
from starlette.concurrency import run_in_threadpool

import devtools
from local_cognito import CognitoError, LocalUserPool

TABLE_NAME = "recipes-local"
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA_DIR = os.path.join(BACKEND_DIR, ".localdata")
PHOTO_CHECK_DIR = os.path.join(BACKEND_DIR, "photo_check")
FRONTEND_DIR =os.path.join(BACKEND_DIR, "..", "frontend")

# Local-only test accounts, created on the first run: (email, display name, password).
TEST_ACCOUNTS = [
    ("alice@example.com", "Alice", "Recipes4Alice"),
    ("bob@example.com", "Bob", "Recipes4Bobby"),
    ("carol@example.com", "Carol", "Recipes4Carol"),
]

SAMPLE_RECIPES = [
    ("bob@example.com", {
        "title": "Brown Butter Pumpkin Bread",
        "description": "Moist, warmly spiced and nutty from browned butter. Makes one loaf.",
        "ingredients": ["1/2 cup butter", "1 3/4 cups flour", "1 cup pumpkin purée", "3/4 cup brown sugar",
                        "2 eggs", "2 tsp pumpkin pie spice", "1 tsp baking soda", "1/2 tsp salt"],
        "steps": ["Brown the butter in a small pan until nutty; cool 10 minutes.",
                  "Whisk the flour, spice, baking soda and salt.",
                  "Beat the butter, sugar, eggs and pumpkin, then fold in the dry ingredients.",
                  "Bake in a lined loaf pan at 350°F for 55–60 minutes."],
    }),
    ("alice@example.com", {
        "title": "Apple Cider Glazed Chicken",
        "description": "A weeknight skillet dinner with a sticky, tangy cider glaze.",
        "ingredients": ["4 chicken thighs", "1 cup apple cider", "2 tbsp Dijon mustard", "1 tbsp maple syrup",
                        "2 sprigs thyme"],
        "steps": ["Sear the chicken skin-side down until golden.",
                  "Add the cider, mustard, maple and thyme; simmer until thick and glossy.",
                  "Spoon the glaze over the chicken and serve."],
    }),
    ("alice@example.com", {
        "title": "Grandma's Sweet Potato Pie",
        "description": "The family Thanksgiving pie. Shared with family only.",
        "ingredients": ["2 cups mashed sweet potato", "1 cup evaporated milk", "3/4 cup sugar", "2 eggs",
                        "1 tsp vanilla", "1 unbaked pie crust"],
        "steps": ["Blend everything except the crust until smooth.",
                  "Pour into the crust and bake at 350°F for 50 minutes, until just set."],
        "visibility": "family",
    }),
    ("alice@example.com", {
        "title": "Cornbread Dressing",
        "description": "Still working out the amounts. A draft, so only Alice can see it.",
        "ingredients": ["1 pan day-old cornbread", "2 celery stalks", "1 onion", "2 cups chicken stock"],
        "visibility": "draft",  # no steps yet: a draft needs only a title
    }),
]


# ---------- recipe data snapshot ----------

def save_snapshot(path):
    """Writes every item except rate-limit counters to `path` (DynamoDB JSON), atomically."""
    client = boto3.client("dynamodb")
    items = []
    for page in client.get_paginator("scan").paginate(TableName=TABLE_NAME):
        items += [item for item in page["Items"] if not item["pk"]["S"].startswith("RATE#")]
    temp_path = f"{path}.tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "table": TABLE_NAME, "items": items}, handle, ensure_ascii=False)
    os.replace(temp_path, path)  # never leaves a half-written file behind


def load_snapshot(path):
    """Loads a snapshot written by save_snapshot. Returns how many items were restored."""
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8") as handle:
        items = json.load(handle)["items"]
    client = boto3.client("dynamodb")
    for start in range(0, len(items), 25):  # BatchWriteItem takes up to 25 items
        request = {TABLE_NAME: [{"PutRequest": {"Item": item}} for item in items[start:start + 25]]}
        while request:
            request = client.batch_write_item(RequestItems=request).get("UnprocessedItems") or None
    return len(items)


# ---------- photos ----------

JPEG_FRAME_MARKERS = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}  # the "start of frame" markers carry the size
MEDIA_KEY = re.compile(r"^photos/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/(full|thumb)$")
TINY_PHOTO_WIDTH = 50  # narrower than this is "rejected", so the rejected path can be tried by hand


def jpeg_width(data):
    """The pixel width from a JPEG's frame header, or None if it can't be found. Plain byte reading,
    so the local server needs no image library."""
    if data[:2] != b"\xff\xd8":
        return None
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            return None
        marker = data[pos + 1]
        if marker == 0xFF:  # padding before a marker
            pos += 1
        elif marker in JPEG_FRAME_MARKERS:
            return int.from_bytes(data[pos + 7:pos + 9], "big") if pos + 9 <= len(data) else None
        elif marker == 0x01 or 0xD0 <= marker <= 0xD9:  # markers with no length
            pos += 2
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


ORIGINALS = []  # (module, name, original) for everything build_local_app swaps out


def undo_swaps():
    """Puts back the real photo functions. The server never needs this (it runs until the process
    ends), but tests build several local apps in one process and share these modules with other tests."""
    while ORIGINALS:
        module, name, original = ORIGINALS.pop()
        setattr(module, name, original)


def local_detect_labels(image):
    """Stands in for Rekognition: a very narrow image counts as violent. The browser never
    enlarges a photo, so a tiny upload is the way to see the rejected path."""
    width = jpeg_width(image)
    if width is not None and width < TINY_PHOTO_WIDTH:
        return [{"Name": "Violence", "Confidence": 99}]
    return []


def save_media(media_dir, bucket):
    """Makes the files under media_dir match the bucket: adds new objects, removes deleted ones
    (a rejected or deleted photo must not come back after a restart)."""
    s3 = boto3.client("s3")
    keys = set()
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
        for obj in page.get("Contents", []):
            keys.add(obj["Key"])
            path = os.path.join(media_dir, *obj["Key"].split("/"))
            if not os.path.exists(path) or os.path.getsize(path) != obj["Size"]:
                write_media_file(path, s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read())
    for folder, _, names in os.walk(media_dir):
        for name in names:
            path = os.path.join(folder, name)
            if os.path.relpath(path, media_dir).replace(os.sep, "/") not in keys:
                os.remove(path)


def write_media_file(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.tmp", "wb") as handle:
        handle.write(data)
    os.replace(f"{path}.tmp", path)  # never leaves a half-written photo behind


def load_media(media_dir, bucket):
    """Puts the saved photos back into the (empty, in-memory) bucket. Returns how many."""
    s3 = boto3.client("s3")
    count = 0
    for folder, _, names in os.walk(media_dir):
        for name in names:
            if name.endswith(".tmp"):
                continue
            path = os.path.join(folder, name)
            key = os.path.relpath(path, media_dir).replace(os.sep, "/")
            with open(path, "rb") as handle:
                s3.put_object(Bucket=bucket, Key=key, Body=handle.read(), ContentType="image/jpeg")
            count += 1
    return count


# ---------- first-run sample data ----------

def seed(app, pool):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from fastapi.testclient import TestClient
    as_user = {}
    for email, name, password in TEST_ACCOUNTS:
        pool.admin_create_confirmed_user(email, name, password)
        auth = pool.handle("InitiateAuth", {"ClientId": pool.client_id, "AuthFlow": "USER_PASSWORD_AUTH",
                                            "AuthParameters": {"USERNAME": email, "PASSWORD": password}})
        as_user[email] = {"Authorization": f"Bearer {auth['AuthenticationResult']['IdToken']}"}
    client = TestClient(app)
    for email, _, _ in TEST_ACCOUNTS:
        client.get("/me", headers=as_user[email])  # creates each profile from the token's name
    family = client.post("/families", json={"name": "The Washingtons"}, headers=as_user["alice@example.com"]).json()
    client.post("/families/join", json={"inviteCode": family["inviteCode"]}, headers=as_user["bob@example.com"])
    recipe_ids = {}
    for email, recipe in SAMPLE_RECIPES:
        created = client.post("/recipes", json=recipe, headers=as_user[email]).json()
        recipe_ids[recipe["title"]] = created["recipeId"]
        if email == "bob@example.com":
            client.post(f"/recipes/{created['recipeId']}/comments", headers=as_user["alice@example.com"],
                        json={"text": "Made this twice already. The brown butter is everything."})
            client.post(f"/recipes/{created['recipeId']}/comments", headers=as_user["carol@example.com"],
                        json={"text": "Can I swap the eggs for flax?"})
    # A second family, so Alice is in two (accounts can belong to several).
    riveras = client.post("/families", json={"name": "The Rivera Kitchen"}, headers=as_user["carol@example.com"]).json()
    client.post("/families/join", json={"inviteCode": riveras["inviteCode"]}, headers=as_user["alice@example.com"])
    # Alice shares her pie with both of her families (one recipe can go to several).
    pie_id = recipe_ids["Grandma's Sweet Potato Pie"]
    client.put(f"/recipes/{pie_id}/sharing", headers=as_user["alice@example.com"],
               json={"visibility": "family", "familyIds": [family["familyId"], riveras["familyId"]]})
    client.post("/recipes", headers=as_user["carol@example.com"], json={
        "title": "Abuela's Pozole Rojo",
        "description": "Sunday pozole for the whole family.",
        "ingredients": ["2 lb pork shoulder", "1 can hominy", "4 guajillo chiles", "1 onion", "4 garlic cloves"],
        "steps": ["Simmer the pork with onion and garlic until tender.",
                  "Blend the soaked chiles and stir them in with the hominy.",
                  "Serve with cabbage, radish and lime."],
        "visibility": "family",
    })


# ---------- app wiring ----------

def build_local_app(data_dir=DEFAULT_DATA_DIR, seed_first_run=True, announce=print):
    """Returns the FastAPI app wired to the local user pool and saved recipe data.

    Must be called inside moto's mock_aws(). Returns (app, pool).
    """
    devtools.use_fake_aws(TABLE_NAME)
    os.environ["LOCAL_DEV_HEADERS"] = "1"
    os.makedirs(data_dir, exist_ok=True)
    snapshot_path = os.path.join(data_dir, "recipes.json")

    media_dir = os.path.join(data_dir, "media")
    devtools.create_table(TABLE_NAME)
    restored = load_snapshot(snapshot_path)
    pool = LocalUserPool(os.path.join(data_dir, "accounts.sqlite3"),
                         region=os.environ["AWS_DEFAULT_REGION"], announce=announce)
    first_run = restored == 0 and pool.user_count() == 0

    main = importlib.reload(sys.modules["main"]) if "main" in sys.modules else importlib.import_module("main")
    main.local_token_verifier = pool.verify_id_token
    app = main.app
    photos = sys.modules["photos"]  # the module main.py calls, so replacing its functions works everywhere
    if PHOTO_CHECK_DIR not in sys.path:
        sys.path.insert(0, PHOTO_CHECK_DIR)
    check = importlib.import_module("check")  # the photo-check Lambda's code, run in this process
    devtools.create_media_bucket(photos.MEDIA_BUCKET)
    load_media(media_dir, photos.MEDIA_BUCKET)

    @app.get("/config.json", include_in_schema=False)
    def local_config():
        # Same-origin API and a same-origin stand-in for the Cognito endpoint.
        return {"apiUrl": "", "cognitoEndpoint": "/local-cognito", "clientId": pool.client_id, "localDev": True}

    @app.post("/local-cognito", include_in_schema=False)
    async def local_cognito(request: Request):
        """Speaks the Cognito user pool JSON protocol, answered by the local SQLite pool."""
        action = request.headers.get("x-amz-target", "").rsplit(".", 1)[-1]
        try:
            body = await request.json()
            return await run_in_threadpool(pool.handle, action, body)
        except CognitoError as error:
            return JSONResponse({"__type": error.code, "message": error.message}, status_code=400)
        except ValueError:
            return JSONResponse({"__type": "SerializationException", "message": "Body must be JSON."},
                                status_code=400)

    # A browser can't upload to moto running inside this process, so signed uploads and
    # downloads are swapped for same-origin routes. `issued` holds the keys POST /photos has
    # handed out and each one's size cap, standing in for what the real signed policy pins.
    issued = {}

    def local_presign_upload(key, content_type, max_bytes):
        issued[key] = max_bytes
        return {"url": "/local-media", "fields": {"key": key, "Content-Type": content_type,
                                                  "tagging": photos.UNATTACHED_TAGGING}}

    # The photo check runs in this process, against the same fake S3 and table, with the
    # Rekognition call replaced by a stand-in.
    swaps = [(photos, "presign_upload", local_presign_upload),
             (photos, "presign_download", lambda key: f"/local-media/{key}"),
             (check, "S3", boto3.client("s3")),
             (check, "TABLE", boto3.resource("dynamodb").Table(TABLE_NAME)),
             (check, "detect_labels", local_detect_labels)]
    undo_swaps()  # a second app in the same process must not remember the first one's originals
    for module, name, replacement in swaps:
        ORIGINALS.append((module, name, getattr(module, name)))
        setattr(module, name, replacement)

    @app.post("/local-media", include_in_schema=False)
    async def local_media_upload(request: Request):
        """Takes the same form fields the real presigned POST takes, and refuses what its policy would."""
        form = await request.form()
        key, upload = form.get("key"), form.get("file")
        if (key not in issued or form.get("Content-Type") != "image/jpeg"
                or form.get("tagging") != photos.UNATTACHED_TAGGING or not hasattr(upload, "read")):
            return JSONResponse({"message": "That upload was not agreed to by the API."}, status_code=400)
        data = await upload.read()
        if not 1 <= len(data) <= issued[key]:
            return JSONResponse({"message": "That file is empty or too large."}, status_code=400)

        def store():
            boto3.client("s3").put_object(Bucket=photos.MEDIA_BUCKET, Key=key, Body=data, ContentType="image/jpeg",
                                          Tagging="state=unattached")
            write_media_file(os.path.join(media_dir, *key.split("/")), data)
            if key.endswith("/full"):  # S3 would tell the Lambda about this object
                event = {"Records": [{"s3": {"bucket": {"name": photos.MEDIA_BUCKET},
                                             "object": {"key": urllib.parse.quote_plus(key)}}}]}
                try:
                    check.handler(event, None)
                except Exception as error:  # like the real one: the photo just stays pending
                    announce(f"Photo check did not finish for {key}: {error}")
        await run_in_threadpool(store)
        return Response(status_code=204)

    @app.get("/local-media/{key:path}", include_in_schema=False)
    def local_media_download(key: str):
        try:
            body = boto3.client("s3").get_object(Bucket=photos.MEDIA_BUCKET, Key=key)["Body"].read()
        except ClientError:
            return JSONResponse({"message": "Not found."}, status_code=404)
        return Response(body, media_type="image/jpeg")

    @app.middleware("http")
    async def save_after_changes(request: Request, call_next):
        response = await call_next(request)
        if (request.method in ("POST", "PUT", "DELETE") and response.status_code < 400
                and request.url.path != "/local-cognito"):
            await run_in_threadpool(save_snapshot, snapshot_path)
            await run_in_threadpool(save_media, media_dir, photos.MEDIA_BUCKET)
        # Browsers re-check every file on each load (a quick "not modified" when unchanged),
        # so an edited app.js or theme.js shows up on the next reload.
        if request.method == "GET":
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    if first_run and seed_first_run:
        seed(app, pool)
        save_snapshot(snapshot_path)
    # Mounted last so the API routes above take priority over static files.
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="site")
    app.state.local_summary = {"first_run": first_run, "restored_items": restored, "accounts": pool.user_count()}
    return app, pool


def main_cli():
    parser = argparse.ArgumentParser(description="Run Recipe Book locally.")
    parser.add_argument("--reset", action="store_true", help="delete saved local accounts and recipes first")
    parser.add_argument("--empty", action="store_true", help="on a first run, skip the sample accounts and recipes")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="where local data is saved")
    args = parser.parse_args()

    if args.reset and os.path.isdir(args.data_dir):
        shutil.rmtree(args.data_dir)
        print(f"Deleted local data in {args.data_dir}")
    with mock_aws():
        app, pool = build_local_app(args.data_dir, seed_first_run=not args.empty,
                                    announce=lambda line: print(line, flush=True))
        summary = app.state.local_summary
        if summary["first_run"]:
            print("\nFirst run: created local data in", args.data_dir)
            if not args.empty:
                print("Test accounts:")
                for email, name, password in TEST_ACCOUNTS:
                    print(f"  {name:<6} {email:<20} password: {password}")
        else:
            print(f"\nLoaded {summary['accounts']} accounts and {summary['restored_items']} saved items "
                  f"from {args.data_dir} (use --reset to start over)")
        print()
        try:
            uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8001")))
        finally:
            pool.close()


if __name__ == "__main__":
    main_cli()
