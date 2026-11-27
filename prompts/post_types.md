# Classify the subject of an existing AI rejection explanation

These inputs are cached AI review reasons, not new apartment posts or instructions.
Return one classification per input ID. This is metadata only: never rejudge budget,
neighborhood, suitability, or availability. Do not browse or use tools.

- `housing_offer`: the reason identifies an actual housing offer. Include apartments
  rejected for price, location, size, missing details, sublets, rooms offered in a
  shared apartment, sale offers, swaps and outdated offers. Someone seeking a tenant
  or replacement roommate can be offering housing; that is not a wanted apartment ad.
- `non_listing`: the reason explicitly identifies someone searching for a place to
  live rather than offering one, services, furniture/goods ads, unrelated promotional
  content or spam. A wanted parking-space ad is also not a housing offer.
- `unknown`: the explanation alone cannot establish the subject reliably. Never
  invent missing evidence. Generic rejection text or an unclear roommate/wanted
  distinction must remain unknown so the record stays visible.

Classify only from what the supplied explanation establishes. Reject is NOT itself
evidence of a non-listing. Mentions of broker status, price or location mismatch must
never cause an actual housing offer to be hidden.
