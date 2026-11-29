# Competitor products import: progress

Plan: `/Users/rimu/.claude/plans/joyful-cuddling-dream.md`
Data folder: `~/Documents/GitHub/geller-files-competitor-data/Competitors`

## Decisions
- Separate app `competitors`. The competitor rows are not in `chemsapp.Product`.
- The files go to the Railway volume through a staff-only import API. A local script uploads them.
- Import the latest SDS copy only (`Latest Copy = Yes` in the SDS Register).
- Staff only. `slug` fields exist for public pages later.
- Skip the rows where `Column1` starts with "Delete". Import "Outside Geller core market" rows with `status=outside_core`.

## Steps
1. DONE: app, models (`CompetitorBrand`, `CompetitorProduct`, `CompetitorDocument`), migration `0001_initial`, admin, 5 model tests.
   - `CompetitorProduct.image_file_name` keeps the original image name, so the importer can skip uploads.
   - `CompetitorDocument` is unique on (`product`, `file_name`).
   - Not pushed. The URLs are not wired yet (step 3).
2. DONE: `competitors/importer/naming.py` (`parse_file_name`, `norm`, `strip_size`, `kind_for`) and `build_manifest.py`. 13 new tests (18 in the app).
   - Run: `.venv/bin/python -m competitors.importer.build_manifest --source ~/Documents/GitHub/geller-files-competitor-data/Competitors`
   - Output goes to `competitors/importer/out/` (git-ignored): `manifest.json`, `unmatched.csv`, `report.json`.
   - Result: 3,486 products (376 outside core, 227 "Delete" rows skipped), 184 brands. 2,995 SDS files matched. 2,900 products have an SDS, 2,093 an image, 1,450 a PI.
   - Against the sheet `SDS = Y` column: 2,835 of 2,893 rows get an SDS. The 58 misses have a different register name ("Hyposal" against "Hyposal Bleach Sanitiser"). They are not guessed.
   - The 744 unmatched SDS are mostly products that are not in the master sheet (pest control, auto, removed duplicates, old lines). This is correct.
   - The "Info Sheets" folder imports as kind `pi`. The "Other" folder (brochures) is skipped.
   - 6 sheet rows have a duplicate (brand, name). The upsert on (brand, name) merges them. The list is in `report.json` > `duplicate_names`.
3. DONE: `competitors/views.py` and `competitors/urls.py`, wired at `/competitors/` in `chemicaldatasheets/urls.py`. 6 API tests (24 in the app, all pass).
   - `POST /competitors/api/import/` (`@staff_api`, token or session). Multipart: `data` = JSON of one manifest entry, files `image`, `sds`, `pi_0..n` (same order as `data['pi']`).
   - The response has `files`: each key is `written`, `skipped` (the file is on the row already) or `missing` (no row and no file sent).
   - The image name on the server is `os.path.basename(data['image'])`. The view calls `downscale_image` on the saved image.
   - `resolve_geller` matches `geller_match_text` and `geller_step_up_text` to `Product.name` (iexact, then `norm`, then `norm` without the brand prefix).
   - `GET /competitors/api/import/status/` gives `counts`, plus `documents` and `images` as lists of keys `"brand|product name|file_name"`.
4. DONE: `competitors/importer/upload.py` and 8 script tests (32 in the app, all pass).
   - Run: `COMPETITORS_USERNAME=... COMPETITORS_PASSWORD=... .venv/bin/python -m competitors.importer.upload --base-url URL [--brand X] [--limit N]`
   - The log is `competitors/importer/out/upload_log.csv` (the script appends to it).
   - Local full run on `geller1`: 184 brands, 3,486 products, 2,900 SDS, 1,705 PI, 2,093 images. 0 failed. Time 2 min 10 s.
   - The second full run wrote 0 files (6,698 skipped).
   - Full suite: 589 tests, only the 3 known browser errors.
   - The admin list, the admin change page and one PDF URL give HTTP 200.
   - `geller_match` resolved for 1,287 of 2,777 rows on the local DB. Production product names can give a different number.
5. DONE: steps 1-4 are committed (4 commits, last `fb45dea`). NOT pushed.
   - NEXT: ask the user before the push. A push is a production deploy, and it runs `migrate`.
6. DONE (2026-11-29): pushed and deployed. `migrate` made the tables.
   - Test with `--brand "Advance Clean"`: 69 products, 203 files, 0 failed. The PDF and image URLs give HTTP 200.
   - Full run: 6,495 written, 203 skipped, 0 failed. Server: 184 brands, 3,486 products, 2,900 SDS, 1,705 PI, 2,093 images. This is the same as the local run.
   - The production log is `competitors/importer/out/upload_log_prod.csv`.
   - Login: `adminrimu`, password without the `!` at the end.
   - Django changes spaces in file names to underscores (`/media/competitors/docs/Advance_Clean_-_SDS_-_...pdf`).
8. DONE (not pushed): the admin app screen `/competitors`.
   - Django: `competitors/staff_api_views.py` (commit `ffdecc4`). 14 API tests. `GET/POST /competitors/api/products/`, `GET/PATCH/POST/DELETE .../products/<id>/`, `POST .../products/<id>/documents/`, `PATCH/POST/DELETE .../documents/<id>/`, `GET .../documents/<id>/download/`, `GET .../options/`, `PATCH .../brands/<id>/`.
   - Admin app: `src/features/competitors/` (commit `4ad5f9c`). Table and image grid, 9 filters, pager, panel with Overview, Edit, Image & documents, Brand tabs. Up and down keys move through the list.
   - The filter "Name not found in Geller" (`match=unresolved`) shows the unresolved `geller_match` rows. Staff can set the match on the Edit tab.
   - NEXT: push Django first, then the admin app. Ask the user before each push.
7. LATER: look at the unresolved `geller_match` rows on production. Do not run a Django shell on production for this. Use the admin list or a new staff API.

## Facts for the next steps
- The master sheet: `Competitor Product Categorisation - 2026-11-23 v31.xlsx`, sheet `Competitor Products` (3,713 rows). The headers are on row 1. The brand fields come from the sheet `Brand Positioning Map`.
- The SDS sheet: `SDS Register - 2026-11-23.xlsx`, sheet `SDS Register`. Columns: Brand, Product Name, Version, Date, ..., Latest Copy, Notes, File Name.
- A join on norm(brand, product) gives: SDS 2,999/3,078, images 1,603/1,933, PI 1,080/1,432. Most misses have a pack size in the file name.
- Skip the `_To Delete` and `1.Web Ready Data` folders.
- 3 tests in `reports.test_browser_integration` fail before and after this work (they need a browser).
