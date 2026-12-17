#!/usr/bin/env python3
"""Local photograph-discovery scaffold for the NJ Black Press Archive.

Commands:
  seed      Build a candidate manifest from the published clipping crops.
  validate  Check a manifest's fields and its items against current rights
            and public publication records.
  search    Metadata text search over a manifest.
  export    Write selected manifest items to CSV.

This is metadata search only. It does not detect photographs, run models,
compare images or rank by visual or semantic similarity. See README.md.
"""

import argparse
import csv
import hashlib
import json
import math
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA_VERSION = 1
DEFAULT_REPO = Path(__file__).resolve().parents[2]
DEFAULT_LOCAL_DIR = Path(__file__).resolve().parent / "local"

CLIPPINGS = "docs/data/clippings.json"
PUBLIC_PUBLICATIONS = "docs/data/publications.json"
SOURCE_CATALOG = "data/research/source-catalog.json"
RIGHTS_MANIFEST = "data/research/rights/rights-manifest.json"

# Rights statuses that allow a published derivative (CLAUDE.md, "Evidence and
# rights"). The rights manifest owns the decision; this tool only reads it.
PERMITTED_RIGHTS = ("publishable", "publishable_with_credit", "crop_first")
USAGE = {
    "publishable": "Publishable with the citation.",
    "publishable_with_credit": "Publishable only with the rightsCitation credit.",
    "crop_first": (
        "Use only this published crop with its rightsCitation. "
        "The full source page is not cleared for publication."
    ),
}
REVIEW_STATES = ("unreviewed", "confirmed_photo", "not_photo")

IMAGE_PREFIX = "docs/images/evidence/"
SOURCE_PREFIX = "data/research/"
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")

REQUIRED_ITEM_FIELDS = (
    "id", "image", "imageSha256", "sourcePath", "sourceUrl", "citation", "caption", "alt",
    "publicationIds", "width", "height", "rightsStatus", "rightsCitation",
    "review",
)
OPTIONAL_ITEM_FIELDS = ("photoBounds", "reviewNote")
TOP_LEVEL_FIELDS = ("schemaVersion", "description", "items")

MANIFEST_DESCRIPTION = (
    "Local NJ Black Press photograph-discovery candidates. Each item is a "
    "published clipping crop; a crop may be text, an ad or a photograph, and "
    "only an editor's review marks it a photograph. Metadata search only."
)
SEARCH_NOTICE = (
    "Metadata search only: matches citations, caption, alt text, IDs, source "
    "URL, review note and publication names. Semantic and visual similarity "
    "are not implemented."
)
CSV_COLUMNS = (
    "id", "review", "image", "imageSha256", "width", "height", "photoBounds",
    "publicationIds", "publicationNames", "citation", "caption", "alt",
    "sourceUrl", "sourcePath", "rightsStatus", "rightsCitation", "usage",
    "reviewNote",
)
FORMULA_OPERATORS = ("=", "+", "-", "@")
CONTROL_PREFIXES = ("\t", "\r", "\n")


class ToolError(Exception):
    """A short message for the user; the CLI exits nonzero."""


# ---------------------------------------------------------------- input/output

def _reject_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(
                handle,
                object_pairs_hook=_no_duplicate_keys,
                parse_constant=_reject_constant,
            )
    except FileNotFoundError:
        raise ToolError(f"{path}: file not found") from None
    except (ValueError, UnicodeDecodeError) as error:
        raise ToolError(f"{path}: not valid JSON ({error})") from None


def check_output_path(path, repo):
    """Refuse an existing file and any path inside the site or data folders."""
    path = Path(path).resolve()
    for protected in ("docs", "data"):
        if path.is_relative_to((repo / protected).resolve()):
            raise ToolError(f"{path}: refusing to write inside {protected}/")
    if path.exists():
        raise ToolError(f"{path}: already exists; choose another --out path")
    return path


