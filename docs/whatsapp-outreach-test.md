# Copy-only Telegram inquiries

Tap **ניסוח פנייה להעתקה** on a listing or use `/draft ID` while your explicitly started Telegram owner listener is running. The configured Codex CLI model produces a short Hebrew inquiry with an **העתקת הודעה** button. Paste/send it yourself. Unchanged drafts reuse the cache.

`APARTMENT_REVIEW_MODEL` and `APARTMENT_REVIEW_REASONING_EFFORT` select the model settings. Generation uses a temporary read-only session and `prompts/inquiry.schema.json`. Captured text is untrusted. No advertiser message is sent and no messaging credentials are supplied to the model.

Drafts are stored in the ignored local outreach outbox. Legacy Hermes/WhatsApp test scripts are retained but inactive; they are not required and their private sessions/source installation are not distributed. Cloning does not pair any account or start a bridge. Follow [README](../README.md) for explicit listener startup and keep credentials/runtime data outside Git.
