# Data

Both files are **unmodified copies** of the public WFP data, supplied for CS2030. Do not edit them: the importer verifies their SHA-256 checksums
(`checksums.sha256`) and refuses a changed file, so that everybody obtains the same results.

| File | Rows | Content | SHA-256 |
|---|---|---|---|
| `wfp_food_prices_eth.csv` | 66,125 | food prices in Ethiopian markets, January 2000 to September 2026 | `22df31f0f8feeb960baff7aa8addb97c349fe20568f997e12ae660780ae4fc5f` |
| `wfp_markets_eth.csv` | 327 | market directory (id, name, administrative area, coordinates) | `29fa06eb154939881f9e84990fbad54b15bebd75b55b36c62bcb68393e39880e` |
| `Data_Source.txt` | - | provenance and license notes supplied with the files | - |
| `checksums.sha256` | - | the two checksums above in `sha256sum` format | - |

## Attribution

Data: **World Food Programme (WFP)**, "Ethiopia - Food Prices", published through the Humanitarian Data Exchange (HDX):
https://data.humdata.org/dataset/wfp-food-prices-for-ethiopia

License: **Creative Commons Attribution 3.0 IGO (CC BY 3.0 IGO)**, https://creativecommons.org/licenses/by/3.0/igo/legalcode

When the data or results derived from it are shared, credit WFP, link the catalogue and the license, and say what was changed. In this project the
CSV files are not changed. The database adds only provenance columns (`batch_id`, `source_row`) and review data.

To verify the files: `cd data && sha256sum -c checksums.sha256`

The linked online resources may change when WFP updates the dataset; use these copies to reproduce the course results.
See `docs/dataset_investigation.md` for what was found in the files.
