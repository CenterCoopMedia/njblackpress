#!/usr/bin/env python3
"""Contract tests for photo_search.py.

Run: python3 tools/photo-search/test_photo_search.py

Every repository file here is a SYNTHETIC FIXTURE written into a temporary
folder. The names, citations and example.test URLs are invented test data, not
archive records, and the crop files hold a short placeholder byte string,
not scans.
"""

import contextlib
import copy
import csv
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import photo_search as ps  # noqa: E402

PUBLIC = [
    {"id": 1, "name": "Fixture Ledger"},
    {"id": 2, "name": "Fixture Café Weekly"},
]
WITHHELD_ID = 3  # in no public record: an editorial hold


def clipping(name, status, pub_ids, caption="Fixture caption."):
    return {
        "sourcePath": f"data/research/fixture/{name}-page.jpg",
        "webPath": f"images/evidence/{name}.jpg",
        "publicationIds": pub_ids,
        "status": status,
        "citation": f"Fixture Gazette, {name}, p. 1.",
        "caption": caption,
        "width": 400,
        "height": 300,
        "alt": f"Fixture alt text for {name}.",
    }


def fixture_data():
    clippings = [
        clipping("a-public", "publishable", [1], caption="Señora Ana Pérez spoke — fixture."),
        clipping("b-crop", "crop_first", [2, WITHHELD_ID]),
        clipping("c-withheld-only", "publishable", [WITHHELD_ID]),
        clipping("d-downgraded", "crop_first", [1]),
        clipping("e-no-rights", "publishable", [1]),
        clipping("f-ftp-url", "publishable", [1]),
        clipping("g-missing-file", "publishable", [1]),
        clipping("h-credit", "publishable_with_credit", [1, 2]),
    ]
    rights = [
        {"path": c["sourcePath"], "status": c["status"], "citation": c["citation"]}
        for c in clippings if not c["webPath"].endswith("e-no-rights.jpg")
    ]
    for entry in rights:
        if "d-downgraded" in entry["path"]:
            entry["status"] = "metadata_only"
        if "h-credit" in entry["path"]:
            # The rights owner may word the credit differently from the clipping.
            entry["citation"] = "Fixture Gazette, h-credit, p. 1. Credit: Fixture Library."
    keepers = []
    for c in clippings:
        name = Path(c["webPath"]).stem
        url = ("ftp://example.test/f" if name == "f-ftp-url"
               else f"https://example.test/{name}")
        # One keeper uses Windows separators to prove the normalized join.
        local = c["sourcePath"].replace("/", "\\") if name == "a-public" else c["sourcePath"]
        keepers.append({"kind": "fixture", "url": url, "localFile": local})
    return {
        "clippings": {"clippings": clippings, "metadata": {"fixture": True}},
        "publications": {"publications": PUBLIC, "metadata": {"fixture": True}},
        "rights": {"files": rights, "metadata": {"fixture": True}},
        "catalog": {"publications": [{"id": 1, "keepers": keepers}]},
    }


def write_repo(root, data):
    files = {
        ps.CLIPPINGS: data["clippings"],
        ps.PUBLIC_PUBLICATIONS: data["publications"],
        ps.RIGHTS_MANIFEST: data["rights"],
        ps.SOURCE_CATALOG: data["catalog"],
    }
    for rel, payload in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    for c in data["clippings"]["clippings"]:
        if "g-missing-file" not in c["webPath"]:
            crop = root / "docs" / c["webPath"]
            crop.parent.mkdir(parents=True, exist_ok=True)
            crop.write_bytes(crop_bytes(c["webPath"]))


def crop_bytes(web_path, version=1):
    return f"fixture crop placeholder {web_path} v{version}".encode("utf-8")


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ps.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "repo"
        self.data = fixture_data()
        write_repo(self.repo, self.data)
        self.manifest_path = self.tmp / "candidates.json"
        code, self.seed_out, _ = run("seed", "--repo", self.repo, "--out", self.manifest_path)
        self.assertEqual(code, 0)

    def manifest(self):
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def save(self, manifest, name="edited.json"):
        path = self.tmp / name
        path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        return path


