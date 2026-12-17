# Photo search

`photo_search.py` is a local research tool for finding photographs among the
archive's published clipping crops. It uses Python 3.9 or later and the
standard library only. It reads repository data, writes files under
`tools/photo-search/local/` (ignored by Git), and makes no network requests.

The tool searches metadata only. It matches words in clipping and rights
citations, captions, alt text, IDs, source URLs, review notes and publication
names. It does not detect photographs, run a model, compare images or rank results by semantic or visual
similarity.

## Boundaries

- The image input is the published crop under `docs/images/evidence/`. The
  tool never reads or links the archival full-page scan as an image.
  `sourcePath` names that scan for provenance only.
- A published clipping crop may show text, an ad or a photograph. Every seeded
  item starts as `unreviewed`. Only an editor's review marks a photograph.
- The tool does not infer identities, dates or historical facts.
- The rights manifest owns rights decisions. The tool only reads them, and it
  adds no rights policy. A `crop_first` decision covers the published crop
  only, never its source page.
- The tool does not change the public site, canonical data, or archive
  records. It refuses to write inside `docs/` or `data/` and never replaces an
  existing file.
- Manifests and exports are local research files. Do not commit them.

## Quickstart

Run these from the repository root of a normal clone:

```bash
python3 tools/photo-search/photo_search.py seed
python3 tools/photo-search/photo_search.py validate
python3 tools/photo-search/photo_search.py search trumpet
python3 tools/photo-search/photo_search.py search --publication 38
python3 tools/photo-search/photo_search.py export --photos
```

`seed` writes `tools/photo-search/local/candidates.json` and lists every
clipping it excluded with the reason. `search`, `validate` and `export` read
that file unless you pass `--manifest` (or a path to `validate`). `export`
writes `tools/photo-search/local/export.csv`. Pass `--out` to choose another
new file. Each command stops with a short error and exit code 1 when its
output already exists or its input is malformed.

## Commands

| Command | Does |
| --- | --- |
| `seed [--out PATH]` | Builds a manifest from the current clipping index. |
| `validate [PATH]` | Checks fields, then checks every item against current rights and public records. |
| `search [WORDS...] [--publication ID] [--photos] [--limit N]` | Prints matching items. Every word must appear. Matching ignores case. |
| `export [WORDS...] [--publication ID] [--photos] [--out PATH]` | Writes the same selection to a new CSV file. |

Every command accepts `--repo PATH` to read another checkout. Search and export
hide items marked `not_photo`. `--photos` keeps only items marked
`confirmed_photo`.

## How seeding works

`seed` reads four files:

| File | Use |
| --- | --- |
| `docs/data/clippings.json` | Published crops: crop path, source path, citation, caption, alt text, dimensions and publication IDs. |
| `data/research/rights/rights-manifest.json` | Current rights status for each source path. |
| `data/research/source-catalog.json` | Source URL, from the keeper whose normalized `localFile` equals the source path. |
| `docs/data/publications.json` | Public publication IDs and names. |

A clipping becomes a candidate only when all of these hold:

- Its rights entry exists, its status is `publishable`,
  `publishable_with_credit` or `crop_first`, and the clipping index carries the
  same status.
- At least one of its publication IDs is public. The tool drops IDs that the
  public publication records withhold.
- Exactly one source URL exists for its source path, and it is an `http` or
  `https` URL.
- The crop file exists in this checkout.

Items are sorted by ID, so the same repository state produces the same bytes.

## Manifest schema, version 1

```json
{
  "schemaVersion": 1,
  "description": "Local NJ Black Press photograph-discovery candidates. ...",
  "items": [
    {
      "id": "asbury-park-press_1893-07-22_p1_murrell-speaking",
      "image": "docs/images/evidence/asbury-park-press_1893-07-22_p1_murrell-speaking.jpg",
      "imageSha256": "<64 lowercase hexadecimal characters>",
      "sourcePath": "data/research/newspapers-com/downloads/asbury-park-press_1893-07-22_p1_murrell-speaking.jpg",
      "sourceUrl": "https://www.newspapers.com/image/436760060/",
      "citation": "Asbury Park Press, 1893-07-22, p. 1.",
      "caption": "...",
      "alt": "...",
      "publicationIds": [38],
      "width": 546,
      "height": 982,
      "rightsStatus": "publishable",
      "rightsCitation": "Asbury Park Press, 1893-07-22, p. 1.",
      "review": "unreviewed"
    }
  ]
}
```

