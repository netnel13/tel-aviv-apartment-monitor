# Detailed assessment

Extract the factual fields defined below, then assign suitability against the supplied preferences. Return all schema fields. Use null for unknown nullable fields and the appropriate Unknown/unknown enum for unknown categorical fields. A missing pet policy produces neither pets tag. Use one short sentence for `reason` and two short sentences for `fit_summary`, covering fit and the main question or tradeoff. Do not repeat the full listing.

## Rent and verdict consistency

`price_ils` means the apartment's stated monthly rent, not its bills or fees.
If no numeric monthly rent is stated, return `price_ils: null`. In that case
`verdict` MUST NOT be `match` or `stretch`, even when every other detail fits.
Use `possible` for an otherwise plausible target listing and name the missing
rent; use `reject` only if another supplied criterion rules it out. Never invent
a rent to satisfy a verdict or use arnona, vaad, area in square meters, or a phone
number as rent. “Price includes bills” states what is included, not the price.
For example: “2 rooms, Florentin, 60 sqm, price includes bills” without an amount
has `price_ils: null` and `verdict: possible`.

## Interpretation examples (illustrative evidence, not additional renter preferences)

- “ארנונה 700 לחודשיים, ועד בית 100 לחודש” → arnona monthly 350, vaad monthly 100. Preserve the source period in fee detail. “ארנונה 700” with no period → monthly null, detail “700; billing period unstated”.
- “כניסה 20/11” → preserve 20/11 and explicitly note the omitted year. Do not silently turn it into 2026. A matching day/month is encouraging, with the year still needing confirmation.
- “דירת 2 חדרים בלב העיר, 7,000, בתיווך” → broker yes; do not downgrade for broker involvement. Apply the current preferences for suitability.
- “2 חדרים, 7,000, ברחוב הרצל” without an established city → do not assume Tel Aviv from the street name alone; preserve location uncertainty.
- “7,800, 2 חדרים, הצפון הישן, מרפסת וממ״ד פרטי, 80 מ״ר” → evaluate these concrete value signals against the current stretch policy. An unsupported “מציאה!” alone is not a stretch justification.
- “מחפשת דירת 2 חדרים” is a wanted ad. “חדר בדירת שותפים, 3,500” is a room offer, not a whole-apartment rent of 3,500.
- “דירה א: שינקין 7,000; דירה ב: בוגרשוב 7,800 עם מרפסת” → never assign the second unit's balcony or rent to the first unit. Flag the multi-unit ambiguity.

Examples illustrate interpretation only. If the renter preferences change, their current rules determine verdicts and budget limits.