def open_new(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # "x" fails if the file appeared after the check, so nothing is clobbered.
    return open(path, "x", encoding="utf-8", newline="")


def file_sha256(path):
    """Hex SHA-256 of a file, read in blocks to keep memory low."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------- repository

def normalize_path(path):
    return path.replace("\\", "/") if isinstance(path, str) else path


class RepoState:
    """Current clipping index, rights decisions and public publications."""

    def __init__(self, repo):
        self.repo = Path(repo)
        clippings = read_json(self.repo / CLIPPINGS)
        publications = read_json(self.repo / PUBLIC_PUBLICATIONS)
        rights = read_json(self.repo / RIGHTS_MANIFEST)
        try:
            self.clippings = list(clippings["clippings"])
            self.public_names = {
                p["id"]: p.get("name") or "" for p in publications["publications"]
            }
            self.rights = {
                normalize_path(entry["path"]): entry for entry in rights["files"]
            }
            self.clipping_by_image = {
                IMAGE_PREFIX + c["webPath"][len("images/evidence/"):]: c
                for c in self.clippings
                if isinstance(c.get("webPath"), str)
                and c["webPath"].startswith("images/evidence/")
            }
        except (KeyError, TypeError, AttributeError) as error:
            raise ToolError(f"repository data has an unexpected shape: {error}") from None
        self.source_urls = read_source_urls(self.repo / SOURCE_CATALOG)

    def stale_reasons(self, item):
        """Why an item is no longer eligible under the current repository."""
        reasons = []
        current = self.clipping_by_image.get(item["image"])
        if current is None:
            reasons.append("no longer in the public clipping index")
        elif normalize_path(current.get("sourcePath")) != item["sourcePath"]:
            reasons.append("clipping index lists a different sourcePath")
        else:
            # A review describes one crop: its text, size and bytes. Any change
            # means the review may describe different content.
            changed = [f for f in ("citation", "caption", "alt", "width", "height")
                       if current.get(f) != item[f]]
            if changed:
                reasons.append(f"clipping index changed {', '.join(changed)}; re-seed")
            linked = set(current.get("publicationIds") or [])
            unlinked = [i for i in item["publicationIds"] if i not in linked]
            if unlinked:
                reasons.append(f"publication IDs not linked to this clipping: {unlinked}")
        if self.source_urls.get(item["sourcePath"]) != {item["sourceUrl"]}:
            reasons.append("sourceUrl does not match the current source-catalog keeper")
        entry = self.rights.get(item["sourcePath"])
        if entry is None:
            reasons.append("no current rights entry")
        elif entry.get("status") not in PERMITTED_RIGHTS:
            reasons.append(f"rights status is now {entry.get('status')!r}")
        else:
            if entry.get("status") != item["rightsStatus"]:
                reasons.append(f"rights status changed to {entry.get('status')!r}; re-seed")
            if entry.get("citation") != item["rightsCitation"]:
                reasons.append("rights citation changed in the rights manifest; re-seed")
        hidden = [i for i in item["publicationIds"] if i not in self.public_names]
        if hidden:
            reasons.append(f"publication IDs not public: {hidden}")
        crop = self.repo / item["image"]
        if not crop.is_file():
            reasons.append(f"crop file missing: {item['image']}")
        elif file_sha256(crop) != item["imageSha256"]:
            reasons.append("crop file bytes changed (imageSha256); re-seed")
        return reasons


def read_source_urls(path):
    """Map normalized keeper localFile -> set of keeper URLs."""
    catalog = read_json(path)
    urls = {}
    try:
        for publication in catalog["publications"]:
            for keeper in publication.get("keepers") or []:
                local_file = normalize_path(keeper.get("localFile"))
                if local_file:
                    urls.setdefault(local_file, set()).add(keeper.get("url") or "")
    except (KeyError, TypeError, AttributeError) as error:
        raise ToolError(f"source catalog has an unexpected shape: {error}") from None
    return urls


# ---------------------------------------------------------------- seed

def seed_manifest(state):
    """Return (manifest, exclusions). Exclusions are (image or path, reason)."""
    source_urls = state.source_urls
    items, exclusions, ids = [], [], {}

    for clipping in state.clippings:
        web_path = clipping.get("webPath")
        label = web_path or "<clipping without webPath>"
        if not isinstance(web_path, str) or not web_path.startswith("images/evidence/"):
            exclusions.append((label, "webPath is not a published evidence crop"))
            continue
        image = IMAGE_PREFIX + web_path[len("images/evidence/"):]
        source_path = normalize_path(clipping.get("sourcePath"))

        entry = state.rights.get(source_path)
        if entry is None:
            exclusions.append((image, "no rights entry for sourcePath"))
            continue
        status = entry.get("status")
        if status not in PERMITTED_RIGHTS:
            exclusions.append((image, f"rights status {status!r} is not permitted"))
            continue
        if clipping.get("status") != status:
            exclusions.append(
                (image, "clipping index status differs from the rights manifest")
            )
            continue

        public_ids = [i for i in clipping.get("publicationIds") or []
                      if i in state.public_names]
        if not public_ids:
            exclusions.append((image, "no public publication"))
            continue

        urls = source_urls.get(source_path)
        if not urls:
            exclusions.append((image, "no source-catalog keeper for sourcePath"))
            continue
        if len(urls) > 1:
            exclusions.append((image, "source-catalog keepers disagree on URL"))
            continue
        url = next(iter(urls))
        if not is_http_url(url):
            exclusions.append((image, "source URL is not http(s)"))
            continue

        if not (state.repo / image).is_file():
            exclusions.append((image, "crop file missing"))
            continue

        item_id = Path(image).stem
        item = {
            "id": item_id,
            "image": image,
            "imageSha256": file_sha256(state.repo / image),
            "sourcePath": source_path,
            "sourceUrl": url,
            "citation": clipping.get("citation"),
            "caption": clipping.get("caption"),
            "alt": clipping.get("alt"),
            "publicationIds": sorted(set(public_ids)),
            "width": clipping.get("width"),
            "height": clipping.get("height"),
            "rightsStatus": status,
            "rightsCitation": entry.get("citation"),
            "review": "unreviewed",
        }
        errors = item_errors(item)
        if errors:
            exclusions.append((image, "; ".join(errors)))
            continue
        if item_id in ids:
            exclusions.append((image, f"crop ID {item_id!r} repeats {ids[item_id]}"))
            continue
        ids[item_id] = image
        items.append(item)

    items.sort(key=lambda item: item["id"])
    exclusions.sort()
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "description": MANIFEST_DESCRIPTION,
        "items": items,
    }
    return manifest, exclusions


# ---------------------------------------------------------------- validate

def is_http_url(value):
    if not isinstance(value, str):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def path_error(value, prefix):
    if not isinstance(value, str) or not value:
        return "must be a non-empty string"
    if "\\" in value or value.startswith("/") or re.match(r"[A-Za-z]:", value):
        return "must be a relative path with forward slashes"
    if any(part in ("", ".", "..") for part in value.split("/")):
        return "must not contain empty, '.' or '..' segments"
    if not value.startswith(prefix):
        return f"must be under {prefix}"
    return None


def item_errors(item):
    """Field errors for one item, without repository checks."""
    if not isinstance(item, dict):
        return ["must be an object"]
    errors = []
    missing = [f for f in REQUIRED_ITEM_FIELDS if f not in item]
    if missing:
        errors.append(f"missing fields: {', '.join(missing)}")
    unknown = sorted(set(item) - set(REQUIRED_ITEM_FIELDS) - set(OPTIONAL_ITEM_FIELDS))
    if unknown:
        errors.append(f"unknown fields: {', '.join(unknown)}")

    def check(field, ok, message):
        if field in item and not ok(item[field]):
            errors.append(f"{field}: {message}")

    check("id", lambda v: isinstance(v, str) and ID_PATTERN.fullmatch(v),
          "must be letters, digits, '.', '_' or '-'")
    for field, prefix in (("image", IMAGE_PREFIX), ("sourcePath", SOURCE_PREFIX)):
        if field in item:
            problem = path_error(item[field], prefix)
            if problem:
                errors.append(f"{field}: {problem}")
    check("imageSha256", lambda v: isinstance(v, str) and SHA256_PATTERN.fullmatch(v),
          "must be 64 lowercase hexadecimal characters")
    check("sourceUrl", is_http_url, "must be an http(s) URL")
    for field in ("citation", "rightsCitation"):
        check(field, lambda v: isinstance(v, str) and v.strip(),
              "must be a non-empty string")
    for field in ("caption", "alt", "reviewNote"):
        check(field, lambda v: isinstance(v, str), "must be a string")
    check("publicationIds",
          lambda v: isinstance(v, list) and v and all(is_int(i) and i > 0 for i in v)
          and len(set(v)) == len(v),
          "must be a non-empty list of unique positive integers")
    for field in ("width", "height"):
        check(field, lambda v: is_int(v) and v > 0, "must be a positive integer")
    check("rightsStatus", lambda v: v in PERMITTED_RIGHTS,
          f"must be one of {', '.join(PERMITTED_RIGHTS)}")
    check("review", lambda v: v in REVIEW_STATES,
          f"must be one of {', '.join(REVIEW_STATES)}")
    if "photoBounds" in item:
        bounds = item["photoBounds"]
        if not (isinstance(bounds, list) and len(bounds) == 4
                and all(is_number(b) and 0 <= b <= 1 for b in bounds)):
            errors.append("photoBounds: must be four finite numbers from 0 to 1")
        elif not (bounds[0] < bounds[2] and bounds[1] < bounds[3]):
            errors.append("photoBounds: must be [left, top, right, bottom] "
                          "with left < right and top < bottom")
        if item.get("review") != "confirmed_photo":
            errors.append("photoBounds: allowed only when review is confirmed_photo")
    return errors


def manifest_errors(manifest):
    """Structural errors for a manifest, labelled by item."""
    if not isinstance(manifest, dict):
        return ["manifest: must be a JSON object"]
    errors = []
    version = manifest.get("schemaVersion")
    if not is_int(version) or version != SCHEMA_VERSION:
        errors.append(f"schemaVersion: must be {SCHEMA_VERSION}, found {version!r}")
    unknown = sorted(set(manifest) - set(TOP_LEVEL_FIELDS))
    if unknown:
        errors.append(f"manifest: unknown fields: {', '.join(unknown)}")
    if "description" in manifest and not isinstance(manifest["description"], str):
        errors.append("description: must be a string")
    items = manifest.get("items")
    if not isinstance(items, list):
        errors.append("items: must be a list")
        return errors
    seen = {}
    for index, item in enumerate(items):
        label = f"items[{index}]"
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            label += f" ({item['id']})"
            if item["id"] in seen:
                errors.append(f"{label}: id repeats items[{seen[item['id']]}]")
            seen.setdefault(item["id"], index)
        errors.extend(f"{label}: {message}" for message in item_errors(item))
    return errors


def load_manifest(path):
    manifest = read_json(path)
    errors = manifest_errors(manifest)
    if errors:
        raise ToolError(format_errors(path, errors))
    return manifest


def format_errors(path, errors, limit=20):
    lines = [f"{path}: {len(errors)} problem(s)"]
    lines += [f"  {e}" for e in errors[:limit]]
    if len(errors) > limit:
        lines.append(f"  ... and {len(errors) - limit} more")
    return "\n".join(lines)


def eligible_items(manifest, state):
    """Split items into current ones and (item, reasons) for stale ones."""
    current, stale = [], []
    for item in manifest["items"]:
        reasons = state.stale_reasons(item)
        if reasons:
            stale.append((item, reasons))
        else:
            current.append(item)
    return current, stale


def warn_stale(stale):
    if stale:
        print(f"Skipped {len(stale)} item(s) no longer eligible under current "
              "rights or public records:", file=sys.stderr)
        for item, reasons in stale:
            print(f"  {item['id']}: {'; '.join(reasons)}", file=sys.stderr)


# ---------------------------------------------------------------- search

def fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def select_items(items, state, text=None, publication=None, photos_only=False):
    """Filter items. not_photo items are hidden; photos_only keeps confirmed ones."""
    terms = fold(text).split() if text else []
    selected = []
    for item in items:
        if item["review"] == "not_photo":
            continue
        if photos_only and item["review"] != "confirmed_photo":
            continue
        if publication is not None and publication not in item["publicationIds"]:
            continue
        haystack = fold(" ".join([
            item["id"], item["citation"], item["rightsCitation"],
            item["caption"], item["alt"],
            item["sourceUrl"], item.get("reviewNote", ""),
            *(state.public_names.get(i, "") for i in item["publicationIds"]),
        ]))
        if all(term in haystack for term in terms):
            selected.append(item)
    return selected


def describe(item, state):
    names = ", ".join(
        f"{i} {state.public_names.get(i, '')}".strip() for i in item["publicationIds"]
    )
    lines = [
        f"{item['id']}  [{item['review']}]  {item['rightsStatus']}",
        f"  Publications: {names}",
        f"  Citation: {item['citation']}",
        f"  Rights citation: {item['rightsCitation']}",
        f"  Caption: {item['caption']}",
        f"  Crop: {item['image']} ({item['width']}x{item['height']})",
        f"  Source: {item['sourceUrl']}",
    ]
    if "photoBounds" in item:
        lines.append(f"  Photo bounds: {item['photoBounds']}")
    if item.get("reviewNote"):
        lines.append(f"  Review note: {item['reviewNote']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- export

def protect_cell(value):
    """Stop spreadsheet programs from running a cell as a formula.

    Protects a leading tab, CR or LF, and a formula operator as the first
    non-whitespace character.
    """
    if isinstance(value, str) and (
        value.startswith(CONTROL_PREFIXES)
        or value.lstrip().startswith(FORMULA_OPERATORS)
    ):
        return "'" + value
    return value


def csv_row(item, state):
    bounds = item.get("photoBounds")
    row = {
        "id": item["id"],
        "review": item["review"],
        "image": item["image"],
        "imageSha256": item["imageSha256"],
        "width": item["width"],
        "height": item["height"],
        "photoBounds": json.dumps(bounds) if bounds is not None else "",
        "publicationIds": ";".join(str(i) for i in item["publicationIds"]),
        "publicationNames": ";".join(
            state.public_names.get(i, "") for i in item["publicationIds"]
        ),
        "citation": item["citation"],
        "caption": item["caption"],
        "alt": item["alt"],
        "sourceUrl": item["sourceUrl"],
        "sourcePath": item["sourcePath"],
        "rightsStatus": item["rightsStatus"],
        "rightsCitation": item["rightsCitation"],
        "usage": USAGE[item["rightsStatus"]],
        "reviewNote": item.get("reviewNote", ""),
    }
    return {key: protect_cell(value) for key, value in row.items()}


# ---------------------------------------------------------------- commands

def cmd_seed(args):
    repo = Path(args.repo)
    out = check_output_path(args.out or DEFAULT_LOCAL_DIR / "candidates.json", repo)
    manifest, exclusions = seed_manifest(RepoState(repo))
    with open_new(out) as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(f"Wrote {len(manifest['items'])} candidate(s) to {out}")
    print("All candidates are unreviewed clipping crops, not confirmed photographs.")
    print(f"Excluded {len(exclusions)} clipping(s).")
    for image, reason in exclusions:
        print(f"  {image}: {reason}")
    return 0


def cmd_validate(args):
    manifest = load_manifest(args.manifest)
    _, stale = eligible_items(manifest, RepoState(args.repo))
    if stale:
        errors = [f"{item['id']}: {'; '.join(r)}" for item, r in stale]
        raise ToolError(format_errors(args.manifest, errors))
    counts = {state: 0 for state in REVIEW_STATES}
    for item in manifest["items"]:
        counts[item["review"]] += 1
    summary = ", ".join(f"{n} {state}" for state, n in counts.items())
    print(f"{args.manifest}: valid, {len(manifest['items'])} item(s) ({summary})")
    return 0


def selected_from_args(args):
    manifest = load_manifest(args.manifest)
    state = RepoState(args.repo)
    current, stale = eligible_items(manifest, state)
    warn_stale(stale)
    text = " ".join(args.words)
    return state, select_items(current, state, text, args.publication, args.photos)


def cmd_search(args):
    state, selected = selected_from_args(args)
    print(SEARCH_NOTICE)
    print()
    for item in selected[: args.limit] if args.limit else selected:
        print(describe(item, state))
        print()
    shown = min(len(selected), args.limit) if args.limit else len(selected)
    print(f"{len(selected)} match(es); showing {shown}.")
    return 0


def cmd_export(args):
    out = check_output_path(args.out or DEFAULT_LOCAL_DIR / "export.csv", Path(args.repo))
    state, selected = selected_from_args(args)
    with open_new(out) as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for item in selected:
            writer.writerow(csv_row(item, state))
    print(f"Wrote {len(selected)} row(s) to {out}")
    print("This CSV lists selected local metadata. It is not a photograph index.")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="photo_search.py",
        description="Local metadata tools for finding photographs among "
                    "published clipping crops. No image or similarity search.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_repo(p):
        p.add_argument("--repo", default=str(DEFAULT_REPO),
                       help="repository root (default: this checkout)")

    default_manifest = str(DEFAULT_LOCAL_DIR / "candidates.json")

    p = sub.add_parser("seed", help="build a candidate manifest from clipping crops")
    add_repo(p)
    p.add_argument("--out", help="new manifest path (default: tools/photo-search/local/candidates.json)")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("validate", help="check a manifest against its schema and current rights")
    add_repo(p)
    p.add_argument("manifest", nargs="?", default=default_manifest,
                   help="manifest path (default: tools/photo-search/local/candidates.json)")
    p.set_defaults(func=cmd_validate)

    for name, func, help_text in (
        ("search", cmd_search, "metadata text search over a manifest"),
        ("export", cmd_export, "write selected items to a new CSV file"),
    ):
        p = sub.add_parser(name, help=help_text)
        add_repo(p)
        p.add_argument("words", nargs="*", help="words that must all appear in the metadata")
        p.add_argument("--manifest", default=default_manifest,
                       help="manifest path (default: tools/photo-search/local/candidates.json)")
        p.add_argument("--publication", type=int, help="public publication ID")
        p.add_argument("--photos", action="store_true",
                       help="only items an editor marked confirmed_photo")
        p.set_defaults(func=func)
        if name == "search":
            p.add_argument("--limit", type=int, default=20,
                           help="results to print; 0 prints all (default: 20)")
        else:
            p.add_argument("--out", help="new CSV path (default: tools/photo-search/local/export.csv)")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