class SeedTest(Base):
    def test_keeps_only_permitted_public_crops(self):
        items = {i["id"]: i for i in self.manifest()["items"]}
        self.assertEqual(sorted(items), ["a-public", "b-crop", "h-credit"])
        self.assertEqual(items["b-crop"]["publicationIds"], [2])
        self.assertEqual(items["h-credit"]["publicationIds"], [1, 2])
        self.assertEqual(items["a-public"]["sourceUrl"], "https://example.test/a-public")
        self.assertEqual(items["h-credit"]["citation"], "Fixture Gazette, h-credit, p. 1.")
        self.assertEqual(items["h-credit"]["rightsCitation"],
                         "Fixture Gazette, h-credit, p. 1. Credit: Fixture Library.")

    def test_reports_each_exclusion(self):
        expected = {
            "c-withheld-only": "no public publication",
            "d-downgraded": "'metadata_only' is not permitted",
            "e-no-rights": "no rights entry",
            "f-ftp-url": "not http(s)",
            "g-missing-file": "crop file missing",
        }
        self.assertIn("Excluded 5 clipping(s).", self.seed_out)
        for name, reason in expected.items():
            line = next(l for l in self.seed_out.splitlines() if f"/{name}.jpg" in l)
            self.assertIn(reason, line)

    def test_items_are_unreviewed_crops_with_provenance(self):
        for item in self.manifest()["items"]:
            self.assertEqual(item["review"], "unreviewed")
            self.assertTrue(item["image"].startswith("docs/images/evidence/"))
            self.assertTrue(item["sourcePath"].startswith("data/research/"))
            self.assertNotEqual(item["image"], item["sourcePath"])
            self.assertTrue(item["citation"])
            self.assertNotIn("photoBounds", item)
            crop = (self.repo / item["image"]).read_bytes()
            self.assertEqual(item["imageSha256"], hashlib.sha256(crop).hexdigest())
        self.assertEqual(ps.manifest_errors(self.manifest()), [])

    def test_output_is_deterministic_and_keeps_unicode(self):
        second = self.tmp / "second.json"
        self.assertEqual(run("seed", "--repo", self.repo, "--out", second)[0], 0)
        first_bytes = self.manifest_path.read_bytes()
        self.assertEqual(first_bytes, second.read_bytes())
        self.assertIn("Señora Ana Pérez spoke — fixture.".encode("utf-8"), first_bytes)


