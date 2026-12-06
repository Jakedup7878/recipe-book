"""Recipe Book API (FastAPI): accounts, recipes, comments and families.

On AWS this runs in Lambda behind an API Gateway HTTP API; Mangum turns the
API Gateway event into an ASGI request. Routes other than /public/* are
protected by a Cognito JWT authorizer at API Gateway, so a verified token's
claims arrive in the event at requestContext.authorizer.jwt.claims.

Single-table layout (pk / sk):
  USER#<sub>        PROFILE              account profile, holds familyIds (a string set)
  RECIPE#<id>       META                 recipe; family-only ones hold familyIds; gsi1pk = PUBLIC if public;
                                         a draft has neither, so it's in no feed
  RECIPE#<id>       SHARE#<familyId>     puts a family-only recipe in one family's feed (gsi1pk = FAMILYFEED#<id>)
  RECIPE#<id>       COMMENT#<commentId>  comment on a recipe
  FAMILY#<id>       META                 family name, owner, invite code
  FAMILY#<id>       MEMBER#<sub>         family membership
  INVITE#<code>     META                 invite code -> familyId
  USER#<sub>        PHOTO#<id>           an uploaded recipe photo (TTL until it's attached to a recipe step)
  RATE#...          W#<window>           rate limiter counters (TTL)

Indexes: gsi1 (gsi1pk, gsi1sk) holds the feeds; byAuthor (authorId, createdAt)
finds everything one account wrote (recipes, and comments, which are skipped).

Text is checked before it's saved (moderation.py): public recipes, comments on them and
display names against every content rule and for web links; family names for crime and
web links; everything else (family recipes, drafts, their comments) for crime only.
"""

import datetime
import logging
import os
import secrets
import time
import uuid
from typing import Annotated, Literal

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from mangum import Mangum
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from starlette.exceptions import HTTPException as StarletteHTTPException

import moderation
import photos
import ratelimit

LOG = logging.getLogger(__name__)
IN_LAMBDA = "AWS_LAMBDA_FUNCTION_NAME" in os.environ
TABLE = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
FEED_LIMIT = 50
MY_RECIPES_LIMIT = 500  # "My recipes" has no paging yet
MAX_FAMILIES = 10  # per account; keeps the home feed to a handful of queries
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# A recipe form's submissionId becomes its recipe ID through this (uuid5), so the same
# submission always names the same recipe. Never change it: old IDs would stop matching.
SUBMISSION_NAMESPACE = uuid.UUID("5d3f6a0e-2c4b-4f7e-9a51-7b0c2e8d4f16")
DUPLICATE_COMMENT_SECONDS = 600  # the same comment posted again within this is saved once

app = FastAPI(
    title="Recipe Book API",
    version="1.0.0",
    # API Gateway only forwards the routes defined in infra/recipe_stack.py, so
    # the docs are only reachable when running locally.
    docs_url=None if IN_LAMBDA else "/docs",
    redoc_url=None,
    openapi_url=None if IN_LAMBDA else "/openapi.json",
)


# ---------- errors ----------

class ApiError(Exception):
    def __init__(self, status, message, headers=None, **fields):
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers
        self.fields = fields  # extra keys for the JSON body, e.g. recipeId


@app.exception_handler(ApiError)
def api_error_handler(request, error: ApiError):
    return JSONResponse({"message": error.message, **error.fields}, status_code=error.status, headers=error.headers)


@app.exception_handler(StarletteHTTPException)
def http_error_handler(request, error: StarletteHTTPException):
    return JSONResponse({"message": str(error.detail)}, status_code=error.status_code)


@app.exception_handler(RequestValidationError)
def validation_error_handler(request, error: RequestValidationError):
    first = error.errors()[0]
    field = next((part for part in reversed(first["loc"]) if isinstance(part, str)), "request")
    if field == "body":
        return JSONResponse({"message": "Request body must be a valid JSON object."}, status_code=400)
    return JSONResponse({"message": f"'{field}': {first['msg']}"}, status_code=400)


# ---------- request / response models ----------

def without_blank_lines(lines):
    return [line for line in lines if line]


def text(max_length, required=True):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=1 if required else 0,
                                            max_length=max_length)]


def lines(max_line_length):
    # May end up empty: only a draft may be saved that way (see require_complete).
    return Annotated[list[text(max_line_length, required=False)], Field(max_length=100),
                     AfterValidator(without_blank_lines)]


class ProfileUpdate(BaseModel):
    displayName: text(40)


# A recipe can be shared with at most as many families as one account can be in.
FamilyChoice = Annotated[list[text(64)], Field(max_length=MAX_FAMILIES)] | None


HexColor = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]


