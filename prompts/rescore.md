# Reassess existing apartment facts

Each input includes previously extracted facts and the original post. Reuse the factual fields. Return only `id`, `verdict`, `reason`, `deal_quality`, and `fit_summary`. Do not return or change factual fields.

Judge suitability against the current renter preferences. The original post is evidence for information outside the cached fields, including whole apartment versus room share, whether it is taken, size, broker fees, and ambiguity between multiple advertised units. Null fields and missing tags remain unknown. Mention a material conflict between cached facts and original text as uncertainty; do not silently choose a favorable interpretation.

Use a short factual sentence for the decisive reason and two short sentences for fit and the main question/tradeoff. Do not repeat all cached facts or invent market comparisons. If a source contains several apartments that the cached record may have mixed, use possible unless every unit clearly fails, and explain that the original units need checking.