class ValidationTest(Base):
    def item_error(self, change):
        manifest = self.manifest()
        change(manifest["items"][0])
        return "\n".join(ps.manifest_errors(manifest))

    def test_field_errors(self):
        cases = [
            (lambda i: i.update(width=True), "width: must be a positive integer"),
            (lambda i: i.update(height=0), "height: must be a positive integer"),
            (lambda i: i.update(width=1.5), "width: must be a positive integer"),
            (lambda i: i.pop("citation"), "missing fields: citation"),
            (lambda i: i.update(citation=" "), "citation: must be a non-empty string"),
            (lambda i: i.pop("rightsCitation"), "missing fields: rightsCitation"),
            (lambda i: i.update(rightsCitation=""), "rightsCitation: must be a non-empty string"),
            (lambda i: i.update(review="photo"), "review: must be one of"),
            (lambda i: i.update(rightsStatus="metadata_only"), "rightsStatus: must be one of"),
            (lambda i: i.update(image="docs/images/evidence/../x.jpg"), "image: must not contain"),
            (lambda i: i.update(image="/docs/images/evidence/x.jpg"), "image: must be a relative path"),
            (lambda i: i.update(image="docs\\images\\evidence\\x.jpg"), "image: must be a relative path"),
            (lambda i: i.update(image="data/research/fixture/a-page.jpg"), "image: must be under docs/images/evidence/"),
            (lambda i: i.update(sourcePath="../a.jpg"), "sourcePath: must not contain"),
            (lambda i: i.pop("imageSha256"), "missing fields: imageSha256"),
            (lambda i: i.update(imageSha256="AB" * 32), "imageSha256: must be 64 lowercase"),
            (lambda i: i.update(imageSha256="ab" * 31), "imageSha256: must be 64 lowercase"),
            (lambda i: i.update(sourceUrl="javascript:alert(1)"), "sourceUrl: must be an http(s) URL"),
            (lambda i: i.update(publicationIds=[]), "publicationIds: must be"),
            (lambda i: i.update(publicationIds=[True]), "publicationIds: must be"),
            (lambda i: i.update(publicationIds=[1, 1]), "publicationIds: must be"),
            (lambda i: i.update(photoBounds=[0, 0, 1, 1]), "allowed only when review is confirmed_photo"),
            (lambda i: i.update(review="confirmed_photo", photoBounds=[0.5, 0, 0.4, 1]), "left < right"),
            (lambda i: i.update(review="confirmed_photo", photoBounds=[0, 0, 1, 1.2]), "from 0 to 1"),
            (lambda i: i.update(review="confirmed_photo", photoBounds=[0, 0, 1, float("nan")]), "from 0 to 1"),
            (lambda i: i.update(review="confirmed_photo", photoBounds=[0, 0, True, 1]), "from 0 to 1"),
            (lambda i: i.update(review="confirmed_photo", photoBounds=[0, 0, 1]), "four finite numbers"),
            (lambda i: i.update(reveiw="confirmed_photo"), "unknown fields: reveiw"),
        ]
        for change, expected in cases:
            with self.subTest(expected=expected):
                message = self.item_error(change)
                self.assertIn(expected, message)
                self.assertIn("items[0] (", message)

    def test_valid_review_with_bounds_passes(self):
        manifest = self.manifest()
        manifest["items"][0].update(review="confirmed_photo",
                                    photoBounds=[0, 0.1, 1, 0.9], reviewNote="Fixture note.")
        self.assertEqual(ps.manifest_errors(manifest), [])

    def test_manifest_errors(self):
        manifest = self.manifest()
        manifest["schemaVersion"] = 2
        self.assertIn("schemaVersion: must be 1", "\n".join(ps.manifest_errors(manifest)))
        manifest["schemaVersion"] = True
        self.assertIn("schemaVersion: must be 1", "\n".join(ps.manifest_errors(manifest)))
        manifest = self.manifest()
        manifest["items"][1]["id"] = manifest["items"][0]["id"]
        self.assertIn("id repeats items[0]", "\n".join(ps.manifest_errors(manifest)))
        self.assertEqual(ps.manifest_errors([]), ["manifest: must be a JSON object"])

    def test_cli_fails_closed_on_malformed_json(self):
        bodies = {
            "nan.json": '{"schemaVersion": 1, "items": [], "x": NaN}',
            "dup.json": '{"schemaVersion": 1, "items": [], "items": []}',
            "trunc.json": '{"schemaVersion": 1, "items": [',
        }
        for name, body in bodies.items():
            path = self.tmp / name
            path.write_text(body, encoding="utf-8")
            for command in ("validate", "search", "export"):
                with self.subTest(name=name, command=command):
                    code, out, err = run(command, "--repo", self.repo,
                                         *([path] if command == "validate" else ["--manifest", path]),
                                         *(["--out", self.tmp / "x.csv"] if command == "export" else []))
                    self.assertEqual(code, 1)
                    self.assertIn("not valid JSON", err)
                    self.assertLess(len(err.splitlines()), 5)
        self.assertFalse((self.tmp / "x.csv").exists())

    def test_cli_validate_reports_counts(self):
        code, out, _ = run("validate", "--repo", self.repo, self.manifest_path)
        self.assertEqual(code, 0)
        self.assertIn("valid, 3 item(s) (3 unreviewed", out)