| Field | Rule |
| --- | --- |
| `id` | Crop file name without extension. Unique. Letters, digits, `.`, `_`, `-`. |
| `image` | Safe relative path under `docs/images/evidence/`. |
| `imageSha256` | SHA-256 of the crop file's bytes when it was seeded, as 64 lowercase hexadecimal characters. Do not edit it. |
| `sourcePath` | Safe relative path under `data/research/`. Provenance only. |
| `sourceUrl` | `http` or `https` URL of the source-catalog keeper whose `localFile` is `sourcePath`. |
| `citation` | Non-empty text from the clipping index. |
| `caption`, `alt` | Text from the clipping index. Do not edit them; they must equal the current clipping. |
| `publicationIds` | Non-empty list of unique positive integers. Each is public and linked to this clipping. |
| `width`, `height` | Positive integers from the clipping index. `true` and `false` are refused. |
| `rightsStatus` | `publishable`, `publishable_with_credit` or `crop_first`. |
| `rightsCitation` | Non-empty citation and credit text from the rights manifest entry for `sourcePath`. Its wording may differ from `citation`; use it for the credit. |
| `review` | `unreviewed`, `confirmed_photo` or `not_photo`. |
| `photoBounds` | Optional. `[left, top, right, bottom]` as fractions of the crop, each from 0 to 1, with left < right and top < bottom. Allowed only with `confirmed_photo`. |
| `reviewNote` | Optional text. |

A safe relative path uses forward slashes and has no leading `/`, drive
letter, empty segment, `.` or `..`. The tool refuses unknown fields, repeated
JSON keys, `NaN` and `Infinity`, and keeps Unicode text as written.

`validate` also compares each item with the current repository. An item fails
when its crop has left the clipping index or lists a different `sourcePath`,
its clipping citation, caption, alt text, width or height changed, the crop
file's SHA-256 differs from `imageSha256`, a publication ID is no longer
public or no longer linked to this clipping, its `sourceUrl` differs from the
current source-catalog keeper, its rights status or rights citation changed,
or its crop file is missing.
`search` and `export` skip such items and list them on standard error. A
rights downgrade therefore never keeps an image in a result.

## Manual photograph review

1. Copy the seeded manifest to a new local file, for example
   `tools/photo-search/local/review.json`.
2. Open each item's `image` and decide whether the crop contains a
   photograph.
3. Set `review` to `confirmed_photo` or `not_photo`. For a photograph inside a
   larger crop, add `photoBounds`. Add a `reviewNote` if it helps the next
   reader.
4. Run `validate tools/photo-search/local/review.json`.
5. Run `search --manifest tools/photo-search/local/review.json --photos` or
   `export` with the same options.

Change only `review`, `photoBounds` and `reviewNote` by hand. Rights,
citations and publication records change in their own source files and
builders (see `CLAUDE.md`). After such a change, run `seed` to a new file.

A review describes one exact crop. When a rebuild replaces the crop at the
same path, even with the same dimensions, or changes its caption, alt text or
size, `validate` fails and `search` and `export` skip the item, so old
`photoBounds` never point at different content. Copy a review from an old
manifest to a new seed by `id` only when `imageSha256`, `citation`, `caption`,
`alt`, `width` and `height` are equal in both. Otherwise review the crop again.
The tool does not merge reviews yet.

## CSV export

The CSV has one row per selected item with these columns: `id`, `review`,
`image`, `imageSha256`, `width`, `height`, `photoBounds`, `publicationIds`,
`publicationNames`, `citation`, `caption`, `alt`, `sourceUrl`, `sourcePath`,
`rightsStatus`, `rightsCitation`, `usage`, `reviewNote`.

- `publicationIds` and `publicationNames` join values with `;`.
- `photoBounds` is a JSON array, or empty.
- `usage` restates the rights status. A `crop_first` row says to use only the
  published crop with its `rightsCitation`, because the full source page is
  not cleared.
- A cell that starts with a tab, carriage return or line feed, or whose first
  non-whitespace character is `=`, `+`, `-` or `@`, gets a leading `'`, so a
  spreadsheet shows it as text and does not run it.

The export is a list of local metadata. It is not a Press Cuttings index or
deployment.

## Relation to Press Cuttings

[Press Cuttings](https://huggingface.co/spaces/davanstrien/press-cuttings)
([README](https://huggingface.co/spaces/davanstrien/press-cuttings/blob/main/README.md))
is a public Hugging Face Space for searching photographs from historical
newspapers. It offers text search and "Find similar" visual search over image
embeddings. Its live corpus comes from European newspapers (through Europeana)
and Massachusetts newspapers, not New Jersey titles. This tool borrows only
the idea of a searchable photograph list. It is our own code and copies no
upstream code, models or data. It has no embeddings and no similarity search.

## Next pilot

1. Choose 20 to 30 permitted sources: pages whose rights status allows it, or
   approved `crop_first` crops. Record the list and its rights basis in the
   task.
2. Run a photograph detector (for example RF-DETR) on that sample outside this
   repository, and inspect every detection by hand with this manifest's review
   fields.
3. Measure usefulness: how many real photographs the detector found, how many
   it missed, how many false detections an editor had to reject, and the time
   per page.
4. Decide from those numbers whether to add detection or image embeddings in
   a later task. This scaffold adds neither.

## Tests

```bash
python3 tools/photo-search/test_photo_search.py
```

The tests build a synthetic fixture repository in a temporary folder with
`example.test` URLs and empty placeholder crop files. They cover seeding
under current rights and withheld IDs, validation failures, refused
overwrites, metadata filters, current-state checks and CSV round trips with
formula protection. `.github/workflows/photo-search.yml` runs them on GitHub
for pull requests and `master` pushes that change this folder.
