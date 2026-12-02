# Reference data

## india_pincodes.csv.gz

One row per Indian pincode (19,297 rows, all 36 states and union territories):
`pincode, area, localities, district, state, latitude, longitude, approximate`.

**Source and licence.** Built by `scripts/build_pincodes.py` from the
*All India Pincode Directory*, Department of Posts, Ministry of Communications,
Government of India, published on the Open Government Data Platform India
(https://www.data.gov.in/catalog/all-india-pincode-directory) under the
**Government Open Data License – India (GODL-India)**
(https://www.data.gov.in/government-open-data-license-india). The copy used was
the republication at https://github.com/dropdevrahul/pincodes-india
(`pincode.csv`, fetched 2026-12-02), which keeps the official columns unchanged.

**What we changed.** One row per pincode instead of per post office; office
names cleaned ("Indiranagar S.O (Bengaluru)" → "Indiranagar"); Army Postal
Service codes (9xxxxx) dropped; coordinates combined robustly (median, outliers
dropped, placeholders marked `approximate`); a few dozen localities where
QuickServe has demo stores given hand-checked coordinates. These are our
adaptations, not the Department of Posts' data.