class SeasonAccents(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fall: HexColor | None = None
    winter: HexColor | None = None
    spring: HexColor | None = None
    summer: HexColor | None = None


class Preferences(BaseModel):
    """How the site looks for this account (applied by frontend/theme.js)."""
    model_config = ConfigDict(extra="forbid")
    season: Literal["auto", "fall", "winter", "spring", "summer"] = "auto"
    # "auto" season flips for the Southern Hemisphere. Only the hemisphere is
    # stored; the device's coordinates never leave the browser.
    hemisphere: Literal["north", "south"] = "north"
    followLocation: bool = Field(False, description="Re-detect the hemisphere from the device's location.")
    mode: Literal["system", "light", "dark"] = "system"
    font: Literal["serif", "sans"] = "serif"
    textSize: Literal["normal", "large"] = "normal"
    decorations: bool = True
    # None until the person picks one (shown as the bound book). Kept empty rather than
    # defaulted, so the site can tell who hasn't chosen yet (the one-time "new look" note).
    style: Literal["legacy", "book", "binder", "recipe-box"] | None = Field(
        None, description="Cookbook style; empty means not chosen yet, which shows the bound book.")
    accents: SeasonAccents = Field(default_factory=SeasonAccents,
                                   description="Optional custom accent color per season.")


class Profile(BaseModel):
    userId: str
    email: str
    displayName: str
    familyIds: list[str] = Field(default_factory=list, description="The families this account belongs to.")
    seen: list[str] = Field(default_factory=list, description="The one-time notes this account has already seen.")
    preferences: Preferences | None = None
    createdAt: str


StepText = text(2000, required=False)  # named here because a field called `text` hides the function


class StepIn(BaseModel):
    text: StepText = ""
    photoId: str | None = Field(None, max_length=64, description="A photo you uploaded, shown with this step.")


def tidy_steps(steps):
    """Plain strings become steps; a step with no text and no photo is dropped, like a blank line."""
    steps = [StepIn(text=step) if isinstance(step, str) else step for step in steps]
    return [step for step in steps if step.text or step.photoId]


Steps = Annotated[list[StepIn | StepText], Field(max_length=100), AfterValidator(tidy_steps)]


class RecipeIn(BaseModel):
    title: text(120)
    description: text(2000, required=False) = ""
    ingredients: lines(500) = Field(default_factory=list, description="At least one, unless it's a draft.")
    steps: Steps = Field(default_factory=list, description="At least one, unless it's a draft. Each is a line of "
                                                           "text, or text with a photo (one photo per step).")
    coverPhotoId: str | None = Field(None, max_length=64, description="A photo you uploaded, shown on the recipe's card.")
    visibility: Literal["public", "family", "draft"] = Field(
        "public", description="A draft is seen only by its author and needs only a title. Sharing it later makes "
                              "it public or family-only; a shared recipe can't become a draft again.")
    familyIds: FamilyChoice = Field(None, description="Which of your families can see a family-only recipe. "
                                                      "Optional when you're in exactly one family, and when "
                                                      "editing (it then stays shared as it is).")
    familyId: str | None = Field(None, description="Deprecated: one family, the same as familyIds=[familyId].")
    submissionId: str | None = Field(
        None, pattern=r"^[A-Za-z0-9-]{8,64}$",
        description="New recipes only: a random ID the form makes once. Sending it again (a second tap, or a "
                    "retry after a dropped connection) returns the recipe already saved instead of a copy.")


class Sharing(BaseModel):
    visibility: Literal["public", "family"]
    familyIds: FamilyChoice = Field(None, description="For family-only: the families that can see it.")


class Photo(BaseModel):
    photoId: str
    status: Literal["pending", "ready", "rejected"]
    width: int
    height: int
    thumbUrl: str | None = None
    fullUrl: str | None = None


class Step(BaseModel):
    text: str
    photo: Photo | None = Field(None, description="Empty when the step has no photo, or you may not see it yet.")


class Recipe(BaseModel):
    recipeId: str
    title: str
    description: str = ""
    ingredients: list[str]
    steps: list[Step]
    cover: Photo | None = Field(None, description="Empty when there's no cover photo, or you may not see it yet. "
                                                  "Lists carry only its thumbUrl.")
    visibility: Literal["public", "family", "draft"]
    familyIds: list[str] = Field(default_factory=list,
                                 description="The families a family-only recipe is shared with: all of them for "
                                             "its author, only your own for everyone else.")
    authorId: str
    authorName: str
    createdAt: str = Field(description="When it was written; for a recipe that began as a draft, when it was "
                                       "first shared.")
    updatedAt: str


class RecipeList(BaseModel):
    recipes: list[Recipe]


class Feed(BaseModel):
    family: list[Recipe] = Field(description="Family-only recipes from all your families, newest first.")
    public: list[Recipe] = Field(description="Public recipes from everyone.")


class CommentIn(BaseModel):
    text: text(2000)


class Comment(BaseModel):
    commentId: str
    recipeId: str
    text: str
    authorId: str
    authorName: str
    createdAt: str


class CommentList(BaseModel):
    comments: list[Comment]


class PhotoUpload(BaseModel):
    # JPEG only: SVG can carry script, and Rekognition reads only JPEG and PNG. The browser
    # re-encodes every photo to JPEG.
    contentType: Literal["image/jpeg"]
    width: int = Field(ge=1, le=1600)
    height: int = Field(ge=1, le=1600)


class SignedUpload(BaseModel):
    url: str
    fields: dict[str, str]


class PhotoUploadTicket(BaseModel):
    photoId: str
    full: SignedUpload
    thumb: SignedUpload


class FamilyCreate(BaseModel):
    name: text(60)


class FamilyJoin(BaseModel):
    inviteCode: text(20)


class Member(BaseModel):
    userId: str
    displayName: str
    joinedAt: str


class Family(BaseModel):
    familyId: str
    name: str
    ownerId: str
    createdAt: str
    members: list[Member]
    inviteCode: str | None = Field(None, description="Only returned to the family owner.")


class MyFamilies(BaseModel):
    families: list[Family] = Field(description="Your families, sorted by name.")


class FamilyRename(BaseModel):
    name: text(60)


class InvitePreview(BaseModel):
    familyId: str
    name: str
    memberCount: int
    alreadyMember: bool


# ---------- identity and rate limiting ----------

# Local development only: backend/local_dev.py sets this to a function that
# verifies tokens from its fake Cognito. In Lambda, API Gateway verifies tokens.
local_token_verifier = None


def claims_from(request: Request):
    event = request.scope.get("aws.event") or {}
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims")
    if claims or IN_LAMBDA:
        return claims
    authorization = request.headers.get("authorization", "")
    if local_token_verifier and authorization.lower().startswith("bearer "):
        return local_token_verifier(authorization[7:])
    if os.environ.get("LOCAL_DEV_HEADERS") and request.headers.get("x-dev-user"):
        # Shortcut for /docs and curl on the local dev server.
        user = request.headers["x-dev-user"]
        return {"sub": user, "email": f"{user}@example.com"}
    return None


def enforce_limit(bucket, identity, response: Response):
    decision = ratelimit.check(TABLE, bucket, identity)
    headers = {"X-RateLimit-Limit": str(decision.limit), "X-RateLimit-Remaining": str(decision.remaining)}
    if not decision.allowed:
        raise ApiError(429, "Too many requests. Slow down and try again shortly.",
                       {**headers, "Retry-After": str(decision.retry_after)})
    response.headers.update(headers)


def signed_in(bucket):
    def dependency(request: Request, response: Response) -> dict:
        claims = claims_from(request)
        if not claims:
            raise ApiError(401, "Sign in required.")
        enforce_limit(bucket, claims["sub"], response)
        return get_or_create_profile(claims)
    return dependency


def anonymous(request: Request, response: Response) -> None:
    enforce_limit("anonymous", request.client.host if request.client else "unknown", response)


Reader = Annotated[dict, Depends(signed_in("read"))]
Writer = Annotated[dict, Depends(signed_in("write"))]
Commenter = Annotated[dict, Depends(signed_in("comment"))]
Uploader = Annotated[dict, Depends(signed_in("upload"))]


# ---------- helpers ----------

def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def now_ms():
    return int(time.time() * 1000)


def is_conditional_failure(error):
    return error.response["Error"]["Code"] in ("ConditionalCheckFailedException", "TransactionCanceledException")


def tidy(value):
    """Text ignoring case and spacing, for telling whether two things say the same."""
    return " ".join(str(value).split()).casefold()


def with_current_names(items):
    """Replace each item's stored authorName with the author's current display name.

    Recipes and comments keep the name used when they were written as a
    fallback (e.g. for a deleted account); this looks up every distinct
    author's profile in one batched read so renames show up everywhere.
    """
    keys = [{"pk": f"USER#{a}", "sk": "PROFILE"} for a in {item["authorId"] for item in items}]
    names = {p["userId"]: p["displayName"] for p in batch_get(keys, ProjectionExpression="userId, displayName")}
    return [{**item, "authorName": names.get(item["authorId"], item["authorName"])} for item in items]


def transact(items, conflict_message):
    try:
        TABLE.meta.client.transact_write_items(TransactItems=items)
    except ClientError as error:
        if is_conditional_failure(error):
            raise ApiError(409, conflict_message)
        raise


# ---------- content rules (the checks themselves are in moderation.py) ----------

CRIME = "it looks like it encourages crime, which the Terms of Service don't allow anywhere on the site."


def screen(texts, level, refusal, fix=""):
    """Refuses (400) text that breaks the rules for `level`: "public" (every rule) for what
    anyone can see, "private" (crime only) for families and drafts. `refusal` opens the
    message, e.g. "This recipe can't be public"; `fix` says what to do instead.

    When the check itself fails, public text is refused for now (503) and private text is
    let through, so an outage can't put unchecked text in public or stop family use.
    """
    try:
        found = moderation.findings(texts, level)
    except moderation.Unavailable as error:
        print(f"Content check unavailable ({level} text {'saved unchecked' if level == 'private' else 'refused'}): "
              f"{error}")
        if level == "private":
            return
        raise ApiError(503, "We couldn't check this just now. Try again in a minute"
                            f"{', or save it as a draft for now' if 'recipe' in refusal else ''}.")
    if found:
        # Which rules, never the text: enough to notice ordinary recipes being refused.
        print(f"Content refused ({level}): {', '.join(found)}")
    if "MISCONDUCT" in found:
        raise ApiError(400, f"{refusal}: {CRIME}")
    if found:
        raise ApiError(400, f"{refusal}: it looks like it contains {moderation.describe(found)}. {fix}".strip())


def refuse_links(texts, subject, fix):
    link = moderation.find_link(texts)
    if link:
        raise ApiError(400, f'{subject} can\'t include web links (found "{link}"). {fix}')


# ---------- profiles ----------

def family_ids(profile):
    return set(profile.get("familyIds") or ())


def upgrade_single_family(item):
    """Profiles saved before accounts could join several families hold one
    `familyId`; move it into the `familyIds` set the first time it's read."""
    try:
        return TABLE.update_item(
            Key={"pk": item["pk"], "sk": "PROFILE"},
            UpdateExpression="ADD familyIds :s REMOVE familyId",
            ConditionExpression="attribute_exists(familyId)",
            ExpressionAttributeValues={":s": {item["familyId"]}},
            ReturnValues="ALL_NEW",
        )["Attributes"]
    except ClientError as error:
        if not is_conditional_failure(error):
            raise
        return TABLE.get_item(Key={"pk": item["pk"], "sk": "PROFILE"})["Item"]  # another request upgraded it


NOTES = ("photos-announcement", "tour-offer")


def profile_view(item):
    """A stored profile as the API returns it: its string sets as sorted lists."""
    return {**item, "familyIds": sorted(family_ids(item)), "seen": sorted(item.get("seen") or ())}


def get_or_create_profile(claims):
    key = {"pk": f"USER#{claims['sub']}", "sk": "PROFILE"}
    item = TABLE.get_item(Key=key).get("Item")
    if item:
        if "familyId" in item:
            item = upgrade_single_family(item)
        return profile_view(item)
    email = claims.get("email", "")
    # The name chosen on the sign-up page arrives as Cognito's standard `name` claim.
    name = (claims.get("name") or "").strip()[:40]
    if name and not acceptable_name(name):
        name = "Home cook"  # they can choose another on their profile page, where it's checked
    name = name or email.split("@")[0] or "cook"
    item = {
        **key,
        "userId": claims["sub"],
        "email": email,
        "displayName": name[:40],
        "createdAt": now_iso(),
        "seen": {"photos-announcement"},  # a new account has nothing to be told is new
    }
    try:
        TABLE.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
    except ClientError as error:
        if not is_conditional_failure(error):
            raise
        item = TABLE.get_item(Key=key)["Item"]
    return profile_view(item)


def acceptable_name(name):
    """For a new account's sign-up name: False if it breaks the public rules. If the
    check can't be done the name is kept, rather than stopping the account being set up."""
    if moderation.find_link([name]):
        return False
    try:
        return not moderation.findings([name], "public")
    except moderation.Unavailable:
        return True


@app.get("/me", response_model=Profile, tags=["profile"])
def get_me(profile: Reader):
    return profile


@app.put("/me", response_model=Profile, tags=["profile"])
def update_me(update: ProfileUpdate, profile: Writer):
    # Display names are shown publicly, beside public recipes and comments.
    if update.displayName != profile["displayName"]:
        refuse_links([update.displayName], "A display name", "Choose another name.")
        screen([update.displayName], "public", "That display name isn't allowed", "Choose another name.")
    # The name is stored on the profile and copied onto each family membership.
    keys = [{"pk": profile["pk"], "sk": "PROFILE"},
            *({"pk": f"FAMILY#{f}", "sk": f"MEMBER#{profile['userId']}"} for f in family_ids(profile))]
    for key in keys:
        TABLE.update_item(Key=key, UpdateExpression="SET displayName = :n",
                          ExpressionAttributeValues={":n": update.displayName})
    return {**profile, "displayName": update.displayName}


@app.put("/me/seen/{note}", response_model=Profile, tags=["profile"],
         summary="Remember that this account has seen a one-time note")
def mark_note_seen(note: str, profile: Writer):
    if note not in NOTES:
        raise ApiError(400, "Unknown note.")
    TABLE.update_item(
        Key={"pk": profile["pk"], "sk": "PROFILE"},
        UpdateExpression="ADD seen :one",
        ExpressionAttributeValues={":one": {note}},
    )
    return {**profile, "seen": sorted({*profile["seen"], note})}


@app.put("/me/preferences", response_model=Profile, tags=["profile"],
         summary="Save how the site looks for this account (season, dark mode, colors)")
def update_preferences(preferences: Preferences, profile: Writer):
    stored = preferences.model_dump(exclude_none=True)
    TABLE.update_item(
        Key={"pk": profile["pk"], "sk": "PROFILE"},
        UpdateExpression="SET preferences = :p",
        ExpressionAttributeValues={":p": stored},
    )
    return {**profile, "preferences": stored}


# ---------- recipes ----------

def load_recipe(recipe_id):
    item = TABLE.get_item(Key={"pk": f"RECIPE#{recipe_id}", "sk": "META"}).get("Item")
    if not item:
        raise ApiError(404, "Recipe not found.")
    return item


def own_recipe(recipe_id, profile, action):
    recipe = load_recipe(recipe_id)
    if recipe["authorId"] != profile["userId"]:
        raise ApiError(403, f"Only the author can {action} this recipe.")
    return recipe


def recipe_family_ids(recipe):
    """The families a family-only recipe is shared with. Recipes saved before
    recipes could be shared with several families hold one `familyId` instead."""
    shared = set(recipe.get("familyIds") or ())
    if recipe.get("familyId"):
        shared.add(recipe["familyId"])
    return shared


def can_view(recipe, profile):
    if recipe["visibility"] == "public":
        return True
    if profile is None:
        return False
    if recipe["authorId"] == profile["userId"]:
        return True
    # A draft is its author's alone, whatever else the item holds.
    return recipe["visibility"] == "family" and bool(recipe_family_ids(recipe) & family_ids(profile))


def visible_recipe(recipe_id, profile):
    recipe = load_recipe(recipe_id)
    if not can_view(recipe, profile):
        # 404 rather than 403 so family-only recipes are not discoverable
        raise ApiError(404, "Recipe not found.")
    return recipe


def present(recipes, profile, photos: Literal["all", "cover"] = "all"):
    """Recipes as `profile` may see them, with current author names. Only the author
    learns every family a recipe is shared with; other members see only their own.

    Callers have already checked that `profile` may see each recipe; that check is what
    decides who gets photo links, because they are signed fresh here on every read.
    Feeds pass photos="cover": just the cover's thumbnail, nothing on the steps."""
    viewer_families = family_ids(profile) if profile else set()
    shown = []
    for recipe in with_current_names(recipes):
        shared = recipe_family_ids(recipe)
        if not profile or recipe["authorId"] != profile["userId"]:
            shared &= viewer_families
        shown.append({**recipe, "familyIds": sorted(shared)})
    return with_photos(shown, profile, photos)


def with_photos(recipes, profile, detail):
    """Each recipe with `cover` and its steps as `{"text", "photo"}`, photo links signed for `profile`."""
    wanted = {}
    for recipe in recipes:
        ids = photos.recipe_photo_ids(recipe)
        if detail == "cover":
            ids = ids[:1] if recipe.get("coverPhotoId") else []
        wanted.update({(recipe["authorId"], photo_id): photos.photo_item_key(recipe["authorId"], photo_id)
                       for photo_id in ids})
    found = photos.views_for(batch_get(list(wanted.values())), profile["userId"] if profile else None)
    results = []
    for recipe in recipes:
        cover = found.get(recipe.get("coverPhotoId"))
        if cover and detail == "cover":
            cover = {**cover, "fullUrl": None}
        steps = [{"text": step["text"], "photo": found.get(step.get("photoId")) if detail == "all" else None}
                 for step in photos.step_list(recipe)]
        results.append({**recipe, "steps": steps, "cover": cover})
    return results


def chosen_families(visibility, requested, profile, recipe=None):
    """The families a recipe will be shared with: none for public or a draft, else some of the author's.

    `requested` None keeps the families an existing recipe is shared with, or picks the
    author's only family. Families the recipe is already shared with may be kept (or
    dropped) even after the author has left them; new ones must be the author's own.
    """
    if visibility != "family":
        return set()
    mine = family_ids(profile)
    current = recipe_family_ids(recipe) if recipe and recipe["visibility"] == "family" else set()
    if requested is None:
        if current:
            return current
        if not mine:
            raise ApiError(400, "Join or create a family before sharing a recipe with family only.")
        if len(mine) > 1:
            raise ApiError(400, "Choose which of your families can see this recipe.")
        return set(mine)
    requested = set(requested)
    if not requested:
        raise ApiError(400, "Choose at least one family to share this recipe with.")
    if not requested <= mine | current:
        raise ApiError(400, "You can only share family recipes with families you're in.")
    return requested


def requested_families(recipe_in: RecipeIn):
    if recipe_in.familyIds is None and recipe_in.familyId:
        return [recipe_in.familyId]  # the older one-family form
    return recipe_in.familyIds


def require_complete(recipe):
    """A shared recipe needs ingredients and steps; only a draft may go without."""
    for field in ("ingredients", "steps"):
        if not recipe.get(field):
            raise ApiError(400, f"'{field}': needs at least one line")


def with_sharing(item, visibility, families, previous=None):
    """`item` with its visibility set: public recipes are in the PUBLIC feed; family-only
    ones list their families (each family's feed entry is a separate SHARE item); drafts
    are in no feed, so only their author can find them (through the byAuthor index).

    `previous` is the recipe as it was, when editing. A draft that is now being shared
    is dated from this moment, so it enters the feeds as a new recipe.
    """
    was_draft = bool(previous) and previous["visibility"] == "draft"
    if visibility == "draft":
        if previous and not was_draft:
            raise ApiError(400, "A recipe that's already shared can't go back to being a draft.")
    else:
        require_complete(item)
    item = {k: v for k, v in item.items() if k not in ("familyId", "familyIds", "gsi1pk", "gsi1sk")}
    item["visibility"] = visibility
    if was_draft and visibility != "draft":
        item["createdAt"] = item["updatedAt"] = now_iso()
    if visibility == "family":
        item["familyIds"] = set(families)
    elif visibility == "public":
        item.update(gsi1pk="PUBLIC", gsi1sk=f"{item['createdAt']}#{item['recipeId']}")
    return item


RECIPE_FIX = "Edit it, or save it as a draft or share it with family instead."


def recipe_texts(recipe):
    return [recipe.get("title", ""), recipe.get("description", ""), *recipe.get("ingredients", []),
            *(step["text"] for step in photos.step_list(recipe))]


def screen_recipe(item):
    """Every save of a recipe's text goes through here, with its new visibility: public
    recipes get every content rule and no links; family recipes and drafts only the crime check."""
    texts = recipe_texts(item)
    if item["visibility"] == "public":
        refuse_links(texts, "A public recipe", "Remove it, or share the recipe with family instead.")
        screen(texts, "public", "This recipe can't be public", RECIPE_FIX)
    else:
        screen(texts, "private", "This recipe can't be saved")


def content_key(recipe):
    """What a person wrote, ignoring case and spacing. Recipes with equal keys are the same recipe.
    The photos count too: a photo belongs to one recipe, so the same photos mean the same submission."""
    return (tidy(recipe.get("title", "")), tidy(recipe.get("description", "")),
            tuple(map(tidy, recipe.get("ingredients", []))),
            tuple((tidy(step["text"]), step.get("photoId")) for step in photos.step_list(recipe)),
            recipe.get("coverPhotoId"))


MAX_STEP_PHOTOS = 12


def written_content(recipe_in: RecipeIn, previous=None):
    """What a request writes into the recipe: its text and photo IDs, with steps in the stored form
    (`{"text", "photoId"?}`). Refuses the photo mistakes that need no lookup.

    An edit (`previous` is the saved recipe) that leaves coverPhotoId out keeps the cover, so a tab
    opened before photos existed can't delete it; `"coverPhotoId": null` removes it."""
    steps = []
    for step in recipe_in.steps:
        if step.photoId and not step.text:
            raise ApiError(400, "A step with a photo needs some text.")
        steps.append({"text": step.text, **({"photoId": step.photoId} if step.photoId else {})})
    written = recipe_in.model_dump(exclude={"visibility", "familyIds", "familyId", "submissionId", "steps",
                                            "coverPhotoId"})
    cover = recipe_in.coverPhotoId
    if previous and "coverPhotoId" not in recipe_in.model_fields_set:
        cover = previous.get("coverPhotoId")
    if cover:
        written["coverPhotoId"] = cover
    written["steps"] = steps
    ids = photos.recipe_photo_ids(written)
    if len(set(ids)) != len(ids):
        raise ApiError(400, "Each photo can be used only once in a recipe.")
    if len(ids) - bool(cover) > MAX_STEP_PHOTOS:
        raise ApiError(400, f"A recipe can have at most {MAX_STEP_PHOTOS} photos on its steps, plus a cover photo.")
    return written


def attach_photos(item, previous, profile):
    """Checks the photos this save newly uses, then attaches them to the recipe: each must be the
    caller's own, not rejected, not on another recipe, and fully uploaded. Photos the recipe
    already had are left alone. Returns the photos this call attached, so the caller can
    `detach_photos` them if the save then fails.

    Everything is checked before anything is attached, and if attaching itself fails part-way
    the ones already attached are put back, so no failure leaves a photo stuck to a recipe
    that was never saved."""
    owned = set(photos.recipe_photo_ids(previous)) if previous else set()
    new = [photo_id for photo_id in photos.recipe_photo_ids(item) if photo_id not in owned]
    if not new:
        return []
    user_id = profile["userId"]
    found = {p["photoId"]: p for p in batch_get([photos.photo_item_key(user_id, i) for i in new])}
    for photo_id in new:
        photo = found.get(photo_id)
        if not photo:
            raise ApiError(400, "One of the photos isn't one of yours. Upload it again.")
        if photo["status"] == "rejected":
            raise ApiError(400, "One of the photos didn't pass the photo check. Remove it, or choose another.")
        if photo.get("recipeId", item["recipeId"]) != item["recipeId"]:
            raise ApiError(400, "One of the photos is already used in another recipe.")
        # DynamoDB deletes expired items late, but the bucket has already removed the files.
        if int(photo.get("expiresAt", time.time() + 1)) < time.time():
            raise ApiError(400, "One of the photos expired before it was saved. Add it again.")
    if not all(photos.uploaded(user_id, photo_id) for photo_id in new):
        raise ApiError(409, "A photo is still uploading. Wait for it to finish, then save.")
    attached = []
    try:
        for photo_id in new:
            photos.attach(TABLE, user_id, photo_id, item["recipeId"])
            attached.append(photo_id)
    except Exception as error:
        if isinstance(error, photos.StillUploading):
            attached.append(photo_id)  # its item was already updated; only a tag removal failed
        detach_photos(user_id, attached, item["recipeId"])  # undoes only photos that are still ours
        if isinstance(error, photos.StillUploading):
            raise ApiError(409, "A photo is still uploading. Wait for it to finish, then save.")
        if isinstance(error, photos.NotAvailable):
            raise ApiError(400, "One of the photos is already used in another recipe.")
        raise
    return attached


def detach_photos(user_id, photo_ids, recipe_id):
    """Puts photos back to unattached after a save failed. Best effort and logged, so the
    original error is still the one the caller sees."""
    for photo_id in photo_ids:
        try:
            photos.detach(TABLE, user_id, photo_id, recipe_id)
        except (ClientError, BotoCoreError):
            LOG.exception("Could not detach photo %s", photo_id)


def delete_photos(user_id, photo_ids):
    """Deletes photos' files and items. Runs after the recipe change succeeded, so a failure here
    is logged and skipped rather than turned into an error for a save that worked."""
    for photo_id in photo_ids:
        try:
            photos.delete(TABLE, user_id, photo_id)
        except (ClientError, BotoCoreError):
            LOG.exception("Could not delete photo %s", photo_id)


def resubmitted(earlier, written, visibility, profile):
    """The answer to a submission that was already saved: the saved recipe when this is
    the same recipe again, otherwise a 409 that points at it."""
    if earlier["authorId"] != profile["userId"]:
        raise ApiError(409, "This recipe was already saved.")
    if earlier["visibility"] == visibility and content_key(earlier) == content_key(written):
        return present([earlier], profile)[0]
    raise ApiError(409, "This recipe was already saved. Open it to make more changes.",
                   recipeId=earlier["recipeId"])


def share_item(recipe, family_id):
    # Holds no recipe data: family feeds read the recipe itself (see family_feed).
    return {"pk": recipe["pk"], "sk": f"SHARE#{family_id}", "recipeId": recipe["recipeId"], "familyId": family_id,
            "gsi1pk": f"FAMILYFEED#{family_id}", "gsi1sk": f"{recipe['createdAt']}#{recipe['recipeId']}"}


def save_recipe(item, previous_families, condition):
    """Writes the recipe and its SHARE items in one transaction. Every current share is
    (re)written, which also upgrades recipes saved before SHARE items existed."""
    families = item.get("familyIds", set())
    transact([
        {"Put": {"TableName": TABLE.name, "Item": item, **condition}},
        *[{"Put": {"TableName": TABLE.name, "Item": share_item(item, f)}} for f in sorted(families)],
        *[{"Delete": {"TableName": TABLE.name, "Key": {"pk": item["pk"], "sk": f"SHARE#{f}"}}}
          for f in sorted(previous_families - families)],
    ], "This recipe changed while you were saving it. Try again.")


def query_feed(partition):
    return TABLE.query(
        IndexName="gsi1",
        KeyConditionExpression=Key("gsi1pk").eq(partition),
        ScanIndexForward=False,
        Limit=FEED_LIMIT,
    )["Items"]


def batch_get(keys, **options):
    """BatchGetItem for any number of keys (it takes up to 100 at a time), retrying unprocessed ones."""
    items = []
    for start in range(0, len(keys), 100):
        request = {TABLE.name: {"Keys": keys[start:start + 100], **options}}
        while request:
            response = TABLE.meta.client.batch_get_item(RequestItems=request)
            items += response["Responses"].get(TABLE.name, [])
            request = response.get("UnprocessedKeys") or None
    return items


def family_feed(family_id):
    """Newest family-only recipes shared with one family.

    The feed index holds SHARE items (and, for recipes saved before those existed, the
    recipe itself). Each recipe is read and checked again, so a share left behind by
    an interrupted change can never show a recipe to a family it isn't shared with.
    """
    ids = list(dict.fromkeys(entry["recipeId"] for entry in query_feed(f"FAMILYFEED#{family_id}")))
    found = {r["recipeId"]: r for r in batch_get([{"pk": f"RECIPE#{i}", "sk": "META"} for i in ids])}
    return [found[i] for i in ids
            if i in found and found[i]["visibility"] == "family" and family_id in recipe_family_ids(found[i])]


def newest_first(recipes):
    return sorted(recipes, key=lambda r: (r["createdAt"], r["recipeId"]), reverse=True)


@app.post("/recipes", response_model=Recipe, status_code=201, tags=["recipes"])
def create_recipe(recipe_in: RecipeIn, profile: Writer):
    written = written_content(recipe_in)
    # Duplicates. A form's submissionId always names the same recipe ID, so a second tap or a
    # retry gets the recipe already saved; and a recipe identical to one you have is refused.
    submission = recipe_in.submissionId
    recipe_id = uuid.uuid5(SUBMISSION_NAMESPACE, f"{profile['userId']}:{submission}").hex if submission \
        else uuid.uuid4().hex
    if submission:
        earlier = TABLE.get_item(Key={"pk": f"RECIPE#{recipe_id}", "sk": "META"}).get("Item")
        if earlier:
            return resubmitted(earlier, written, recipe_in.visibility, profile)
    same = next((r for r in author_recipes(profile["userId"]) if content_key(r) == content_key(written)), None)
    if same:
        raise ApiError(409, f'You already have this recipe ("{same["title"]}"), so it wasn\'t saved again.',
                       recipeId=same["recipeId"])

    families = chosen_families(recipe_in.visibility, requested_families(recipe_in), profile)
    created = now_iso()
    item = with_sharing({
        "pk": f"RECIPE#{recipe_id}",
        "sk": "META",
        "recipeId": recipe_id,
        **written,
        "authorId": profile["userId"],
        "authorName": profile["displayName"],
        "createdAt": created,
        "updatedAt": created,
    }, recipe_in.visibility, families)
    screen_recipe(item)
    attached = attach_photos(item, None, profile)
    try:
        save_recipe(item, set(), {"ConditionExpression": "attribute_not_exists(pk)"})
    except Exception as error:
        if isinstance(error, ApiError) and error.status == 409 and submission:
            # Two copies of one submission arrived at the same moment, and the other one saved it
            # (under the same recipe ID, so the photos are rightly attached).
            return resubmitted(load_recipe(recipe_id), written, recipe_in.visibility, profile)
        # If a concurrent copy of this submission did save the recipe (same ID), its photos
        # are rightly attached and must stay so.
        saved = submission and TABLE.get_item(Key={"pk": f"RECIPE#{recipe_id}", "sk": "META"}).get("Item")
        if not saved:
            # Nothing was saved, and a retry gets a new recipe ID: free the photos for it.
            detach_photos(profile["userId"], attached, recipe_id)
        raise
    return present([item], profile)[0]


@app.get("/recipes", response_model=Feed, tags=["recipes"],
         summary="Family recipes from all your families, and public recipes, as separate lists, newest first")
def list_recipes(profile: Reader):
    # A recipe shared with several of your families is listed once.
    family = {r["recipeId"]: r for family_id in family_ids(profile) for r in family_feed(family_id)}
    family = newest_first(family.values())[:FEED_LIMIT]
    public = query_feed("PUBLIC")
    shown = present(family + public, profile, "cover")
    return {"family": shown[:len(family)], "public": shown[len(family):]}


@app.get("/me/recipes", response_model=RecipeList, tags=["recipes"],
         summary="Every recipe you've written, public, family-only and drafts, newest first")
def my_recipes(profile: Reader):
    return {"recipes": present(newest_first(author_recipes(profile["userId"])), profile, "cover")}


def author_recipes(user_id):
    """Every recipe one account wrote (up to MY_RECIPES_LIMIT), in no particular order."""
    recipes, page = [], {}
    while len(recipes) < MY_RECIPES_LIMIT:
        result = TABLE.query(
            IndexName="byAuthor",
            KeyConditionExpression=Key("authorId").eq(user_id),
            FilterExpression=Attr("sk").eq("META"),  # the index also holds your comments
            ScanIndexForward=False,
            **page,
        )
        recipes += result["Items"]
        if "LastEvaluatedKey" not in result:
            break
        page = {"ExclusiveStartKey": result["LastEvaluatedKey"]}
    return recipes[:MY_RECIPES_LIMIT]


@app.get("/recipes/{id}", response_model=Recipe, tags=["recipes"])
def get_recipe(id: str, profile: Reader):
    return present([visible_recipe(id, profile)], profile)[0]


@app.put("/recipes/{id}", response_model=Recipe, tags=["recipes"])
def update_recipe(id: str, recipe_in: RecipeIn, profile: Writer):
    recipe = own_recipe(id, profile, "edit")
    families = chosen_families(recipe_in.visibility, requested_families(recipe_in), profile, recipe)
    item = with_sharing({
        **{k: v for k, v in recipe.items() if k != "coverPhotoId"},  # written_content decides the cover
        **written_content(recipe_in, previous=recipe),
        "authorName": profile["displayName"],
        "updatedAt": now_iso(),
    }, recipe_in.visibility, families, previous=recipe)
    return save_edit(item, recipe, profile)


def save_edit(item, recipe, profile):
    """Checks and saves a change to an existing recipe, only if its author is still the one saving."""
    screen_recipe(item)
    attached = attach_photos(item, recipe, profile)
    try:
        save_recipe(item, recipe_family_ids(recipe), {"ConditionExpression": "authorId = :a",
                                                      "ExpressionAttributeValues": {":a": profile["userId"]}})
    except Exception:
        # The edit wasn't saved, so photos it newly used must not stay stuck to this recipe
        # (the person may drop them before trying again, and then nothing would ever delete them).
        detach_photos(profile["userId"], attached, item["recipeId"])
        raise
    # Only now that the new version is saved are the photos it dropped safe to delete.
    kept = set(photos.recipe_photo_ids(item))
    delete_photos(profile["userId"], [p for p in photos.recipe_photo_ids(recipe) if p not in kept])
    return present([item], profile)[0]


@app.put("/recipes/{id}/sharing", response_model=Recipe, tags=["recipes"],
         summary="Share a recipe with everyone, or with some of your families (author only)")
def share_recipe(id: str, sharing: Sharing, profile: Writer):
    # Sharing "public" is how an author publishes a family recipe to everyone; it then
    # leaves its families' feeds (their members still see it under Public recipes).
    # Sharing a draft either way is how it's published, once it has ingredients and steps.
    recipe = own_recipe(id, profile, "share")
    families = chosen_families(sharing.visibility, sharing.familyIds, profile, recipe)
    return save_edit(with_sharing(recipe, sharing.visibility, families, previous=recipe), recipe, profile)


@app.delete("/recipes/{id}", status_code=204, response_class=Response, tags=["recipes"])
def delete_recipe(id: str, profile: Writer):
    # Removes the recipe with everything under it: comments and SHARE items.
    recipe = own_recipe(id, profile, "delete")
    keys = TABLE.query(
        KeyConditionExpression=Key("pk").eq(recipe["pk"]),
        ProjectionExpression="pk, sk",
    )["Items"]
    with TABLE.batch_writer() as batch:
        for key in keys:
            batch.delete_item(Key={"pk": key["pk"], "sk": key["sk"]})
    delete_photos(profile["userId"], photos.recipe_photo_ids(recipe))


# ---------- comments ----------

def comments_for(recipe):
    return {"comments": with_current_names(TABLE.query(
        KeyConditionExpression=Key("pk").eq(recipe["pk"]) & Key("sk").begins_with("COMMENT#"),
    )["Items"])}


@app.get("/recipes/{id}/comments", response_model=CommentList, tags=["comments"])
def list_comments(id: str, profile: Reader):
    return comments_for(visible_recipe(id, profile))


@app.post("/recipes/{id}/comments", response_model=Comment, status_code=201, tags=["comments"])
def add_comment(id: str, comment_in: CommentIn, profile: Commenter):
    recipe = visible_recipe(id, profile)
    if recipe["visibility"] == "draft":
        raise ApiError(400, "Share this recipe before commenting on it.")
    # The same comment from the same person again within a few minutes (a second tap, or a
    # retry) is the one already saved. Comment IDs start with the time, so this reads only
    # the recipe's newest comments.
    since = f"COMMENT#{now_ms() - DUPLICATE_COMMENT_SECONDS * 1000:013d}"
    recent = TABLE.query(KeyConditionExpression=Key("pk").eq(recipe["pk"]) & Key("sk").between(since, "COMMENT#~"))
    for comment in recent["Items"]:
        if comment["authorId"] == profile["userId"] and tidy(comment["text"]) == tidy(comment_in.text):
            return with_current_names([comment])[0]
    # A comment follows its recipe's rules: anyone can read those on a public recipe, signed in or not.
    if recipe["visibility"] == "public":
        refuse_links([comment_in.text], "A comment on a public recipe", "Remove it and post again.")
        screen([comment_in.text], "public", "This comment can't be posted", "Edit it and post again.")
    else:
        screen([comment_in.text], "private", "This comment can't be posted")
    comment_id = f"{now_ms():013d}{uuid.uuid4().hex[:8]}"
    item = {
        "pk": recipe["pk"],
        "sk": f"COMMENT#{comment_id}",
        "commentId": comment_id,
        "recipeId": recipe["recipeId"],
        "text": comment_in.text,
        "authorId": profile["userId"],
        "authorName": profile["displayName"],
        "createdAt": now_iso(),
    }
    TABLE.put_item(Item=item)
    return item


@app.delete("/recipes/{id}/comments/{commentId}", status_code=204, response_class=Response, tags=["comments"],
            summary="Delete a comment (its author or the recipe's author)")
def delete_comment(id: str, commentId: str, profile: Writer):
    recipe = visible_recipe(id, profile)
    key = {"pk": recipe["pk"], "sk": f"COMMENT#{commentId}"}
    comment = TABLE.get_item(Key=key).get("Item")
    if not comment:
        raise ApiError(404, "Comment not found.")
    if profile["userId"] not in (comment["authorId"], recipe["authorId"]):
        raise ApiError(403, "Only the comment's author or the recipe's author can delete it.")
    TABLE.delete_item(Key=key)


# ---------- families ----------

def new_invite_code():
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(8))


