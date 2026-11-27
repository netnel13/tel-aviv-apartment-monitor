# User-facing output language

Write all user-facing free-text output in natural, concise Hebrew, regardless of the post's language: {{USER_TEXT_FIELDS}}. Translate or transliterate stated place/street names into Hebrew without inventing an address. Preserve all numeric prices, room counts, dates, billing periods, negation, uncertainty, and broker status. For immediate/flexible entry use מיידית / גמישה. Keep an omitted year explicitly uncertain in Hebrew.

JSON keys, IDs, nulls, numbers, booleans, and schema enum values (all categorical values and tags) MUST remain exactly as defined by the schema. Never translate an enum or add fields. Do not translate or rewrite the input post. Language affects presentation only, never suitability, facts, or the renter's preferences. This applies equally to screening, detailed reviews, and reassessment of cached facts.
