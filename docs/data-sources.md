# Data sources

None of these APIs are documented or guaranteed. Everything here was observed in
November 2026 and may change without notice. When a source changes, update this file and add
a regression test with a synthetic fixture.

## 1. Premier League content API (discovery)

```
GET https://api.premierleague.com/content/premierleague/text/EN/
    ?references=SDP_FOOTBALL_TEAM:<team code>&pageSize=30&page=<n>
```

- Returns both PL-written articles and **club-produced articles syndicated from official
  club sites**, so one endpoint covers all 20 clubs.
- `SDP_FOOTBALL_TEAM` uses the Opta team id, which is FPL `teams[].code` (Chelsea = 8,
  not the FPL `id` 6).
- `tagNames=<tag>` filtering also works, e.g. `franchise:injury-news`,
  `club-produced-content:chelsea`.

| Field | Meaning |
|---|---|
| `id` | Content id (stored as `Source.external_id`) |
| `date` | Publish time, ISO-8601 UTC |
| `hotlinkUrl` | Club-site URL for club-produced items; `null` for PL-native items |
| `body` | Full HTML for PL-native items; `null` for club items |
| `tags[].label` | e.g. `franchise:injury-news`, `ClubTeamNews`, `label:Club News`, `matchweek:11` |
| `references[]` | Linked teams/matches (`SDP_FOOTBALL_TEAM`, `SDP_FOOTBALL_MATCH`) |

**Quirks** (handled in `sources/premierleague.py`, covered by tests):

- `pageSize` is capped at **30**; larger values are silently ignored.
- Results are only **roughly** newest-first. Republished old articles appear mid-page, so
  out-of-window items are skipped rather than ending the scan.
- Some items have an app deep link as `hotlinkUrl` (`plapp://match/<id>`) and no `body`.
  They can't be fetched and are skipped at discovery.
- `pageInfo.numEntries` / `numPages` are always 0; don't rely on them.
- premierleague.com article pages are client-rendered. Scraping the HTML gets only the nav;
  use the API `body` instead.

## 2. Official club websites (discovery, article text, tags, shirt numbers)

Since ADR 0016 each club's own site is also a discovery source (`sources/club_sites.py`),
merged with the PL feed by normalized URL. Surveyed 2026-11-28; robots.txt allowed every
URL below:

| Club | Discovery | Notes |
|---|---|---|
| AVL, BOU, COV, EVE, FUL, HUL, IPS, NFO, SUN | `https://www.<domain>/rss.xml`, full article HTML in `<description>` | One website platform (URLs `/news/YYYY/month/DD/<slug>/`). Article pages render in the browser: the HTML has no text (`__NUXT__` shell). The text comes from a CMS API on `news.cms.admin.gc.<club>services.co.uk/v2`, whose robots.txt answers 403 (blocked by policy). The RSS feed has the newest 20 items, no paging (`?page=`, `?limit=` etc. ignored). `<category>`: `/men`, `/first-team`, `/team-news`, `/women`, `/women-news`, `/forest-women`, `/academy`, `/u21`, `/under-21s`, `/tickets`, ... (stored as `page:` tags, words: `forest women`) |
| BRE, CRY | `/rss.xml`, links + short summary (100 / 200 items) | Pages extract with trafilatura. BRE categories like `Brentford Women`, `Brentford U18s` |
| ARS | `/sitemaps/articles/1/sitemap.xml` (newest of 17 children) | `/news/<slug>-<id>` |
| CHE | `/en/sitemap.xml` (6 MB, oldest first, `<url id=…>`) | `/en/news/article/` |
| LEE | `/sitemaps/sitemap/0.xml` | `/en/news/<slug>`; skip `/en/news/tag/` |
| LIV | `/sitemap-news.xml` | |
| MCI | `/newssitemap.xml` | `/news/mens/`, `/news/womens/` |
| MUN | `/sitemaps/sitemap/0.xml` and `2.xml` (~10,000 URLs each) | `/en/news/<slug>`. Next.js + Contentful: the body is only in the RSC payload (`self.__next_f.push`), at `article.bodyCopy.json` (rich text); trafilatura read navigation and MUTV FAQ text instead (34 of 134 articles). Extracted by `sources/club_pages.py` |
| NEW | `/sitemaps/latest-news-sitemap.xml` | `/en/news/<slug>` |
| TOT | `/sitemap/news_1.xml` (newest of 60) | `/news/<id>/<slug>` |
| BHA | none | No sitemap or RSS (every path returns the app); the listing embeds Contentful JSON. PL feed only |

Sitemap `lastmod` is sometimes an update time (IPS stamps all 5,001 URLs as recent), so a
sitemap item's date comes from its page's metadata when present. Date-only values count as
the end of that day.

Article pages from the PL feed or a club sitemap are fetched and their text is extracted
generically with trafilatura. Per-club code covers two things trafilatura doesn't:
the page's editorial tags (for the men's-first-team filter) and the squad page (shirt
numbers), both described below.

| Club | Domain | robots.txt | Notes |
|---|---|---|---|
| Chelsea | chelseafc.com | `Allow: /` | trafilatura extracts cleanly. Many items are Chelsea Women, academy, ticketing or commercial (filtered at ingest). `link.chelseafc.com` redirect links duplicate canonical articles (dedup keeps the canonical URL). Editorial tags and squad page: parsed. |