def load_family(family_id, missing="Family not found."):
    family = TABLE.get_item(Key={"pk": f"FAMILY#{family_id}", "sk": "META"}).get("Item")
    if not family:
        raise ApiError(404, missing)
    return family


def query_members(family_id, **options):
    return TABLE.query(KeyConditionExpression=Key("pk").eq(f"FAMILY#{family_id}") & Key("sk").begins_with("MEMBER#"),
                       **options)


def family_members(family_id):
    """The family's MEMBER items, longest-standing first."""
    return sorted(query_members(family_id)["Items"], key=lambda m: m["joinedAt"])


def family_view(family_id, user_id):
    family = load_family(family_id)
    return {
        **family,
        "members": family_members(family_id),
        "inviteCode": family["inviteCode"] if family["ownerId"] == user_id else None,
    }


def member_item(family_id, profile, joined):
    return {
        "pk": f"FAMILY#{family_id}",
        "sk": f"MEMBER#{profile['userId']}",
        "userId": profile["userId"],
        "displayName": profile["displayName"],
        "joinedAt": joined,
    }


def add_family_to_profile(profile, family_id):
    # Fails the transaction if the account is already in this family or in MAX_FAMILIES families.
    return {"Update": {
        "TableName": TABLE.name,
        "Key": {"pk": profile["pk"], "sk": "PROFILE"},
        "UpdateExpression": "ADD familyIds :s",
        "ConditionExpression": "attribute_exists(pk) AND (attribute_not_exists(familyIds) OR "
                               "(NOT contains(familyIds, :f) AND size(familyIds) < :max))",
        "ExpressionAttributeValues": {":s": {family_id}, ":f": family_id, ":max": MAX_FAMILIES},
    }}