class CurrentStateTest(Base):
    def change_repo(self, change):
        data = copy.deepcopy(self.data)
        change(data)
        write_repo(self.repo, data)

    def test_rights_downgrade_is_not_retained(self):
        def downgrade(data):
            for entry in data["rights"]["files"]:
                if "a-public" in entry["path"]:
                    entry["status"] = "metadata_only"
        self.change_repo(downgrade)
        code, _, err = run("validate", "--repo", self.repo, self.manifest_path)
        self.assertEqual(code, 1)
        self.assertIn("a-public: rights status is now 'metadata_only'", err)
        code, out, err = run("search", "--repo", self.repo, "--manifest", self.manifest_path, "--limit", 0)
        self.assertEqual(code, 0)
        self.assertNotIn("a-public", out)
        self.assertIn("Skipped 1 item(s)", err)
        csv_path = self.tmp / "out.csv"
        run("export", "--repo", self.repo, "--manifest", self.manifest_path, "--out", csv_path)
        self.assertNotIn("a-public", csv_path.read_text(encoding="utf-8"))

    def test_newly_withheld_publication_is_not_retained(self):
        self.change_repo(lambda d: d["publications"]["publications"].pop(1))
        code, out, err = run("search", "--repo", self.repo, "--manifest", self.manifest_path, "--limit", 0)
        self.assertNotIn("b-crop", out)
        self.assertNotIn("h-credit", out)
        self.assertIn("publication IDs not public: [2]", err)

    def test_rights_citation_change_is_not_retained(self):
        def recredit(data):
            for entry in data["rights"]["files"]:
                if "h-credit" in entry["path"]:
                    entry["citation"] = "Fixture Gazette, h-credit. Credit: New Fixture Owner."
        self.change_repo(recredit)
        code, _, err = run("validate", "--repo", self.repo, self.manifest_path)
        self.assertEqual(code, 1)
        self.assertIn("h-credit: rights citation changed", err)

    def test_local_edits_to_bindings_are_rejected(self):
        cases = {
            "a-public": (lambda i: i.update(publicationIds=[2]),
                         "publication IDs not linked to this clipping: [2]"),
            "b-crop": (lambda i: i.update(sourceUrl="https://example.test/other"),
                       "sourceUrl does not match the current source-catalog keeper"),
            "h-credit": (lambda i: i.update(rightsCitation="Fixture Gazette, h-credit, p. 1."),
                         "rights citation changed"),
        }
        for item_id, (change, expected) in cases.items():
            with self.subTest(item_id=item_id):
                manifest = self.manifest()
                change(next(i for i in manifest["items"] if i["id"] == item_id))
                edited = self.save(manifest)
                code, _, err = run("validate", "--repo", self.repo, edited)
                self.assertEqual(code, 1)
                self.assertIn(f"{item_id}: {expected}", err)
                csv_path = self.tmp / f"{item_id}.csv"
                run("export", "--repo", self.repo, "--manifest", edited, "--out", csv_path)
                self.assertNotIn(f"{item_id}.jpg", csv_path.read_text(encoding="utf-8"))

    def test_changed_keeper_url_is_not_retained(self):
        def move_url(data):
            for keeper in data["catalog"]["publications"][0]["keepers"]:
                if keeper["url"].endswith("/b-crop"):
                    keeper["url"] = "https://example.test/b-crop-moved"
        self.change_repo(move_url)
        code, _, err = run("validate", "--repo", self.repo, self.manifest_path)
        self.assertEqual(code, 1)
        self.assertIn("b-crop: sourceUrl does not match", err)

    def reviewed_manifest(self):
        manifest = self.manifest()
        item = next(i for i in manifest["items"] if i["id"] == "a-public")
        item.update(review="confirmed_photo", photoBounds=[0, 0, 1, 0.5])
        return self.save(manifest, "review.json")

    def assert_review_rejected(self, path, expected):
        code, _, err = run("validate", "--repo", self.repo, path)
        self.assertEqual(code, 1)
        self.assertIn(f"a-public: {expected}", err)
        code, out, err = run("search", "--repo", self.repo, "--manifest", path,
                             "--photos", "--limit", 0)
        self.assertEqual(code, 0)
        self.assertIn("0 match(es)", out)
        self.assertIn("Skipped 1 item(s)", err)

    def test_replaced_crop_bytes_with_same_dimensions_are_rejected(self):
        review = self.reviewed_manifest()
        crop = self.repo / "docs/images/evidence/a-public.jpg"
        crop.write_bytes(crop_bytes("images/evidence/a-public.jpg", version=2))
        # Path, dimensions and every clipping field are unchanged.
        self.assertEqual(self.data["clippings"]["clippings"][0]["width"], 400)
        self.assert_review_rejected(review, "crop file bytes changed (imageSha256)")

    def test_changed_source_dimensions_are_rejected(self):
        review = self.reviewed_manifest()
        self.change_repo(lambda d: d["clippings"]["clippings"][0].update(width=800, height=600))
        self.assert_review_rejected(review, "clipping index changed width, height")

    def test_changed_source_caption_and_alt_are_rejected(self):
        review = self.reviewed_manifest()
        self.change_repo(lambda d: d["clippings"]["clippings"][0].update(
            caption="New fixture caption.", alt="New fixture alt."))
        self.assert_review_rejected(review, "clipping index changed caption, alt")

    def test_unchanged_crop_bytes_keep_review_eligible(self):
        review = self.reviewed_manifest()
        # Rewrite every repository file and crop with identical content.
        self.change_repo(lambda d: None)
        code, out, _ = run("validate", "--repo", self.repo, review)
        self.assertEqual(code, 0)
        self.assertIn("1 confirmed_photo", out)
        code, out, err = run("search", "--repo", self.repo, "--manifest", review,
                             "--photos", "--limit", 0)
        self.assertEqual(code, 0)
        self.assertIn("1 match(es)", out)
        self.assertEqual(err, "")

    def test_crop_removed_from_clipping_index_is_not_retained(self):
        self.change_repo(lambda d: d["clippings"]["clippings"].pop(0))
        code, _, err = run("validate", "--repo", self.repo, self.manifest_path)
        self.assertEqual(code, 1)
        self.assertIn("a-public: no longer in the public clipping index", err)


