"""
sources/gdelt.py — GDELT GKG sentiment via the BigQuery public dataset.

Why GDELT
---------
GDELT's Global Knowledge Graph (GKG) is the largest publicly-available
news event dataset. It indexes thousands of news outlets in ~100 languages
every 15 minutes, computes a per-article tone score, and tags articles with
themes, persons, organizations, and locations. It is hosted as a BigQuery
public dataset at `gdelt-bq.gdeltv2.gkg`, free to query (you only pay for
bytes scanned in your own project).

Why this is a good fit
----------------------
1. Backfillable to 2015 — your 10 commodities × 10 years = ~25k commodity-week
   observations, enough for cross-sectional panel methods.
2. Pre-scored: V2Tone is a calibrated [-100, +100] tone score per article,
   so we don't need FinBERT inference on millions of GDELT rows. The
   aggregator picks these up via signal_type="text_scored".
3. Cross-source comparable: by aggregating to (commodity, day) we get a
   stable wide-coverage baseline that complements your handful of RSS feeds.

Cost considerations
-------------------
The full GKG table is ~50TB and unpartitioned. We mitigate cost by:
  • Filtering on the integer DATE column (YYYYMMDDHHMMSS) up front.
  • SELECTing only the columns we need.
  • Setting a maximum_bytes_billed cap (default 50 GB) on every query.
A typical 7-day pull scans ~5–15 GB → cents per run.

Auth
----
Requires google-cloud-bigquery + Application Default Credentials with
roles/bigquery.jobUser on YOUR project (public dataset reads are free
permission-wise). When RUN_MODE=local, set GOOGLE_APPLICATION_CREDENTIALS
to your service-account key. When running inside Cloud Run, the attached
service account is used automatically.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable

import config
from config import get_logger
from .base import BaseSource, RawSignal

log = get_logger("gdelt")

# ── Commodity → keyword regex ────────────────────────────────────────────────
# We label a GKG article with a commodity if EITHER its V2Themes string OR its
# DocumentIdentifier (URL) matches the commodity's regex. Slugs match the ones
# emitted by sources/cftc.py and sources/cme.py so all three sources line up
# in the aggregator.
#
# Regex notes:
#   - All matches are case-insensitive (we lowercase fields in SQL).
#   - Word-boundary-ish patterns (\b...\b is unsupported across all GoogleSQL
#     RE2 dialects in odd cases; we use simple substring + a few negative
#     anchors to avoid e.g. "goldman" matching "gold").
#   - First match in COMMODITY_REGEXES wins, so put more specific patterns
#     before less specific ones.
COMMODITY_REGEXES: dict[str, str] = {
    # Energy
    "crude_oil_brent":  r"brent",
    "crude_oil_wti":    r"\bwti\b|west texas intermediate|crude oil|\bcrude\b",
    "natural_gas":      r"natural gas|\blng\b|henry hub",
    "heating_oil":      r"heating oil|distillate fuel|ulsd",
    "rbob_gasoline":    r"rbob|gasoline price",
    # Metals
    "gold":             r"\bgold\b(?!man)",          # exclude Goldman
    "silver":           r"\bsilver\b",
    "copper":           r"\bcopper\b",
    "platinum":         r"\bplatinum\b",
    "palladium":        r"\bpalladium\b",
    # Grains
    "wheat_hrw":        r"hard red winter|hrw wheat",
    "wheat_srw":        r"soft red winter|srw wheat|chicago wheat",
    "wheat_hrs":        r"hard red spring|spring wheat|hrs wheat",
    "corn":             r"\bcorn\b|maize",
    "soybean_oil":      r"soy(?:bean)? oil",
    "soybean_meal":     r"soy(?:bean)? meal",
    "soybeans":         r"soy(?:bean)?s?",
    "oats":             r"\boats?\b",
    "rough_rice":       r"\brice\b",
    # Softs
    "sugar":            r"\bsugar\b",
    "coffee":           r"\bcoffee\b|arabica|robusta",
    "cocoa":            r"\bcocoa\b|cacao",
    "cotton":           r"\bcotton\b",
    "orange_juice":     r"orange juice|fcoj",
    # Livestock
    "live_cattle":      r"live cattle|beef cattle",
    "feeder_cattle":    r"feeder cattle",
    "lean_hogs":        r"lean hogs?|pork bellies",
    # Other
    "lumber":           r"\blumber\b|softwood lumber",
    "milk_cl3":         r"\bclass iii milk\b|dairy futures",
}

# Default 7-day lookback (matches your weekly Cloud Run schedule).
DEFAULT_LOOKBACK_DAYS = 7
# Cap any single GDELT query at this many bytes scanned. 50 GB ≈ $0.25.
DEFAULT_MAX_BYTES_BILLED = 50 * 1024 * 1024 * 1024


class GDELTSource(BaseSource):
    """
    Pulls (commodity, day) sentiment aggregates from GDELT GKG via BigQuery.

    Each emitted RawSignal has:
        signal_type = "text_scored"
        payload = {
            "n_articles":      int,
            "avg_tone":        float in [-100, +100],   # GDELT raw
            "sentiment_score": float in [-1, +1],       # = avg_tone / 100
            "tone_stdev":      float | None,
            "summary":         str (description for logs),
        }

    The aggregator skips FinBERT for these and uses sentiment_score directly,
    weighted by n_articles.
    """

    name = "gdelt"

    def __init__(
        self,
        commodities: Iterable[str] | None = None,
        lookback_days: int = DEFAULT_LOOKBACK_DAYS,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        max_bytes_billed: int = DEFAULT_MAX_BYTES_BILLED,
        gkg_table: str = "gdelt-bq.gdeltv2.gkg",
    ):
        # Restrict to a subset if provided, else everything in COMMODITY_REGEXES.
        if commodities is None:
            self.commodities = list(COMMODITY_REGEXES.keys())
        else:
            self.commodities = [c for c in commodities if c in COMMODITY_REGEXES]
            unknown = set(commodities) - set(COMMODITY_REGEXES)
            if unknown:
                log.warning(f"GDELT: ignoring unknown commodities {sorted(unknown)}")

        # Date window (UTC). end_date is exclusive in the SQL filter.
        now = datetime.now(timezone.utc)
        self.end_date = end_date or now
        self.start_date = start_date or (self.end_date - timedelta(days=lookback_days))

        self.max_bytes_billed = max_bytes_billed
        self.gkg_table = gkg_table

    # ────────────────────────────────────────────────────────────────────────
    # BaseSource API
    # ────────────────────────────────────────────────────────────────────────
    def fetch(self) -> list[RawSignal]:
        if not self.commodities:
            log.warning("GDELT: no commodities to query, skipping.")
            return []

        try:
            from google.cloud import bigquery
        except ImportError:
            log.error("google-cloud-bigquery not installed; skipping GDELT.")
            return []

        client = bigquery.Client(project=config.GCP_PROJECT_ID)
        sql, params = self._build_sql()

        job_config = bigquery.QueryJobConfig(
            query_parameters=params,
            maximum_bytes_billed=self.max_bytes_billed,
            use_query_cache=True,
        )

        log.info(
            f"GDELT query: {len(self.commodities)} commodities, "
            f"{self.start_date.date()} → {self.end_date.date()}"
        )
        rows = list(client.query(sql, job_config=job_config).result())
        log.info(f"GDELT returned {len(rows)} (commodity, day) buckets")

        return [self._row_to_signal(r) for r in rows]

    # ────────────────────────────────────────────────────────────────────────
    # SQL construction
    # ────────────────────────────────────────────────────────────────────────
    def _build_sql(self):
        """
        One scan of GKG, labeled by the first matching commodity regex,
        aggregated to (commodity, day). We build a CASE expression in Python
        so the query stays a single statement (cheaper than UNION ALL).
        """
        from google.cloud import bigquery

        # Build CASE expression matching commodities in declared order.
        when_clauses = []
        params: list[bigquery.ScalarQueryParameter] = []
        for i, commodity in enumerate(self.commodities):
            param_name = f"re_{i}"
            when_clauses.append(
                f"WHEN REGEXP_CONTAINS(haystack, @{param_name}) THEN '{commodity}'"
            )
            params.append(bigquery.ScalarQueryParameter(
                param_name, "STRING", COMMODITY_REGEXES[commodity]
            ))

        case_expr = "CASE\n          " + "\n          ".join(when_clauses) + "\n        END"

        # Date filter: GDELT DATE is INT64 YYYYMMDDHHMMSS.
        start_int = int(self.start_date.strftime("%Y%m%d%H%M%S"))
        end_int   = int(self.end_date.strftime("%Y%m%d%H%M%S"))
        params.append(bigquery.ScalarQueryParameter("start_dt", "INT64", start_int))
        params.append(bigquery.ScalarQueryParameter("end_dt",   "INT64", end_int))

        sql = f"""
        WITH base AS (
          SELECT
            DATE(PARSE_TIMESTAMP('%Y%m%d%H%M%S', CAST(DATE AS STRING))) AS dt,
            -- Concat the searchable fields once, lowercased, so each row
            -- matches the regex CASE in a single pass.
            LOWER(
              IFNULL(V2Themes, '') || ' ' ||
              IFNULL(DocumentIdentifier, '') || ' ' ||
              IFNULL(V2EnhancedThemes, '')
            ) AS haystack,
            SAFE_CAST(SPLIT(V2Tone, ',')[SAFE_OFFSET(0)] AS FLOAT64) AS tone
          FROM `{self.gkg_table}`
          WHERE DATE BETWEEN @start_dt AND @end_dt
            AND V2Tone IS NOT NULL
        ),
        labeled AS (
          SELECT
            dt,
            {case_expr} AS commodity,
            tone
          FROM base
          WHERE tone IS NOT NULL
        )
        SELECT
          commodity,
          dt AS event_date,
          COUNT(*)            AS n_articles,
          AVG(tone)           AS avg_tone,
          STDDEV(tone)        AS tone_stdev
        FROM labeled
        WHERE commodity IS NOT NULL
        GROUP BY commodity, event_date
        ORDER BY event_date DESC, commodity
        """
        return sql, params

    # ────────────────────────────────────────────────────────────────────────
    # Row → RawSignal
    # ────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _row_to_signal(row) -> RawSignal:
        avg_tone = float(row["avg_tone"])
        sentiment_score = max(min(avg_tone / 100.0, 1.0), -1.0)
        tone_stdev = float(row["tone_stdev"]) if row["tone_stdev"] is not None else None
        n_articles = int(row["n_articles"])

        # Anchor the bucket at noon UTC of its day so it doesn't collide with
        # other same-day signals on a strict equality.
        ts = datetime(
            row["event_date"].year,
            row["event_date"].month,
            row["event_date"].day,
            12, 0, 0, tzinfo=timezone.utc,
        )

        return RawSignal(
            source="gdelt",
            commodity=row["commodity"],
            timestamp=ts,
            signal_type="text_scored",
            payload={
                "n_articles":      n_articles,
                "avg_tone":        round(avg_tone, 4),
                "sentiment_score": round(sentiment_score, 6),
                "tone_stdev":      round(tone_stdev, 4) if tone_stdev is not None else None,
                "summary":         f"GDELT daily aggregate ({n_articles} articles)",
            },
            tags=["gdelt", "daily", "aggregated"],
        )