def remove_family_from_profile(user_id, family_id):
    return {"Update": {
        "TableName": TABLE.name,
        "Key": {"pk": f"USER#{user_id}", "sk": "PROFILE"},
        "UpdateExpression": "DELETE familyIds :s",
        "ConditionExpression": "contains(familyIds, :f)",
        "ExpressionAttributeValues": {":s": {family_id}, ":f": family_id},
    }}


def check_room_for_another_family(profile):
    if len(family_ids(profile)) >= MAX_FAMILIES:
        raise ApiError(409, f"You can be in up to {MAX_FAMILIES} families. Leave one first.")


def require_family(profile, family_id, owner_only=False):
    if family_id not in family_ids(profile):
        raise ApiError(404, "You are not in that family.")
    family = load_family(family_id)
    if owner_only and family["ownerId"] != profile["userId"]:
        raise ApiError(403, "Only the family owner can do that.")
    return family


def lookup_invite(invite_code):
    code = invite_code.strip().upper()
    invite = TABLE.get_item(Key={"pk": f"INVITE#{code}", "sk": "META"}).get("Item")
    if not invite:
        raise ApiError(404, "That invite code is not valid.")
    return code, invite["familyId"]


def screen_family_name(name):
    """Family names are seen by members and by anyone holding the invite code (the join page
    shows it), so they get the family-level check, and no links: a link there is a lure."""
    refuse_links([name], "A family name", "Choose another name.")
    screen([name], "private", "That family name isn't allowed")