class NoClobberTest(Base):
    def test_existing_output_is_refused(self):
        before = self.manifest_path.read_bytes()
        code, _, err = run("seed", "--repo", self.repo, "--out", self.manifest_path)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        code, _, err = run("export", "--repo", self.repo, "--manifest", self.manifest_path,
                           "--out", self.manifest_path)
        self.assertEqual(code, 1)
        self.assertEqual(self.manifest_path.read_bytes(), before)

    def test_site_and_data_folders_are_refused(self):
        clippings = self.repo / ps.CLIPPINGS
        before = clippings.read_bytes()
        for target in (self.repo / "docs" / "data" / "new.json",
                       clippings,
                       self.repo / "data" / "photo.json"):
            with self.subTest(target=target):
                code, _, err = run("seed", "--repo", self.repo, "--out", target)
                self.assertEqual(code, 1)
                self.assertIn("refusing to write inside", err)
        self.assertFalse((self.repo / "docs" / "data" / "new.json").exists())
        self.assertEqual(clippings.read_bytes(), before)


class SearchTest(Base):
    def ids(self, *args, manifest=None):
        code, out, _ = run("search", "--repo", self.repo, "--manifest", manifest or self.manifest_path,
                           "--limit", 0, *args)
        self.assertEqual(code, 0)
        self.assertIn("Semantic and visual similarity are not implemented.", out)
        return sorted(i["id"] for i in self.manifest()["items"]
                      if f"\n{i['id']}  [" in out)

    def test_text_terms_and_publication_filter(self):
        self.assertEqual(self.ids(), ["a-public", "b-crop", "h-credit"])
        self.assertEqual(self.ids("SEÑORA pérez"), ["a-public"])
        self.assertEqual(self.ids("señora missingword"), [])
        self.assertEqual(self.ids("café weekly"), ["b-crop", "h-credit"])
        self.assertEqual(self.ids("--publication", 2), ["b-crop", "h-credit"])
        self.assertEqual(self.ids("--publication", WITHHELD_ID), [])

    def test_editor_review_is_honored(self):
        manifest = self.manifest()
        by_id = {i["id"]: i for i in manifest["items"]}
        by_id["a-public"].update(review="confirmed_photo", photoBounds=[0, 0, 1, 0.5])
        by_id["b-crop"]["review"] = "not_photo"
        edited = self.save(manifest)
        self.assertEqual(self.ids("--photos", manifest=edited), ["a-public"])
        self.assertEqual(self.ids(manifest=edited), ["a-public", "h-credit"])


