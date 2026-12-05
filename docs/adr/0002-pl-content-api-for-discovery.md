# 0002. PL content API for discovery instead of per-club scrapers

- **Status:** Accepted, amended by [0016](0016-club-site-discovery-and-pl-rewrite-dedup.md) (club sites too)
- **Date:** 2026-11-19

## Context

The original plan was one adapter per club, each discovering articles from that club's
sitemap or news page. Club sites differ in structure, and Chelsea's sitemap alone is about
6 MB, with 34k URLs and unreliable `lastmod` dates.

Investigation showed that the Premier League content API lists each club's articles,
including club-produced ones syndicated from the official club site. It can be filtered by
team (`references=SDP_FOOTBALL_TEAM:<opta code>`), and items carry useful tags such as
`franchise:injury-news`. For Chelsea it covered 82 of the 93 sitemap news URLs over the same
7 days, including training galleries.

## Decision

Use the PL content API as the single discovery source for all clubs. Fetch article text from
the club page the feed links to (`hotlinkUrl`), or use the feed's `body` for PL-native items.
Add per-club code only where generic extraction (trafilatura) fails.

## Consequences

- Onboarding a club needs no new code, only a check of its robots.txt and a sample page.
- One undocumented API is a single point of failure. Quirks are documented in
  [data-sources.md](../data-sources.md) and covered by tests.
- Club articles the PL feed doesn't syndicate (about 10% for Chelsea) are missed. If
  that matters, add a club sitemap adapter as a secondary source and deduplicate by URL.