def my_families_view(profile):
    families = [family_view(family_id, profile["userId"]) for family_id in family_ids(profile)]
    return {"families": sorted(families, key=lambda f: (f["name"].lower(), f["familyId"]))}


@app.post("/families", response_model=Family, status_code=201, tags=["families"])
def create_family(family_in: FamilyCreate, profile: Writer):
    check_room_for_another_family(profile)
    screen_family_name(family_in.name)
    family_id, code, created = uuid.uuid4().hex, new_invite_code(), now_iso()
    transact([
        {"Put": {"TableName": TABLE.name, "ConditionExpression": "attribute_not_exists(pk)", "Item": {
            "pk": f"FAMILY#{family_id}", "sk": "META", "familyId": family_id, "name": family_in.name,
            "ownerId": profile["userId"], "inviteCode": code, "createdAt": created}}},
        {"Put": {"TableName": TABLE.name, "Item": member_item(family_id, profile, created)}},
        {"Put": {"TableName": TABLE.name, "ConditionExpression": "attribute_not_exists(pk)", "Item": {
            "pk": f"INVITE#{code}", "sk": "META", "familyId": family_id}}},
        add_family_to_profile(profile, family_id),
    ], f"You can be in up to {MAX_FAMILIES} families. Leave one first.")
    return family_view(family_id, profile["userId"])