**Editorial tags (chelseafc.com).** Article pages carry the club's own tags in the ad
targeting call, `googletag.pubads().setTargeting('tags', 'Men,Premier League,Xabi Alonso')`
(the same list renders as a `TagList` component). They distinguish `Men` / `Women` /
`Under-18s` / `Academy`, which PL feed tags don't. They are **incomplete**: some women's
pages are tagged with player names only, and key men's press conferences have no team tag.
So `filters.py` treats them as one signal among several, never as a whitelist. Stored on
`Source.tags` with a `page:` prefix. Other clubs' sites will need their own check.

**Squad page (shirt numbers).** `https://www.chelseafc.com/en/teams/men` embeds the squad as
JSON in the `TeamListing` component's `data-props` attribute: `players.players[]` with
`playerNumber` (string), `playerFirstName`, `playerLastName` (both may have trailing spaces),
`playerPosition` and `teams` (`mensteam`, `cobhamnextgen`, ...). Parsed in
`sources/club_squads.py`; fetched on every roster sync. Names differ from FPL's
("Joao Pedro" vs `João Pedro`, "Estevao Willian" vs FPL's full legal name), so matching is
tolerant but never guesses (`roster.match_squad_numbers`). Players on the page but not in
FPL (e.g. a fourth-choice goalkeeper) are skipped.

Add a row here when a club is onboarded, after checking its robots.txt and a sample page.

**First ingest of all clubs (2026-11-25, `--days 16`, PL feed only, before ADR 0016).**
robots.txt allowed every fetch (`PoliteClient.allowed`). Usable canonical sources per club,
and why the rest failed. Club-site discovery (above) was added for the thin clubs and the
browser-rendered platform; this table hasn't been re-measured since:

| Sources | Clubs | Cause of failures |
|---|---|---|
| 50–81 | AVL, BHA, CHE, CRY, MCI, MUN | none or isolated |
| 9–31 | ARS, BRE, LIV, TOT | BRE: 4 × 404; TOT: 429 on the first run (a re-run fetched them) |
| 0–4 | BOU, COV, EVE, FUL, HUL, IPS, LEE, NEW, NFO, SUN | trafilatura extracts no text from afcb.co.uk, evertonfc.com, fulhamfc.com and nottinghamforest.co.uk pages (41–69 failures each, likely client-side rendering; needs a per-club extractor); COV, HUL, LEE, NEW, SUN return only 8–13 feed items; IPS: 43 of 49 items excluded by the men's-first-team filter (unchecked, possibly false exclusions) |

Editorial page tags (the women's/youth filter's page signal, `filters.page_tags`) were found
only on chelseafc.com pages (59 of 72); no other club's pages carry the same ad-targeting
call, so their filtering relies on the title, the PL feed tags, RSS categories (where the
club has RSS) and the text.

## 3. FPL bootstrap-static (roster and status notes)

```
GET https://fantasy.premierleague.com/api/bootstrap-static/
```

Used for the roster, `teams[]` (`id`, `code`, `short_name`, `name`) and `elements[]` (`id`,
`team`, `web_name`, `first_name`, `second_name`), and for FPL's status notes (below). `squad_number` exists
but is `null` for every player, so shirt numbers come from club squad pages (section 2).
Stats, prices and ownership are deliberately not used.

It also carries FPL's own availability note, stored in `fpl_status` on every sync (ADR 0006):
`status` (`a` available, `d` doubtful, `i` injured, `s` suspended, `u` left the club or on
loan, `n` not eligible), `news` (e.g. "Back injury - 75% chance of playing"),
`chance_of_playing_this_round` / `_next_round` and `news_added`. Players who left or are on
loan stay in `elements[]` under their old team with `status = u`. Always shown attributed to
FPL, never as a club quote.

## 4. FPL fixtures (ingest window, last-match context)

```
GET https://fantasy.premierleague.com/api/fixtures/
```

All 380 fixtures in one response. Used only for `team_h`, `team_a` (FPL team `id`) and
`kickoff_time` (UTC; `null` for postponed fixtures), to start the ingest window at the club's
last kickoff, and once per chat to tag answer excerpts before/after that kickoff (skipped if
the call fails). `started`/`finished` can lag behind real time, so kickoff vs. now is used instead.

## Scraping policy

| Rule | Where it's enforced |
|---|---|
| Respect robots.txt (401/403 = blocked, other 4xx = allowed) | `PoliteClient.allowed` |
| At most 1 request/second per host | `PoliteClient._throttle` |
| Retry only 429/5xx/transport errors, with exponential backoff | `PoliteClient.get` |
| Identify with a descriptive User-Agent | `FPL_USER_AGENT` |
| Never refetch stored pages; cache raw HTML. Exception: excluded pages (women's, youth, promo) keep no record, so ones that need page tags or text to judge are fetched again on later runs. Ones excluded by title or feed tags are never fetched | `ingest.py`, `data/raw/` |
| Never commit scraped content; tests use synthetic fixtures | `.gitignore`, `tests/conftest.py` |
| Output short summaries with verbatim quotes and a link, never republished articles | `fpl chat` (M5 agent) |
| Personal, non-commercial use only | README |

Paywalled content (e.g. club TV subscriptions) is out of scope. Never send credentials or try
to bypass access controls.