class ExportTest(Base):
    def test_csv_round_trip_and_formula_safety(self):
        # Caption and alt must match the clipping index, so the formula text
        # goes into the synthetic source repository before seeding.
        data = copy.deepcopy(self.data)
        source = next(c for c in data["clippings"]["clippings"] if "b-crop" in c["webPath"])
        source.update(caption='\n =HYPERLINK("https://example.test/x")', alt="  +1 fixture")
        write_repo(self.repo, data)
        seeded = self.tmp / "formula-seed.json"
        self.assertEqual(run("seed", "--repo", self.repo, "--out", seeded)[0], 0)
        manifest = json.loads(seeded.read_text(encoding="utf-8"))
        item = next(i for i in manifest["items"] if i["id"] == "b-crop")
        self.assertEqual(item["caption"], source["caption"])
        item.update(
            review="confirmed_photo",
            photoBounds=[0.25, 0, 0.75, 1],
            reviewNote="@fixture — café",
        )
        csv_path = self.tmp / "out.csv"
        code, out, _ = run("export", "--repo", self.repo, "--manifest", self.save(manifest),
                           "--photos", "--out", csv_path)
        self.assertEqual(code, 0)
        self.assertIn("not a photograph index", out)
        with open(csv_path, encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(list(row), list(ps.CSV_COLUMNS))
        self.assertEqual(row["caption"], "'" + item["caption"])
        self.assertEqual(row["alt"], "'  +1 fixture")
        self.assertEqual(row["reviewNote"], "'@fixture — café")
        self.assertEqual(json.loads(row["photoBounds"]), [0.25, 0, 0.75, 1])
        self.assertEqual(row["publicationIds"], "2")
        self.assertEqual(row["publicationNames"], "Fixture Café Weekly")
        self.assertEqual(row["sourceUrl"], "https://example.test/b-crop")
        self.assertEqual(row["imageSha256"], item["imageSha256"])
        self.assertEqual(row["citation"], item["citation"])
        self.assertEqual(row["rightsCitation"], "Fixture Gazette, b-crop, p. 1.")
        self.assertEqual(row["rightsStatus"], "crop_first")
        self.assertIn("full source page is not cleared", row["usage"])
        self.assertEqual((row["width"], row["height"]), ("400", "300"))

    def test_protect_cell_prefixes(self):
        for value in ("=1", "+1", "-1", "@a", "\tx", "\rx", "\nx", " =1", "  @a",
                      "\t=1", "\n=HYPERLINK(\"https://example.test\")", " -1"):
            self.assertEqual(ps.protect_cell(value), "'" + value)
        for value in ("plain", "", 5, "a=b", " plain", "a\n=b"):
            self.assertEqual(ps.protect_cell(value), value)


if __name__ == "__main__":
    unittest.main()