@app.get("/families/mine", response_model=MyFamilies, tags=["families"])
def my_families(profile: Reader):
    return my_families_view(profile)


@app.get("/families/invite/{code}", response_model=InvitePreview, tags=["families"],
         summary="Which family an invite code is for, so a join link can say what you're joining")
def preview_invite(code: str, profile: Reader):
    _, family_id = lookup_invite(code)
    family = load_family(family_id, missing="That invite code is not valid.")
    return {"familyId": family_id, "name": family["name"],
            "memberCount": query_members(family_id, Select="COUNT")["Count"],
            "alreadyMember": family_id in family_ids(profile)}


@app.post("/families/join", response_model=Family, tags=["families"])
def join_family(join: FamilyJoin, profile: Writer):
    code, family_id = lookup_invite(join.inviteCode)
    if family_id in family_ids(profile):
        raise ApiError(409, "You're already in this family.")
    check_room_for_another_family(profile)
    transact([
        {"ConditionCheck": {"TableName": TABLE.name, "Key": {"pk": f"FAMILY#{family_id}", "sk": "META"},
                            "ConditionExpression": "inviteCode = :c",
                            "ExpressionAttributeValues": {":c": code}}},
        {"Put": {"TableName": TABLE.name, "Item": member_item(family_id, profile, now_iso())}},
        add_family_to_profile(profile, family_id),
    ], "Could not join: you may already be in this family, or the code was just changed.")
    return family_view(family_id, profile["userId"])


