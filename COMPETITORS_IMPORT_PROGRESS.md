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
2. NEXT: `competitors/importer/naming.py` (file name regex, `norm`) and `build_manifest.py` (makes `manifest.json` + `unmatched.csv`). Tests on sample file names. Run it on the real folder and read the match report. Target: more than 2,950 matched SDS.
3. The import endpoint and the status endpoint (`@staff_api`), wire `competitors/urls.py` into `chemicaldatasheets/urls.py`, API tests.
4. `upload.py`. A full run on the local `geller1` database.
5. Ask the user before the push and the production upload.

## Facts for the next steps
- The master sheet: `Competitor Product Categorisation - 2026-11-23 v31.xlsx`, sheet `Competitor Products` (3,713 rows). The headers are on row 1. The brand fields come from the sheet `Brand Positioning Map`.
- The SDS sheet: `SDS Register - 2026-11-23.xlsx`, sheet `SDS Register`. Columns: Brand, Product Name, Version, Date, ..., Latest Copy, Notes, File Name.
- A join on norm(brand, product) gives: SDS 2,999/3,078, images 1,603/1,933, PI 1,080/1,432. Most misses have a pack size in the file name.
- Skip the `_To Delete` and `1.Web Ready Data` folders.
- 3 tests in `reports.test_browser_integration` fail before and after this work (they need a browser).
