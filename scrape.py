"""
JobSpy Indeed scraper — keyword in title/description, US locations from SQLite.

Usage:
    python scrape.py
    python app.py          # local UI
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from jobspy import scrape_jobs

from db import (
    DB_PATH,
    JOB_TYPES,
    annualize,
    finish_run,
    get_enabled_locations,
    infer_remote,
    init_db,
    local_user_id,
    start_run,
    upsert_jobs,
)
from textutil import (
    STANCE_RANK,
    clean_description,
    has_all_phrases,
    has_any_phrase,
    keyword_pattern,
    mention_stance,
    parse_phrases,
    scan_search_terms,
    should_exclude,
)
from us_cities import search_places
from years import parse_years, years_qualify


def _tag_indeed_pay() -> bool:
    """Make JobSpy say whether Indeed's pay is the employer's range or its own estimate.

    JobSpy's Indeed scraper quietly falls back to Indeed's estimate when the employer
    posted no pay, then labels every row "direct_data". We wrap its pay helper so the
    row says "employer" or "estimate" instead. Returns False (and leaves JobSpy alone)
    if the library's internals are not what this expects.
    """
    import importlib

    try:
        indeed = importlib.import_module("jobspy.indeed")
        original = indeed.get_compensation
        from jobspy.model import Compensation
        from jobspy.model import JobPost

        if "salary_source" not in JobPost.model_fields:
            return False
    except (ImportError, AttributeError):
        return False
    if getattr(original, "_tags_pay_source", False):
        return True

    class TaggedCompensation(Compensation):
        salary_source: str | None = None

    def get_compensation(compensation):  # noqa: ANN001
        base = original(compensation)
        if base.min_amount is None and base.max_amount is None:
            return base
        posted = getattr(compensation, "baseSalary", None)
        return TaggedCompensation(
            **base.model_dump(),
            salary_source="employer" if posted else "estimate",
        )

    get_compensation._tags_pay_source = True  # type: ignore[attr-defined]
    indeed.get_compensation = get_compensation
    return True


PAY_TAGGING = _tag_indeed_pay()


def _install_indeed_date_end() -> None:
    """Teach JobSpy a date-range end, so a capped search can be split by age.

    The start bound is JobSpy's hours_old ("posted within N hours"). The end
    bound lives in _INDEED_END_HOURS for the duration of one scrape_jobs call.
    """
    import importlib

    try:
        indeed = importlib.import_module("jobspy.indeed")
    except ImportError:
        return
    original = indeed.Indeed._build_filters
    if getattr(original, "_honors_end_hours", False):
        return

    def _build_filters(self):  # noqa: ANN001
        text = original(self)
        end = _INDEED_END_HOURS
        start = getattr(self.scraper_input, "hours_old", None)
        if not end or not start:
            return text
        needle = f'start: "{start}h"'
        if needle not in text:
            return text
        return text.replace(needle, f'{needle}, end: "{int(end)}h"', 1)

    _build_filters._honors_end_hours = True  # type: ignore[attr-defined]
    indeed.Indeed._build_filters = _build_filters


_install_indeed_date_end()

SITES = ["indeed"]
# Indeed stops paging a search at 1,000 jobs. A bigger results_wanted does not
# return the rest, so a search that lists more has to be split into date ranges.
RESULTS_WANTED = 1000
# A search Indeed claims is larger than this comes back short: the cursor stops
# before the jobs run out, and the published total counts postings that search
# never returns. Slices under this size are what one search actually finishes.
INDEED_SPLIT_AT = 900
# A posting older than this is outside the window Indeed still counts.
MAX_INDEED_AGE_HOURS = 24 * 365 * 2
REQUEST_DELAY = 0.8

# Set only while a scrape_jobs call should exclude postings newer than this
# many hours. JobSpy can ask for "newer than N hours" but not "older than M".
_INDEED_END_HOURS: int | None = None
_INDEED_FETCH_LOCK = threading.Lock()

ProgressFn = Callable[[str], None]


@dataclass
class SearchFilters:
    keyword: str
    remote_only: bool = False
    min_salary: float | None = None
    posted_within_days: int | None = None
    exclude_keywords: list[str] = field(default_factory=list)
    title_include: list[str] = field(default_factory=list)
    title_exclude: list[str] = field(default_factory=list)
    job_type: str | None = None
    # "I have N years": drop jobs whose required minimum is above N. Jobs with no
    # stated number, or only a preferred one, are kept.
    my_years: float | None = None
    # any = mention in title or description; title = title only;
    # preferred / required = posting treats the keyword as at least that strong.
    kw_match: str = "any"
    fetch_description: bool = False
    # indeed = city search. spacex, amazon, ibm, and the company boards are careers pages.
    source: str = "indeed"
    board_programs: list[str] = field(default_factory=list)
    board_locations: list[str] = field(default_factory=list)
    board_disciplines: list[str] = field(default_factory=list)
    board_url: str = ""
    # Amazon Jobs board. Categories, teams, and schedules are that page's filters.
    board_categories: list[str] = field(default_factory=list)
    board_teams: list[str] = field(default_factory=list)
    board_schedules: list[str] = field(default_factory=list)
    board_loc_query: str = ""
    board_intern: bool = False
    board_seasonal: bool = False
    # IBM careers search. Countries, experience levels, and work arrangement.
    board_countries: list[str] = field(default_factory=list)
    board_levels: list[str] = field(default_factory=list)
    board_modes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def haystack(rec: dict[str, Any]) -> str:
    title = rec.get("title") or ""
    desc = rec.get("description") or ""
    return f"{title}\n{desc}"


def text_matches(text: Any, pattern: re.Pattern[str]) -> bool:
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return False
    return bool(pattern.search(str(text)))


def looks_us(location: Any) -> bool:
    if location is None or (isinstance(location, float) and pd.isna(location)):
        return True
    loc = str(location).strip()
    if not loc:
        return True
    if re.search(
        r"\b(Canada|UK|United Kingdom|India|Germany|Australia|Mexico|"
        r"Philippines|Poland|Brazil|France|Spain|Italy|Netherlands)\b",
        loc,
        re.IGNORECASE,
    ):
        return False
    return True


def job_key(row: dict[str, Any]) -> str:
    url = str(row.get("job_url") or row.get("job_url_direct") or "").strip().lower()
    if url:
        return url
    title = str(row.get("title") or "").strip().lower()
    company = str(row.get("company") or "").strip().lower()
    location = str(row.get("location") or "").strip().lower()
    return f"{title}|{company}|{location}"


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"y", "yes", "true", "1"}


def ask_filters() -> SearchFilters:
    print("\nIndeed US job search")
    print("Only jobs that pass these filters are saved and shown in the UI.")
    print('Keyword examples: Network+   CCNA   AWS   Security+\n')
    while True:
        keyword = input("Filter keyword: ").strip()
        if keyword:
            break
        print("Please enter a non-empty keyword.")

    remote_raw = input("Remote only? [y/N]: ").strip()
    remote_only = _parse_bool(remote_raw) if remote_raw else False

    min_salary = None
    salary_raw = input("Minimum annual salary USD (blank = any): ").strip().replace(",", "")
    if salary_raw:
        try:
            min_salary = float(salary_raw)
        except ValueError:
            print("  (ignored invalid salary)")

    posted_within_days = None
    days_raw = input("Posted within N days (blank = any): ").strip()
    if days_raw:
        try:
            posted_within_days = int(days_raw)
        except ValueError:
            print("  (ignored invalid days)")

    my_years = None
    years_raw = input(
        "Years of experience you have (blank = any)\n"
        "  hides jobs that require more; jobs with no stated number stay: "
    ).strip()
    if years_raw:
        try:
            my_years = float(years_raw)
        except ValueError:
            print("  (ignored invalid years)")

    exclude_raw = input(
        "Exclude phrases, comma-separated (blank = none)\n"
        "  e.g. secret clearance, senior, relocation\n"
        "  (ignores 'no clearance required' style phrasing): "
    ).strip()
    exclude_keywords = parse_phrases(exclude_raw)

    title_include = parse_phrases(
        input("Title must include (comma-separated, every word, any order; blank = any): ").strip()
    )
    title_exclude = parse_phrases(
        input("Title exclude (comma-separated, blank = none): ").strip()
    )

    print(f"Job types: {', '.join(JOB_TYPES)}")
    job_type_raw = input("Job type (blank = any): ").strip().lower()
    job_type = job_type_raw if job_type_raw in JOB_TYPES else None
    if job_type_raw and job_type is None:
        print("  (unknown type ignored)")

    return SearchFilters(
        keyword=keyword,
        remote_only=remote_only,
        min_salary=min_salary,
        posted_within_days=posted_within_days,
        exclude_keywords=exclude_keywords,
        title_include=title_include,
        title_exclude=title_exclude,
        job_type=job_type,
        my_years=my_years,
    )


def _posted_date(posted: Any):
    if posted is None or (isinstance(posted, float) and pd.isna(posted)):
        return None
    try:
        if hasattr(posted, "to_pydatetime"):
            return posted.to_pydatetime().date()
        if isinstance(posted, datetime):
            return posted.date()
        return datetime.fromisoformat(str(posted)[:10]).date()
    except (TypeError, ValueError):
        return None


def passes_post_filters(rec: dict[str, Any], filters: SearchFilters) -> bool:
    if filters.remote_only:
        if not infer_remote(
            rec.get("is_remote"), rec.get("location"), rec.get("title"), rec.get("description")
        ):
            return False

    if filters.job_type:
        jt = str(rec.get("job_type") or "").lower()
        if filters.job_type not in jt:
            return False

    # A minimum salary drops jobs that pay less, not jobs that list no pay.
    if filters.min_salary is not None:
        annual = annualize(
            rec.get("min_amount"),
            rec.get("interval"),
            job_type=rec.get("job_type"),
            title=rec.get("title"),
        )
        if annual is not None and annual < filters.min_salary:
            return False

    if filters.my_years is not None:
        description = rec.get("description")
        blob = f"{rec.get('title') or ''}\n{clean_description(description) if isinstance(description, str) else ''}"
        parsed = parse_years(blob)
        if not years_qualify(filters.my_years, parsed.years_min, parsed.years_max):
            return False

    if filters.posted_within_days:
        cutoff = datetime.now(timezone.utc).date() - timedelta(days=filters.posted_within_days)
        posted_date = _posted_date(rec.get("date_posted"))
        if posted_date is None or posted_date < cutoff:
            return False

    if should_exclude(haystack(rec), filters.exclude_keywords):
        return False

    title = str(rec.get("title") or "")
    if filters.title_include and not has_all_phrases(title, filters.title_include):
        return False
    if filters.title_exclude and has_any_phrase(title, filters.title_exclude):
        return False

    match_how = (filters.kw_match or "any").strip().lower()
    if match_how == "title":
        if not text_matches(title, keyword_pattern(filters.keyword)):
            return False
    elif match_how in {"preferred", "required"}:
        stance = mention_stance(haystack(rec), filters.keyword)
        need = 4 if match_how == "required" else 3
        if STANCE_RANK.get(stance, 0) < need:
            return False
    return True


def apply_post_filters(jobs: list[dict[str, Any]], filters: SearchFilters) -> list[dict[str, Any]]:
    return [rec for rec in jobs if passes_post_filters(rec, filters)]


# Indeed drops a "+" and then searches the leftover word, so "Security+" comes back
# as security-officer jobs. These certs are searched under the spellings Indeed
# actually indexes. The two queries barely overlap, so both run.
_PLUS_CERTS = {
    "a+": "A+",
    "network+": "Network+",
    "security+": "Security+",
    "linux+": "Linux+",
    "server+": "Server+",
    "cysa+": "CySA+",
    "pentest+": "PenTest+",
    "project+": "Project+",
    "cloud+": "Cloud+",
    "data+": "Data+",
    "secai+": "SecAI+",
}


def _cert_key(keyword: str) -> str:
    text = keyword.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1].strip()
    text = re.sub(r"^comptia\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip().lower().rstrip(".")
    return re.sub(r"\s*\+$", "+", text)


def indeed_search_terms(keyword: str) -> list[str]:
    """Indeed queries for a keyword. A bare plus is never sent as-is.

    A cert that postings spell several ways is searched under each name Indeed
    will actually return. Punctuation variants stay one query, because Indeed
    ignores dashes and commas.
    """
    text = keyword.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1].strip()
    official = _PLUS_CERTS.get(_cert_key(text))
    if official:
        stem = official[:-1].rstrip()
        return [f"CompTIA {official}", f'"{stem} Plus"']
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*\+", text):
        return [f'"{text[:-1]} Plus"']
    if "+" in text:
        return [f'"{re.sub(r"\+", " Plus", text)}"']
    alias = scan_search_terms(text)
    if alias:
        return alias
    return [text]


def indeed_title_query(term: str) -> str:
    """Indeed search that only looks at the job title.

    A title scan used to search the whole posting and then throw away the ones
    whose title missed. Indeed only returns the first thousand of that search,
    so most title matches never arrived. `title:` asks Indeed for the title
    field itself. A phrase stays quoted. Several words, or a plus, go in
    parentheses so Indeed still applies every word to the title.
    """
    text = term.strip()
    if not text or text.lower().startswith("title:"):
        return text
    if len(text) >= 2 and text[0] == text[-1] == '"':
        return f"title:{text}"
    if any(ch.isspace() for ch in text) or "+" in text:
        return f"title:({text})"
    return f"title:{text}"


def indeed_queries(keyword: str, kw_match: str) -> list[str]:
    """The Indeed searches for this scan. Title match is asked for as a title."""
    terms = indeed_search_terms(keyword) if keyword.strip() else [""]
    if (kw_match or "any").strip().lower() != "title":
        return terms
    return [indeed_title_query(term) for term in terms]


def indeed_date_windows(
    count_between: Callable[[int | None, int], int | None],
    *,
    cap: int,
    within_hours: int | None,
) -> list[tuple[int | None, int]] | None:
    """Age slices that cover one Indeed search and each stay under the page cap.

    A slice is (older_hours, newer_hours). newer_hours of 0 runs through now.
    older_hours of None has no far bound. None for the whole list means the
    total could not be read, and the caller does a single search.
    """

    def split(older: int, newer: int, n: int, depth: int = 0) -> list[tuple[int | None, int]] | None:
        if n <= 0:
            return []
        span = older - newer
        if n <= cap or span <= 1 or depth > 24:
            return [(older, newer)]
        mid = newer + span // 2
        if mid <= newer or mid >= older:
            return [(older, newer)]
        left_n = count_between(older, mid)
        right_n = count_between(mid, newer)
        if left_n is None or right_n is None:
            return None
        # The two halves did not shrink. Another cut would not either.
        if left_n >= n and right_n >= n:
            return [(older, newer)]
        left = split(older, mid, left_n, depth + 1)
        right = split(mid, newer, right_n, depth + 1)
        if left is None or right is None:
            return None
        return left + right

    if within_hours:
        total = count_between(within_hours, 0)
        if total is None:
            return None
        return split(within_hours, 0, total)

    total = count_between(None, 0)
    if total is None:
        return None
    if total <= cap:
        return [] if total == 0 else [(None, 0)]

    outer = 24 * 30
    covered = count_between(outer, 0)
    if covered is None:
        return None
    while covered < total and total - covered > cap and outer < MAX_INDEED_AGE_HOURS:
        outer *= 2
        covered = count_between(outer, 0)
        if covered is None:
            return None
    windows: list[tuple[int | None, int]] = []
    # The recent window is only the last `outer` hours. Anything older still
    # has to be fetched, even when the two estimates do not add up cleanly.
    if outer < MAX_INDEED_AGE_HOURS:
        tail_n = count_between(MAX_INDEED_AGE_HOURS, outer)
        if tail_n is None:
            return None
        if tail_n:
            tail = split(MAX_INDEED_AGE_HOURS, outer, tail_n)
            if tail is None:
                return None
            windows.extend(tail)
    recent = split(outer, 0, covered)
    if recent is None:
        return None
    windows.extend(recent)
    return windows


def _indeed_listed(term: str, location: str, radius: int, filters: SearchFilters, older: int | None, newer: int) -> int | None:
    """How many jobs Indeed says this search has, or None if it will not say."""
    global _INDEED_END_HOURS
    import requests
    from jobspy.indeed import Indeed
    from jobspy.indeed.constant import headers, job_search_query
    from jobspy.model import ScraperInput

    raw: dict[str, Any] = {
        "site_name": ["indeed"],
        "location": location,
        "distance": radius,
        "country_indeed": "USA",
        "results_wanted": 1,
    }
    if term:
        raw["search_term"] = term
    if filters.remote_only:
        raw["is_remote"] = True
    if filters.job_type:
        raw["job_type"] = filters.job_type
    if older:
        raw["hours_old"] = int(older)
    try:
        scraper_input = ScraperInput.model_validate(raw)
    except Exception:  # noqa: BLE001
        return None
    _INDEED_END_HOURS = int(newer) if newer else None
    try:
        scraper = Indeed()
        scraper.scraper_input = scraper_input
        built = scraper._build_filters()
        distance = scraper_input.distance if scraper_input.distance is not None else 50
        query = job_search_query.format(
            what=(
                f"what: {json.dumps(scraper_input.search_term, ensure_ascii=False)}"
                if scraper_input.search_term
                else ""
            ),
            location=(
                f"location: {{where: {json.dumps(location, ensure_ascii=False)}, radius: {distance}, radiusUnit: MILES}}"
                if location
                else ""
            ),
            limit=1,
            cursor="",
            filters=built,
        )
        query = query.replace(
            "pageInfo {",
            "estimatedTotalResultsCount\n            pageInfo {",
            1,
        )
        response = requests.post(
            "https://apis.indeed.com/graphql",
            headers=headers | {"indeed-co": "US", "indeed-locale": "en-US"},
            json={"query": query},
            timeout=30,
        )
        payload = response.json()
    except Exception:  # noqa: BLE001
        return None
    finally:
        _INDEED_END_HOURS = None
    if not isinstance(payload, dict) or payload.get("errors"):
        return None
    search = (payload.get("data") or {}).get("jobSearch") or {}
    count = search.get("estimatedTotalResultsCount")
    return int(count) if isinstance(count, int) else None


def _age_label(hours: int | None) -> str:
    if not hours:
        return "now"
    if hours % 24 == 0:
        days = hours // 24
        return f"{days} day" if days == 1 else f"{days} days"
    return f"{hours} hours"


def _scrape_indeed_once(
    term: str,
    location: str,
    radius: int,
    filters: SearchFilters,
    older: int | None,
    newer: int,
) -> pd.DataFrame:
    global _INDEED_END_HOURS
    extra: dict[str, Any] = {}
    if filters.remote_only:
        extra["is_remote"] = True
    if filters.job_type:
        extra["job_type"] = filters.job_type
    if older:
        extra["hours_old"] = int(older)
    _INDEED_END_HOURS = int(newer) if newer else None
    try:
        return scrape_jobs(
            site_name=SITES,
            search_term=term,
            location=location,
            results_wanted=RESULTS_WANTED,
            offset=0,
            country_indeed="USA",
            description_format="markdown",
            fetch_description=bool(filters.fetch_description),
            distance=radius,
            verbose=0,
            **extra,
        )
    finally:
        _INDEED_END_HOURS = None


def _pull_indeed_window(
    term: str,
    location: str,
    radius: int,
    filters: SearchFilters,
    older: int | None,
    newer: int,
    log: ProgressFn,
    depth: int = 0,
) -> tuple[list[pd.DataFrame], list[str]]:
    """One date slice. If Indeed still stops at the page cap, cut the slice in half."""
    df = _scrape_indeed_once(term, location, radius, filters, older, newer)
    errors: list[str] = []
    board_errors = getattr(df, "attrs", {}).get("errors") or {}
    if board_errors:
        errors.append(str(board_errors))
    span = (older if older is not None else MAX_INDEED_AGE_HOURS) - (newer or 0)
    if df is not None and len(df) >= RESULTS_WANTED and span > 1 and depth < 24:
        mid = (newer or 0) + span // 2
        far = older if older is not None else MAX_INDEED_AGE_HOURS
        log(
            f"  {_age_label(far)}–{_age_label(newer)} still hit the {RESULTS_WANTED}-job cap; "
            "splitting that range"
        )
        left_frames, left_errors = _pull_indeed_window(
            term, location, radius, filters, far, mid, log, depth + 1
        )
        time.sleep(REQUEST_DELAY)
        right_frames, right_errors = _pull_indeed_window(
            term, location, radius, filters, mid, newer, log, depth + 1
        )
        return left_frames + right_frames, errors + left_errors + right_errors
    if df is not None and len(df) >= RESULTS_WANTED:
        errors.append(
            f"Indeed still returned only {RESULTS_WANTED} jobs for {term!r} in {location!r} "
            f"({_age_label(older)} to {_age_label(newer)})"
        )
        log(f"  ! {errors[-1]}")
    return [df], errors


def fetch_indeed_jobs(
    term: str,
    location: str,
    radius: int,
    filters: SearchFilters,
    progress: ProgressFn | None = None,
) -> tuple[pd.DataFrame, list[str]]:
    """Every Indeed row for one term and place, past the 1,000-job page cap."""
    log = progress or (lambda _msg: None)
    within = filters.posted_within_days * 24 if filters.posted_within_days else None
    counts: dict[tuple[int | None, int], int | None] = {}

    def count_between(older: int | None, newer: int) -> int | None:
        key = (older, newer)
        if key not in counts:
            counts[key] = _indeed_listed(term, location, radius, filters, older, newer)
        return counts[key]

    with _INDEED_FETCH_LOCK:
        windows = indeed_date_windows(count_between, cap=INDEED_SPLIT_AT, within_hours=within)
        if windows is None:
            windows = [(within, 0)]
        listed = count_between(within, 0) if within else count_between(None, 0)
        if listed is not None and listed > INDEED_SPLIT_AT and len(windows) > 1:
            log(
                f"  {location} is too big for one Indeed search "
                f"({listed:,} counted), so it is {len(windows)} date ranges."
            )
        frames: list[pd.DataFrame] = []
        errors: list[str] = []
        for index, (older, newer) in enumerate(windows):
            if index:
                time.sleep(REQUEST_DELAY)
            if len(windows) > 1:
                if newer:
                    log(f"  posted {_age_label(older)} to {_age_label(newer)} ago")
                elif older:
                    log(f"  posted in the last {_age_label(older)}")
            try:
                pulled, pull_errors = _pull_indeed_window(
                    term, location, radius, filters, older, newer, log
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"scrape error at {location!r} for {term!r}: {exc}")
                log(f"  ! {errors[-1]}")
                continue
            frames.extend(pulled)
            errors.extend(pull_errors)
    usable = [frame for frame in frames if frame is not None and not frame.empty]
    if not usable:
        empty = next((frame for frame in frames if frame is not None), None)
        if empty is None:
            empty = pd.DataFrame()
        return empty, errors
    return pd.concat(usable, ignore_index=True), errors


def scrape_spacex_careers(
    filters: SearchFilters,
    progress: ProgressFn | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Openings on spacex.com/careers/jobs that pass the same keyword rules as Indeed."""
    from spacex import fetch_openings

    log = progress or (lambda msg: print(msg, flush=True))
    records, board_stats = fetch_openings(
        programs=filters.board_programs,
        locations=filters.board_locations,
        disciplines=filters.board_disciplines,
        title_include=filters.title_include,
        title_exclude=filters.title_exclude,
        keyword=filters.keyword,
        kw_match=filters.kw_match,
        progress=log,
    )
    pattern = keyword_pattern(filters.keyword)
    collected: dict[str, dict[str, Any]] = {}
    seen_keyword: set[str] = set()
    keyword_hits = 0
    for rec in records:
        if not text_matches(haystack(rec), pattern):
            continue
        key = job_key(rec)
        if key not in seen_keyword:
            seen_keyword.add(key)
            keyword_hits += 1
        if not passes_post_filters(rec, filters):
            continue
        if key not in collected:
            rec["_filter_keyword"] = filters.keyword
            rec["_search_location"] = rec.get("location")
            rec["_dedupe_key"] = key
            collected[key] = rec
    log(
        f"SpaceX page: {board_stats.get('raw_fetched', 0)} listed, "
        f"{keyword_hits} mention {filters.keyword!r}, {len(collected)} kept"
    )
    stats = {
        "raw_fetched": board_stats.get("raw_fetched", 0),
        "keyword_hits": keyword_hits,
        "matched": len(collected),
        "errors": list(board_stats.get("errors") or []),
    }
    return list(collected.values()), stats