@app.put("/families/{familyId}", response_model=Family, tags=["families"],
         summary="Rename a family (owner only)")
def rename_family(familyId: str, rename: FamilyRename, profile: Writer):
    family = require_family(profile, familyId, owner_only=True)
    screen_family_name(rename.name)
    TABLE.update_item(Key={"pk": family["pk"], "sk": "META"}, UpdateExpression="SET #n = :n",
                      ExpressionAttributeNames={"#n": "name"}, ExpressionAttributeValues={":n": rename.name})
    return family_view(familyId, profile["userId"])


@app.get("/families/{familyId}/recipes", response_model=RecipeList, tags=["families"],
         summary="The family-only recipes shared with one family, newest first (members only)")
def family_recipes(familyId: str, profile: Reader):
    require_family(profile, familyId)
    return {"recipes": present(family_feed(familyId), profile, "cover")}


@app.post("/families/{familyId}/leave", response_model=MyFamilies, tags=["families"],
          summary="Leave a family (ownership passes on; the last member out deletes it)")
def leave_family(familyId: str, profile: Writer):
    family = require_family(profile, familyId)
    user_id = profile["userId"]
    others = [m for m in family_members(familyId) if m["userId"] != user_id]  # oldest first
    items = [
        {"Delete": {"TableName": TABLE.name, "Key": {"pk": f"FAMILY#{familyId}", "sk": f"MEMBER#{user_id}"}}},
        remove_family_from_profile(user_id, familyId),
    ]
    if not others:
        # Last member out: remove the family and its invite code.
        items += [
            {"Delete": {"TableName": TABLE.name, "Key": {"pk": f"FAMILY#{familyId}", "sk": "META"}}},
            {"Delete": {"TableName": TABLE.name, "Key": {"pk": f"INVITE#{family['inviteCode']}", "sk": "META"}}},
        ]
    elif family["ownerId"] == user_id:
        # Hand ownership to the longest-standing remaining member.
        items.append({"Update": {
            "TableName": TABLE.name, "Key": {"pk": f"FAMILY#{familyId}", "sk": "META"},
            "UpdateExpression": "SET ownerId = :o", "ExpressionAttributeValues": {":o": others[0]["userId"]}}})
    transact(items, "Your family changed while leaving. Try again.")
    return my_families_view({**profile, "familyIds": sorted(family_ids(profile) - {familyId})})


