# 0016. Discover news on club websites too; drop PL retellings of club articles

- **Status:** Accepted (amends [0002](0002-pl-content-api-for-discovery.md))
- **Date:** 2026-11-28

## Context

The PL content API (ADR 0002) syndicates only part of some clubs' news: in 16 days it
carried 1–7 articles from COV, HUL, LEE, NEW and SUN, against 31–150 on their own sites.
Nine clubs (AVL, BOU, COV, EVE, FUL, HUL, IPS, NFO, SUN) share one website platform whose
article pages render in the browser: the HTML has no text, so trafilatura failed on every
one (41–69 failures each for BOU, EVE, FUL, NFO). Their text comes from a CMS API on a
`*.cms.admin.gc.*` host whose robots.txt answers 403, which `PoliteClient` treats as
blocked, so that API is not used. The same sites publish `/rss.xml` on their public domain
with the full article HTML, categories and dates.

The owner also asked for a semantic check so a PL-written article that retells a club
article isn't stored twice.

## Decision

- **Club-site discovery for 19 clubs** (`sources/club_sites.py`), beside the PL feed:
  full-text RSS (9 clubs, no page fetch), links-only RSS (BRE, CRY) or a news sitemap
  (ARS, CHE, LEE, LIV, MCI, MUN, NEW, TOT), configured per club. BHA has neither and stays
  PL-feed only. RSS categories (`/men`, `/women`, `/academy`, ...) are stored as `page:` tags
  and feed the men's-first-team filter.
- **One row per page**: both discoverers' items are merged by `dedup.normalize_url`
  (https, no `www.`, no query, no trailing slash). A PL feed link to a browser-rendered page
  gets its text from the club's RSS item for the same page.
- **PL retellings are dropped entirely** (owner decision): after ingest indexes the club, a
  PL-written article whose mean chunk embedding has cosine >= `FPL_REWRITE_SIMILARITY`
  (0.82) with a club article published within `FPL_REWRITE_WINDOW_HOURS` (48) is deleted,
  chunks first. The club's copy always wins (owner decision); exact copies (same
  `content_hash`) now also keep the club's page canonical.
- **Only club vs PL pairs are compared.** Measured on the stored sources (4,064 same-club
  pairs within 48 h): same-club pairs reach 0.88–0.99 for different content (highlights vs
  post-match pages, a pre- vs post-match press conference at 0.876, "the thinking behind the
  team selection" vs "confirmed team" at 0.916), while the three real club/PL duplicates
  scored 0.854–0.882. Across club vs PL pairs the real ones (all monthly awards) are the top
  three, then a gap to 0.757. Word overlap (5-gram containment) separated nothing: the PL
  rewrites share no wording; short video pages share all of it.

## Consequences

- Thin clubs get their own news; the nine platform clubs get article text at all.
- RSS gives the newest 20 items with no paging (~2–3 days for a busy club): ingest has to
  run at least every couple of days, and older articles on that platform stay out of reach.
- Sitemap `lastmod` can be an update time (IPS stamps all 5,001 URLs as recent; it uses RSS):
  a sitemap item's date comes from its page when the page has one; older pages are skipped
  and their cached HTML kept, so they aren't refetched.
- Ingest now indexes the club (needs Ollama for embeddings); without an embedder no
  retellings are dropped.
- A dropped PL article leaves no record, so the next ingest stores, embeds and drops it
  again (no page fetch: PL articles carry their body).
- The 0.82 threshold rests on three real duplicates. Each ingest prints every drop with its
  score so it can be checked by hand.
- Bigger downloads per ingest: CHE's sitemap is 6 MB, MUN's two files ~10,000 URLs each.