def scrape_amazon_jobs(
    filters: SearchFilters,
    progress: ProgressFn | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """United States openings on amazon.jobs that pass the same keyword rules as Indeed."""
    from amazon import fetch_openings

    log = progress or (lambda msg: print(msg, flush=True))
    terms = indeed_search_terms(filters.keyword) if filters.keyword.strip() else [""]
    if len(terms) > 1:
        log("Amazon searches " + " and ".join(repr(term) for term in terms))
    records: list[dict[str, Any]] = []
    seen_board: set[str] = set()
    raw_fetched = 0
    board_errors: list[str] = []
    for term in terms:
        batch, board_stats = fetch_openings(
            categories=filters.board_categories,
            locations=filters.board_locations,
            teams=filters.board_teams,
            schedules=filters.board_schedules,
            loc_query=filters.board_loc_query,
            intern=filters.board_intern,
            seasonal=filters.board_seasonal,
            title_include=filters.title_include,
            title_exclude=filters.title_exclude,
            keyword=term,
            kw_match=filters.kw_match,
            progress=log,
        )
        raw_fetched += int(board_stats.get("raw_fetched") or 0)
        board_errors.extend(board_stats.get("errors") or [])
        for rec in batch:
            key = job_key(rec)
            if key in seen_board:
                continue
            seen_board.add(key)
            records.append(rec)
    board_stats = {"raw_fetched": raw_fetched, "errors": board_errors}
    pattern = keyword_pattern(filters.keyword)
    collected: dict[str, dict[str, Any]] = {}
    seen_keyword: set[str] = set()
    keyword_hits = 0
    for rec in records:
        if not text_matches(haystack(rec), pattern):
            continue
        key = job_key(rec)
        if key not in seen_keyword:
            seen_keyword.add(key)
            keyword_hits += 1
        if not passes_post_filters(rec, filters):
            continue
        if key not in collected:
            rec["_filter_keyword"] = filters.keyword
            rec["_search_location"] = rec.get("location")
            rec["_dedupe_key"] = key
            collected[key] = rec
    log(
        f"Amazon Jobs: {board_stats.get('raw_fetched', 0)} rows read, "
        f"{keyword_hits} mention {filters.keyword!r}, {len(collected)} kept"
    )
    stats = {
        "raw_fetched": board_stats.get("raw_fetched", 0),
        "keyword_hits": keyword_hits,
        "matched": len(collected),
        "errors": list(board_stats.get("errors") or []),
    }
    return list(collected.values()), stats


def scrape_ibm_jobs(
    filters: SearchFilters,
    progress: ProgressFn | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Openings on ibm.com/careers/search that pass the same keyword rules as Indeed."""
    from ibm import fetch_openings

    log = progress or (lambda msg: print(msg, flush=True))
    records, board_stats = fetch_openings(
        categories=filters.board_categories,
        countries=filters.board_countries,
        cities=filters.board_locations,
        levels=filters.board_levels,
        modes=filters.board_modes,
        progress=log,
    )
    pattern = keyword_pattern(filters.keyword)
    collected: dict[str, dict[str, Any]] = {}
    seen_keyword: set[str] = set()
    keyword_hits = 0
    for rec in records:
        if not text_matches(haystack(rec), pattern):
            continue
        key = job_key(rec)
        if key not in seen_keyword:
            seen_keyword.add(key)
            keyword_hits += 1
        if not passes_post_filters(rec, filters):
            continue
        if key not in collected:
            rec["_filter_keyword"] = filters.keyword
            rec["_search_location"] = rec.get("location")
            rec["_dedupe_key"] = key
            collected[key] = rec
    log(
        f"IBM careers: {board_stats.get('raw_fetched', 0)} rows read, "
        f"{keyword_hits} mention {filters.keyword!r}, {len(collected)} kept"
    )
    stats = {
        "raw_fetched": board_stats.get("raw_fetched", 0),
        "keyword_hits": keyword_hits,
        "matched": len(collected),
        "errors": list(board_stats.get("errors") or []),
    }
    return list(collected.values()), stats


def scrape_company_board(
    filters: SearchFilters,
    progress: ProgressFn | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One company careers page, then the same keyword rules as Indeed."""
    from boards import fetch_openings

    log = progress or (lambda msg: print(msg, flush=True))
    records, board_stats = fetch_openings(
        filters.source,
        countries=filters.board_countries,
        categories=filters.board_categories,
        locations=filters.board_locations,
        modes=filters.board_modes,
        progress=log,
    )
    pattern = keyword_pattern(filters.keyword)
    collected: dict[str, dict[str, Any]] = {}
    seen_keyword: set[str] = set()
    keyword_hits = 0
    for rec in records:
        if not text_matches(haystack(rec), pattern):
            continue
        key = job_key(rec)
        if key not in seen_keyword:
            seen_keyword.add(key)
            keyword_hits += 1
        if not passes_post_filters(rec, filters):
            continue
        if key not in collected:
            rec["_filter_keyword"] = filters.keyword
            rec["_search_location"] = rec.get("location")
            rec["_dedupe_key"] = key
            collected[key] = rec
    log(
        f"{filters.source} careers: {board_stats.get('raw_fetched', 0)} rows read, "
        f"{keyword_hits} mention {filters.keyword!r}, {len(collected)} kept"
    )
    stats = {
        "raw_fetched": board_stats.get("raw_fetched", 0),
        "keyword_hits": keyword_hits,
        "matched": len(collected),
        "errors": list(board_stats.get("errors") or []),
    }
    return list(collected.values()), stats


def scrape_all_for_keyword(
    keyword: str,
    locations: list[str],
    filters: SearchFilters | None = None,
    progress: ProgressFn | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    log = progress or (lambda msg: print(msg, flush=True))
    pattern = keyword_pattern(keyword)
    collected: dict[str, dict[str, Any]] = {}
    seen_keyword: set[str] = set()
    raw_fetched = 0
    keyword_hits = 0
    errors: list[str] = []
    filters = filters or SearchFilters(keyword=keyword)

    terms = indeed_queries(keyword, filters.kw_match)
    where = "in the title" if (filters.kw_match or "").strip().lower() == "title" else "in the title or description"
    log(
        f"Searching Indeed × {len(locations)} locations "
        f"for {keyword!r} {where} ..."
    )
    if terms != [keyword.strip()]:
        log(f"Indeed queries: {', '.join(terms)}")
    if (
        filters.remote_only
        or filters.job_type
        or filters.exclude_keywords
        or filters.title_include
        or filters.title_exclude
        or filters.my_years is not None
        or filters.kw_match not in ("", "any")
        or filters.fetch_description
    ):
        log(
            "Keeping only jobs that pass filters "
            f"(remote={filters.remote_only}, type={filters.job_type or 'any'}, "
            f"my_years={filters.my_years if filters.my_years is not None else 'any'}, "
            f"kw_match={filters.kw_match}, "
            f"full_text={filters.fetch_description}, "
            f"exclude={filters.exclude_keywords or []}, "
            f"title_include={filters.title_include or []}, "
            f"title_exclude={filters.title_exclude or []})"
        )

    seen_places: set[str] = set()
    for loc_i, location in enumerate(locations, start=1):
        places = [
            (where, radius, label)
            for where, radius, label in search_places(location)
            if where.strip().lower() not in seen_places
        ]
        for where, _radius, _label in places:
            seen_places.add(where.strip().lower())
        extra = sum(1 for where, _radius, _label in places if where != location)
        if not places:
            log(f"[{loc_i}/{len(locations)}] {location} — already covered")
            continue
        if location.strip().lower() == "united states" and extra:
            log(
                f"[{loc_i}/{len(locations)}] United States — nationwide, then each state and its cities "
                f"kept={len(collected)}"
            )
        elif extra:
            log(
                f"[{loc_i}/{len(locations)}] {location} — the state search plus {extra} cities "
                f"kept={len(collected)}"
            )
        for term in terms:
            for where, radius, label in places:
                shown = f"{term!r} @ {where!r}" if len(terms) > 1 or where != location else f"{where!r}"
                if where == location and not extra:
                    log(f"[{loc_i}/{len(locations)}] {shown}  kept={len(collected)}")
                elif where != location:
                    log(f"  {where}  kept={len(collected)}")
                try:
                    df, fetch_errors = fetch_indeed_jobs(
                        term, where, radius, filters, progress=log
                    )
                except Exception as exc:  # noqa: BLE001
                    msg = f"scrape error at {where!r} for {term!r}: {exc}"
                    errors.append(msg)
                    log(f"  ! {msg}")
                    continue

                for msg in fetch_errors:
                    if msg not in errors:
                        errors.append(msg)
                        if not msg.startswith("Indeed still returned"):
                            log(f"  board errors: {msg}")

                if df is None or df.empty:
                    log("  (no more results)")
                    time.sleep(REQUEST_DELAY)
                    continue

                raw_fetched += len(df)
                before = len(collected)
                for _, row in df.iterrows():
                    rec = row.to_dict()
                    if not looks_us(rec.get("location")):
                        continue
                    if not text_matches(haystack(rec), pattern):
                        continue
                    key = job_key(rec)
                    if key not in seen_keyword:
                        seen_keyword.add(key)
                        keyword_hits += 1
                    if not passes_post_filters(rec, filters):
                        continue
                    if key not in collected:
                        rec["_filter_keyword"] = keyword
                        rec["_search_location"] = label
                        rec["_dedupe_key"] = key
                        collected[key] = rec

                log(f"  raw={len(df)}  +kept={len(collected) - before}")
                time.sleep(REQUEST_DELAY)

    stats = {
        "raw_fetched": raw_fetched,
        "keyword_hits": keyword_hits,
        "matched": len(collected),
        "errors": errors,
    }
    return list(collected.values()), stats


def save_outputs(jobs: list[dict[str, Any]], keyword: str, started: datetime) -> tuple[Path, Path] | None:
    if not jobs:
        return None
    stamp = started.strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^\w+=.-]+", "_", keyword.strip(), flags=re.UNICODE).strip("_") or "jobs"
    out_dir = Path("output")
    out_dir.mkdir(exist_ok=True)
    csv_path = out_dir / f"{slug}_{stamp}.csv"
    json_path = out_dir / f"{slug}_{stamp}.json"
    df = pd.DataFrame(jobs)
    df.to_csv(csv_path, index=False)
    with json_path.open("w", encoding="utf-8") as fh:
        json.dump(df.to_dict(orient="records"), fh, ensure_ascii=False, indent=2, default=str)
    return csv_path, json_path


def run_scrape(
    filters: SearchFilters,
    locations: list[str] | None = None,
    progress: ProgressFn | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    log = progress or (lambda msg: print(msg, flush=True))
    init_db()
    uid = user_id if user_id is not None else local_user_id()
    source = (filters.source or "indeed").strip().lower()
    if source in {"spacex", "amazon", "ibm", "oracle", "hpe", "verizon", "dell", "cisco", "tesla", "walmart", "unitedhealth", "wellsfargo", "spectrum"}:
        locations = []
    else:
        locations = locations if locations is not None else get_enabled_locations(uid)
        if not locations:
            raise RuntimeError(f"No enabled locations for user {uid} in {DB_PATH}")

    started = datetime.now(timezone.utc)
    run_id = start_run(uid, filters.keyword, len(locations), filters.as_dict())
    log(f"run #{run_id}  started {started.isoformat()}")
    if source == "spacex":
        log("source: SpaceX careers jobs page")
        jobs, stats = scrape_spacex_careers(filters, progress=log)
    elif source == "amazon":
        log("source: Amazon Jobs, United States")
        jobs, stats = scrape_amazon_jobs(filters, progress=log)
    elif source == "ibm":
        log("source: IBM careers search")
        jobs, stats = scrape_ibm_jobs(filters, progress=log)
    elif source in {"oracle", "hpe", "verizon", "dell", "cisco", "tesla", "walmart", "unitedhealth", "wellsfargo", "spectrum"}:
        log(f"source: {source} careers search")
        jobs, stats = scrape_company_board(filters, progress=log)
    else:
        log(f"locations: {len(locations)} enabled in {DB_PATH}")
        jobs, stats = scrape_all_for_keyword(
            filters.keyword, locations, filters=filters, progress=log
        )
    for rec in jobs:
        rec.setdefault("_dedupe_key", job_key(rec))

    if jobs:
        log(f"Saving {len(jobs)} jobs to database...")
    db_counts = upsert_jobs(uid, jobs, filters.keyword, source=filters.source) if jobs else {"inserted": 0, "updated": 0}
    finish_run(
        run_id,
        raw_fetched=stats["raw_fetched"],
        matched=stats.get("keyword_hits", stats["matched"]),
        inserted=db_counts["inserted"],
        updated=db_counts["updated"],
        filtered=len(jobs),
        errors="; ".join(stats["errors"]) if stats["errors"] else None,
    )

    paths = save_outputs(jobs, filters.keyword, started)
    result = {
        "run_id": run_id,
        "keyword": filters.keyword,
        "matched": stats.get("keyword_hits", stats["matched"]),
        "filtered": len(jobs),
        "inserted": db_counts["inserted"],
        "updated": db_counts["updated"],
        "raw_fetched": stats["raw_fetched"],
        "errors": stats["errors"],
        "csv": str(paths[0]) if paths else None,
        "json": str(paths[1]) if paths else None,
        "jobs": jobs,
    }
    log(
        f"Done. {stats.get('keyword_hits', 0)} keyword hits, "
        f"{len(jobs)} passed filters and were saved "
        f"({db_counts['inserted']} new, {db_counts['updated']} updated)."
    )
    return result


def main() -> int:
    init_db()
    uid = local_user_id()
    locations = get_enabled_locations(uid)
    if not locations:
        print(f"No enabled locations in {DB_PATH}. Enable some in the UI or db.py.")
        return 1

    filters = ask_filters()
    result = run_scrape(filters, locations, user_id=uid)

    if result["csv"]:
        print(f"CSV  -> {result['csv']}")
        print(f"JSON -> {result['json']}")
    print(f"SQLite -> {DB_PATH}")
    print("Browse: python app.py\n")

    preview = result["jobs"][:25]
    for rec in preview:
        print(f"- {rec.get('title')} @ {rec.get('company')} ({rec.get('location')})")
        url = rec.get("job_url") or rec.get("job_url_direct") or ""
        if url:
            print(f"  {url}")
    extra = result["filtered"] - len(preview)
    if extra > 0:
        print(f"... +{extra} more in SQLite / output files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