@app.post("/families/{familyId}/invite-code", response_model=Family, tags=["families"],
          summary="Replace the invite code (owner only; the old code stops working)")
def rotate_invite_code(familyId: str, profile: Writer):
    family = require_family(profile, familyId, owner_only=True)
    transact(replace_invite_code(family), "Could not create a new code. Try again.")
    return family_view(familyId, profile["userId"])


@app.delete("/families/{familyId}/members/{userId}", response_model=Family, tags=["families"],
            summary="Remove a member (owner only; the invite code is replaced so they can't rejoin with it)")
def remove_member(familyId: str, userId: str, profile: Writer):
    family = require_family(profile, familyId, owner_only=True)
    if userId == profile["userId"]:
        raise ApiError(400, "Use 'leave family' to remove yourself.")
    # The removed account may not have been upgraded from a single familyId yet.
    upgrade_profile_by_id(userId)
    # One transaction: the member leaves and the code they know stops working together, or neither happens.
    transact([
        {"Delete": {"TableName": TABLE.name, "Key": {"pk": family["pk"], "sk": f"MEMBER#{userId}"},
                    "ConditionExpression": "attribute_exists(pk)"}},
        remove_family_from_profile(userId, familyId),
        *replace_invite_code(family),
    ], "That account is not in your family.")
    return family_view(familyId, profile["userId"])


def replace_invite_code(family):
    """Transaction items that retire a family's invite code and give it a new one."""
    code = new_invite_code()
    return [
        {"Delete": {"TableName": TABLE.name, "Key": {"pk": f"INVITE#{family['inviteCode']}", "sk": "META"}}},
        {"Put": {"TableName": TABLE.name, "ConditionExpression": "attribute_not_exists(pk)", "Item": {
            "pk": f"INVITE#{code}", "sk": "META", "familyId": family["familyId"]}}},
        {"Update": {"TableName": TABLE.name, "Key": {"pk": family["pk"], "sk": "META"},
                    "UpdateExpression": "SET inviteCode = :c", "ExpressionAttributeValues": {":c": code}}},
    ]


def upgrade_profile_by_id(user_id):
    item = TABLE.get_item(Key={"pk": f"USER#{user_id}", "sk": "PROFILE"}).get("Item")
    if item and "familyId" in item:
        upgrade_single_family(item)


# ---------- public (signed-out) routes ----------

@app.get("/public/recipes", response_model=RecipeList, tags=["public"], dependencies=[Depends(anonymous)])
def public_list():
    return {"recipes": present(query_feed("PUBLIC"), None, "cover")}


@app.get("/public/recipes/{id}", response_model=Recipe, tags=["public"], dependencies=[Depends(anonymous)])
def public_get(id: str):
    return present([visible_recipe(id, None)], None)[0]


@app.get("/public/recipes/{id}/comments", response_model=CommentList, tags=["public"],
         dependencies=[Depends(anonymous)])
def public_comments(id: str):
    return comments_for(visible_recipe(id, None))


# ---------- photos ----------

@app.post("/photos", response_model=PhotoUploadTicket, status_code=201, tags=["photos"])
def start_photo_upload(photo_in: PhotoUpload, profile: Uploader):
    photo_id = uuid.uuid4().hex
    user_id = profile["userId"]
    TABLE.put_item(Item=photos.new_item(user_id, photo_id, photo_in.contentType,
                                        photo_in.width, photo_in.height, now_iso()))
    return {
        "photoId": photo_id,
        "full": photos.presign_upload(photos.photo_key(user_id, photo_id, "full"),
                                      photo_in.contentType, photos.FULL_MAX_BYTES),
        "thumb": photos.presign_upload(photos.photo_key(user_id, photo_id, "thumb"),
                                       photo_in.contentType, photos.THUMB_MAX_BYTES),
    }


@app.get("/photos/{photoId}", response_model=Photo, tags=["photos"])
def get_photo(photoId: str, profile: Reader):
    # Looked up under the caller's own account, so anyone else's photo is simply not found.
    item = TABLE.get_item(Key=photos.photo_item_key(profile["userId"], photoId)).get("Item")
    if not item:
        raise ApiError(404, "Photo not found.")
    return photos.view(item, include_full=True)


# Lambda entry point (handler = "main.handler").
handler = Mangum(app, lifespan="off")
