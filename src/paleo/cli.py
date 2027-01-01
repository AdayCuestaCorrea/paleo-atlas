"""Command-line entry point: ``paleo <command>``.

Every pipeline step is a command with a reliable exit code, so GitHub Actions
and Airflow can call exactly the same thing (ALCANCE.md §14, decision D4).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import subprocess
from collections import Counter
from pathlib import Path
from typing import Annotated

import typer

from paleo.config import Paths, enabled_pages, get_paths, project_root
from paleo.http import make_client
from paleo.ingest import articles, crossref, doaj, images, pbdb
from paleo.ingest import news as news_ingest
from paleo.ingest import wikipedia as wiki_ingest
from paleo.parse import wikipedia as wiki_parse

app = typer.Typer(help="Paleo Atlas data pipeline.", no_args_is_help=True)
ingest_app = typer.Typer(help="Download sources and store raw responses.", no_args_is_help=True)
parse_app = typer.Typer(help="Turn raw responses into rows for dbt.", no_args_is_help=True)
app.add_typer(ingest_app, name="ingest")
app.add_typer(parse_app, name="parse")
eval_app = typer.Typer(help="Evaluate narrative pages against the gold set.", no_args_is_help=True)
app.add_typer(eval_app, name="eval")
report_app = typer.Typer(help="Run log and run report (ALCANCE.md §16).", no_args_is_help=True)
app.add_typer(report_app, name="report")
gbif_app = typer.Typer(
    help="GBIF fossil specimens, monthly (ALCANCE.md §7, Phase 3).", no_args_is_help=True
)
app.add_typer(gbif_app, name="gbif")
news_app = typer.Typer(help="Paleontology news: categories, taxa, groups.", no_args_is_help=True)
app.add_typer(news_app, name="news")
sizes_app = typer.Typer(help="Body sizes for the size comparator.", no_args_is_help=True)
app.add_typer(sizes_app, name="sizes")
review_app = typer.Typer(help="A model as reviewer of the pages (Phase 7).", no_args_is_help=True)
app.add_typer(review_app, name="review")
glossary_app = typer.Typer(help="Bilingual glossary (§12.2).", no_args_is_help=True)
app.add_typer(glossary_app, name="glossary")

Refresh = Annotated[bool, typer.Option(help="Ignore freshness and query every entity again.")]
Year = Annotated[int | None, typer.Option(help="Year of the Wikipedia pages [default: this year].")]


def _year(year: int | None) -> int:
    return year if year is not None else dt.date.today().year


@app.callback()
def main(verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False) -> None:
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


@app.command()
def check(year: Year = None) -> None:
    """Exit 0 if any source has changed since the last run, 1 if nothing changed and
    2 if the check itself failed (the workflow then runs everything, so the error
    surfaces in the ingest and the run report instead of passing for "no changes")."""
    import httpx

    from paleo.http import HttpError

    changed = []
    try:
        with make_client() as client:
            for page in enabled_pages():
                title = page.title(_year(year))
                if wiki_ingest.has_new_revision(client, title):
                    changed.append(title)
            if news_ingest.has_new_items(client, news_ingest.load_feeds(), get_paths().raw):
                changed.append("news feeds")
    except (HttpError, httpx.HTTPError) as exc:
        typer.echo(f"check failed: {exc}", err=True)
        raise typer.Exit(2) from exc
    if changed:
        for title in changed:
            typer.echo(f"changed: {title}")
        raise typer.Exit(0)
    typer.echo("no changes")
    raise typer.Exit(1)


@ingest_app.command("wikipedia")
def ingest_wikipedia(year: Year = None, refresh: Refresh = False) -> None:
    """Store the latest revision of each enabled yearly page; without ``--year``, also
    refresh previously tracked years in ``raw/wikipedia`` and fetch older years into
    ``raw/wikipedia_past`` (checked monthly; they only feed the history)."""
    paths = get_paths()
    current = [page.title(_year(year)) for page in enabled_pages()]
    titles = (
        current
        if year is not None
        else list(dict.fromkeys([*wiki_ingest.stored_titles(paths.raw), *current]))
    )
    with make_client() as client:
        for title in titles:
            result = wiki_ingest.ingest_page(client, title)
            state = "stored" if result.created else "already stored"
            typer.echo(f"{result.revision.title}: revision {result.revision.revid} {state}")
        if year is None:  # the past years, for the history (monthly; Phase 3 H4)
            p = wiki_ingest.ingest_past(client, enabled_pages(), _year(None), refresh=refresh)
            typer.echo(
                f"Past yearly pages: {p.pages} pages, {p.skipped_fresh} fresh, "
                f"{p.missing} missing, {p.new_revisions} new revisions"
            )


@ingest_app.command("pbdb")
def ingest_pbdb(refresh: Refresh = False) -> None:
    """Resolve candidate taxon names against PBDB (versioned per name), and download
    the catalog of every clade in scope and the occurrences, taxonomic opinions and
    clades above genus of every block (monthly)."""
    paths = get_paths()
    names = pbdb.names_of_interest(paths.interim)
    with make_client() as client:
        r = pbdb.ingest_names(client, names, raw_root=paths.raw, refresh=refresh)
        typer.echo(
            f"PBDB: {r.requested} names, {r.skipped_fresh} fresh, "
            f"{r.found} found, {r.not_found} not found, {r.new_versions} new versions"
        )
        c = pbdb.ingest_catalog(client, pbdb.scope_clades(), raw_root=paths.raw, refresh=refresh)
        o = pbdb.ingest_occurrences(
            client, pbdb.scope_clades(), raw_root=paths.raw, refresh=refresh
        )
        h = pbdb.ingest_opinions(client, pbdb.scope_clades(), raw_root=paths.raw, refresh=refresh)
        k = pbdb.ingest_clades(client, pbdb.scope_clades(), raw_root=paths.raw, refresh=refresh)
    typer.echo(
        f"PBDB catalog: {c.clades} clades, {c.skipped_fresh} fresh, "
        f"{c.records} records, {c.new_versions} new versions"
    )
    typer.echo(
        f"PBDB occurrences: {o.blocks} blocks, {o.skipped_fresh} fresh, "
        f"{o.records} records, {o.new_versions} new versions"
    )
    typer.echo(
        f"PBDB opinions: {h.blocks} blocks, {h.skipped_fresh} fresh, {h.records} records, "
        f"{h.new_versions} new versions, {h.refs} new references"
    )
    typer.echo(
        f"PBDB clades: {k.blocks} blocks, {k.skipped_fresh} fresh, {k.clades} clades, "
        f"{k.new_versions} new versions"
    )


@ingest_app.command("studies")
def ingest_studies(refresh: Refresh = False) -> None:
    """Crossref metadata for every cited DOI (abstracts kept out of the repo)."""
    paths = get_paths()
    dois = crossref.dois_of_interest(paths.interim)
    with make_client() as client:
        r = crossref.ingest_dois(client, dois, raw_root=paths.raw, refresh=refresh)
        typer.echo(
            f"Crossref: {r.requested} DOIs, {r.skipped_fresh} fresh, "
            f"{r.found} found, {r.not_found} not found, {r.new_versions} new versions"
        )
        issns = doaj.issns_of_interest(paths.raw)
        d = doaj.ingest_issns(client, issns, raw_root=paths.raw, refresh=refresh)
    typer.echo(
        f"DOAJ: {d.requested} ISSNs, {d.skipped_fresh} fresh, {d.listed} listed, "
        f"{d.not_listed} not listed, {d.new_versions} new versions"
    )


@ingest_app.command("news")
def ingest_news() -> None:
    """Headlines from the paleontology news feeds (F9), outlets whose terms allow it."""
    paths = get_paths()
    with make_client() as client:
        r = news_ingest.ingest_feeds(client, news_ingest.load_feeds(), raw_root=paths.raw)
    failed = f", failed: {', '.join(r.failed)}" if r.failed else ""
    typer.echo(f"News: {r.feeds} feeds, {r.items} articles, {r.new_versions} new versions{failed}")


@ingest_app.command("glossary")
def ingest_glossary(refresh: Refresh = False) -> None:
    """Wikipedia leads of the glossary terms (titles and oldid in raw, text in cache)."""
    from paleo.ingest import glossary

    paths = get_paths()
    with make_client() as client:
        r = glossary.ingest_glossary_sources(
            client, glossary.load_terms(), raw_root=paths.raw, refresh=refresh
        )
    typer.echo(
        f"Glossary sources: {r.terms} terms, {r.skipped_fresh} fresh, accepted EN "
        f"{r.accepted['en']} and ES {r.accepted['es']}, {r.new_versions} new versions, "
        f"{r.failed} failed"
    )


@ingest_app.command("images")
def ingest_images(
    refresh: Refresh = False,
    phylopic_for_sizes: Annotated[
        bool,
        typer.Option(
            help="Only PhyloPic, now: the names a size-comparator taxon draws its silhouette "
            "from (itself, its genus and its clades)."
        ),
    ] = False,
    phylopic_missing: Annotated[
        bool,
        typer.Option(
            help="Only PhyloPic, now: look up again the one-word names (genera, clades) "
            "stored as not found, which may be kept as the node of their species."
        ),
    ] = False,
) -> None:
    """Commons files from the Wikipedia tables and PhyloPic silhouettes."""
    paths = get_paths()
    if phylopic_missing:
        store = images.phylopic_store(paths.raw)
        names = []
        for key in store.stored_keys():
            latest = store.latest(key)
            payload = (latest or {}).get("payload") or {}
            name = payload.get("name") or ""
            if name and " " not in name and not payload.get("found"):
                names.append(name)
        with make_client() as client:
            n, found, new = images.refresh_phylopic(client, sorted(names), raw_root=paths.raw)
        typer.echo(
            f"PhyloPic (not found before): {n} lookups ({found} with an image), {new} new versions"
        )
        return
    if phylopic_for_sizes:
        import duckdb

        con = duckdb.connect(str(paths.warehouse), read_only=True)
        sized = "main.fct_taxon_size s join main.dim_taxon t using (taxon_key)"
        names = [r[0] for r in con.sql(f"""
            select distinct node from (
                select t.taxon_name as node from {sized}
                union all select t.genus_name from {sized}
                union all select c.node.name from {sized}, unnest(t.classification) as c(node)
                union all select proxy_name from main.silhouette_proxies
            ) where node is not null order by node""").fetchall()]  # fmt: skip
        con.close()
        with make_client() as client:
            n, found, new = images.refresh_phylopic(client, names, raw_root=paths.raw)
        typer.echo(f"PhyloPic: {n} lookups ({found} with an image), {new} new versions")
        return
    with make_client() as client:
        r = images.ingest_images(client, paths.interim, raw_root=paths.raw, refresh=refresh)
    typer.echo(
        f"Images: {r.commons_files} Commons files, {r.phylopic_queries} PhyloPic lookups "
        f"({r.phylopic_found} with an image), {r.new_versions} new versions"
    )


@ingest_app.command("genus-texts")
def ingest_genus_texts(refresh: Refresh = False) -> None:
    """Wikitext (EN and ES) of the verified genus articles, for the narrative pages."""
    from paleo.ingest import genus_articles

    paths = get_paths()
    titles = genus_articles.verified_titles(paths.warehouse)
    with make_client() as client:
        r = genus_articles.ingest_genus_texts(
            client, titles, cache_root=paths.data / "cache", refresh=refresh
        )
    typer.echo(
        f"Genus texts: {r.genera} genera, {r.skipped_fresh} fresh, {r.found['en']} EN and "
        f"{r.found['es']} ES found, {r.new_versions} new versions"
    )


@ingest_app.command("articles")
def ingest_articles(refresh: Refresh = False) -> None:
    """Wikipedia articles (EN and, when it exists, ES) of the new taxa, and the
    article, Wikidata ids and lead image of the encyclopedia genera (a few hundred
    genera per run, re-checked monthly)."""
    from paleo.ingest import genus_articles

    paths = get_paths()
    with make_client() as client:
        r = articles.ingest_articles(client, paths.interim, raw_root=paths.raw, refresh=refresh)
        typer.echo(
            f"Articles: {r.taxa} taxa, {r.skipped_fresh} fresh, {r.found['en']} EN and "
            f"{r.found['es']} ES found, {r.new_versions} new versions"
        )
        genera = genus_articles.catalog_genera(paths.raw)
        g = genus_articles.ingest_genus_articles(
            client, genera, raw_root=paths.raw, refresh=refresh
        )
    typer.echo(
        f"Genus articles: {g.genera} genera, {g.skipped_fresh} fresh, {g.looked_up} looked up, "
        f"{g.with_article} with an article, {g.new_versions} new versions, "
        f"{g.failed} failed (retried next run)"
    )


Provider = Annotated[str, typer.Option(help="LLM provider: ollama or groq.")]
Model = Annotated[str | None, typer.Option(help="Model name [default: per provider].")]
Only = Annotated[list[str] | None, typer.Option(help="Only these taxa (repeatable).")]
Limit = Annotated[int | None, typer.Option(help="Process at most this many taxa.")]
Force = Annotated[bool, typer.Option(help="Regenerate even if the inputs did not change.")]
DEFAULT_MODELS = {
    "ollama": "paleo-qwen3.5-9b",  # see ollama/Modelfile.qwen3.5-9b (16K context)
    "groq": "openai/gpt-oss-120b",
}


def _new_taxa(only: list[str] | None) -> list[str]:
    from paleo.ingest.articles import new_taxa_titles

    names = sorted(new_taxa_titles(get_paths().interim))
    if only:
        wanted = {o.lower() for o in only}
        names = [n for n in names if n.lower() in wanted or n.lower().replace(" ", "-") in wanted]
    return names


def _scientific_names() -> set[str]:
    from paleo.ingest import pbdb as pbdb_ingest

    paths = get_paths()
    taxa = pbdb_ingest.store(paths.raw)
    names = set(_new_taxa(None))
    for key in taxa.stored_keys():
        latest = taxa.latest(key)
        if latest and latest["payload"]["found"]:
            names.update(r.get("taxon_name", "") for r in latest["payload"]["records"])
    # Genus names (capitalized): they must survive the Spanish adaptation untouched.
    return {word for name in names for word in name.split() if word[:1].isupper()}


def _facts_unchanged(taxon: str, chunks: list) -> bool:
    from paleo.narrative.facts import sources_hash
    from paleo.narrative.sources import taxon_key

    existing = get_paths().data / "derived" / "facts" / f"{taxon_key(taxon)}.json"
    return existing.exists() and json.loads(existing.read_text("utf-8"))[
        "sources_hash"
    ] == sources_hash(chunks)


def _extract_one(llm, taxon: str, chunks: list) -> str:
    """Facts of one taxon (raises QuotaExhausted / LLMOutputError to the batch)."""
    from paleo.narrative.facts import extract_facts

    paths = get_paths()
    r = extract_facts(
        llm, taxon, chunks, derived_root=paths.data / "derived", cache_root=paths.data / "cache"
    )
    return f"{r.accepted} facts accepted, {r.rejected} rejected"


def _write_one(llm, taxon: str, chunks: list, names: set[str]) -> dict[str, str]:
    """EN text and ES adaptation of one taxon; echoes the result, returns lang -> status."""
    from paleo.narrative.sources import taxon_key
    from paleo.narrative.write import write_page

    paths = get_paths()
    facts_path = paths.data / "derived" / "facts" / f"{taxon_key(taxon)}.json"
    r = write_page(
        llm, facts_path, chunks, derived_root=paths.data / "derived", scientific_names=names
    )
    typer.echo(f"{taxon}: {r.status} {r.words}" + (f" review={r.review}" if r.review else ""))
    for lang, problems in r.problems.items():
        for problem in problems[:5]:
            typer.echo(f"   [{lang}] {problem}")
    return r.status


@app.command()
def facts(
    provider: Provider = "ollama",
    model: Model = None,
    only: Only = None,
    limit: Limit = None,
    force: Force = False,
) -> None:
    """Extract checkable facts for new taxa (writes data/derived/facts)."""
    from paleo.llm import LLM, LLMOutputError, QuotaExhausted
    from paleo.narrative.sources import chunks_for

    paths = get_paths()
    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    done = 0
    for taxon in _new_taxa(only):
        if limit is not None and done >= limit:  # counted after skipping the up-to-date ones
            break
        chunks = chunks_for(
            taxon, interim_root=paths.interim, raw_root=paths.raw, cache_root=paths.data / "cache"
        )
        if _facts_unchanged(taxon, chunks) and not force:
            typer.echo(f"{taxon}: up to date")
            continue
        done += 1
        study = next((c.doi for c in chunks if c.chunk_id.endswith(":study:1")), None)
        if study:
            with make_client() as client:
                if crossref.ensure_private(client, study, paths.data / "cache"):
                    chunks = chunks_for(
                        taxon,
                        interim_root=paths.interim,
                        raw_root=paths.raw,
                        cache_root=paths.data / "cache",
                    )
        try:
            typer.echo(f"{taxon}: {_extract_one(llm, taxon, chunks)}")
        except QuotaExhausted as exc:
            typer.echo(f"Quota exhausted ({exc}); remaining taxa stay pending.")
            break
        except LLMOutputError as exc:  # one bad answer must not stop the batch
            typer.echo(f"{taxon}: skipped, invalid model output ({exc})")
            continue
    typer.echo(f"{llm.label}: {llm.stats}")


@app.command()
def write(
    provider: Provider = "ollama",
    model: Model = None,
    only: Only = None,
    limit: Limit = None,
    force: Force = False,
) -> None:
    """Write and check the EN text and its ES adaptation (writes data/derived/texts)."""
    from paleo.llm import LLM, LLMOutputError, QuotaExhausted
    from paleo.narrative.sources import chunks_for, taxon_key
    from paleo.narrative.write import is_up_to_date

    paths = get_paths()
    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    names = _scientific_names()
    done = 0
    for taxon in _new_taxa(only):
        if limit is not None and done >= limit:  # counted after skipping the up-to-date ones
            break
        facts_path = paths.data / "derived" / "facts" / f"{taxon_key(taxon)}.json"
        if not facts_path.exists():
            typer.echo(f"{taxon}: no facts yet (run `paleo facts`)")
            continue
        if not force and is_up_to_date(facts_path, paths.data / "derived"):
            typer.echo(f"{taxon}: up to date")
            continue
        done += 1
        chunks = chunks_for(
            taxon, interim_root=paths.interim, raw_root=paths.raw, cache_root=paths.data / "cache"
        )
        try:
            _write_one(llm, taxon, chunks, names)
        except QuotaExhausted as exc:
            typer.echo(f"Quota exhausted ({exc}); remaining taxa stay pending.")
            break
        except LLMOutputError as exc:  # one bad answer must not stop the batch
            typer.echo(f"{taxon}: skipped, invalid model output ({exc})")
            continue
    typer.echo(f"{llm.label}: {llm.stats}")
    if done:
        _recheck_texts()


def _recheck_texts() -> None:
    """The Phase 7 checks over the texts just written (and every other, unchanged ones
    are not rewritten): `paleo recheck-texts`, so the daily pipeline runs them too."""
    from paleo import ranges
    from paleo.narrative.write import recheck_quality

    derived = get_paths().data / "derived"
    path = ranges.ranges_path(derived)
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    ages = {r["taxon_name"]: (r["max_ma"], r["min_ma"]) for r in rows}
    from paleo.narrative.write import drop_eswiki_only, stale_texts

    spanish_only = drop_eswiki_only(derived)
    results = {
        "eswiki_only_dropped": spanish_only,
        **recheck_quality(derived, ages),
        "stale_facts": stale_texts(derived),
    }
    for kind, keys in results.items():
        shown = f" ({', '.join(keys)})" if keys and len(keys) <= 40 else ""
        typer.echo(f"recheck {kind}: {len(keys)}{shown}")


@app.command()
def titles(provider: Provider = "ollama", model: Model = None, limit: Limit = None) -> None:
    """Spanish versions of the study titles (writes data/derived/study_titles)."""
    from paleo.llm import LLM, QuotaExhausted
    from paleo.narrative.titles import translate_titles

    paths = get_paths()
    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    try:
        r = translate_titles(
            llm,
            raw_root=paths.raw,
            derived_root=paths.data / "derived",
            scientific_names=_scientific_names(),
            limit=limit,
        )
    except QuotaExhausted as exc:
        typer.echo(f"Quota exhausted ({exc}); the rest stay in English until the next run.")
        return
    typer.echo(
        f"{r.total} titles: {r.up_to_date} up to date, {r.translated} translated, "
        f"{r.rejected} rejected"
    )
    typer.echo(f"{llm.label}: {llm.stats}")


@news_app.command("classify")
def news_classify(provider: Provider = "ollama", model: Model = None, limit: Limit = None) -> None:
    """Category and scientific names of each news article (data/derived/news)."""
    from paleo.llm import LLM, QuotaExhausted
    from paleo.news.classify import classify_news

    paths = get_paths()
    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    try:
        r = classify_news(llm, raw_root=paths.raw, derived_root=paths.data / "derived", limit=limit)
    except QuotaExhausted as exc:
        typer.echo(f"Quota exhausted ({exc}); the rest are classified on the next run.")
        return
    typer.echo(
        f"{r.total} articles: {r.up_to_date} up to date, {r.classified} classified, "
        f"{r.missing} left out by the model"
    )
    typer.echo(f"{llm.label}: {llm.stats}")


@app.command("ranges")
def ranges_cmd() -> None:
    """Age of each genus from its English Wikipedia taxobox (fossil_range), read from
    the local cache of genus articles, into data/derived/ranges (ALCANCE.md, Phase 7)."""
    from paleo import ranges

    rows = ranges.fossil_ranges()
    path = ranges.write_ranges(rows, get_paths().data / "derived")
    named = sum(1 for r in rows if r["early_interval"])
    typer.echo(f"{len(rows)} genera with a taxobox range ({named} name their stages) → {path}")


@app.command("recheck-texts")
def recheck_texts() -> None:
    """No model: check every verified text again with the Phase 7 checks (ages that the
    taxobox rules out, stages in the wrong epoch, Spanish words and clades changed,
    English left untranslated) and the fixed Spanish replacements; failed sentences
    are left out (ALCANCE.md, Phase 7). Run after `paleo ranges`."""
    _recheck_texts()


def _review_eval(llm) -> dict:
    from paleo.narrative.review import evaluate

    paths = get_paths()
    result = evaluate(llm, paths.data / "derived", project_root() / "eval" / "fichas")
    out = project_root() / "eval" / "fichas" / "review_eval.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    typer.echo(
        f"reviewer {result['model']}: found {result['found']} of {result['expected']} "
        f"(recall {result['recall']}), {result['false_flags']} flags on "
        f"{result['clean_sentences']} clean sentences ({result['false_flag_rate']}); "
        f"passes the bar: {result['passes']} → {out}"
    )
    return result


@review_app.command("eval")
def review_eval(provider: Provider = "ollama", model: Model = None) -> None:
    """Measure the reviewer on the 15 hand-reviewed pages (eval/fichas/review_eval.json)."""
    from paleo.llm import LLM

    _review_eval(LLM(provider, model or DEFAULT_MODELS[provider]))


@review_app.command("night")
def review_night(
    provider: Provider = "ollama",
    model: Model = None,
    until: Annotated[str | None, typer.Option(help="Start no new page after HH:MM.")] = None,
    skip_eval: Annotated[bool, typer.Option(help="Do not measure first.")] = False,
) -> None:
    """Measure the reviewer on the 15 evaluated pages and, only if it meets the bar,
    review every page, best known first, until --until. Flags are only recorded
    (data/derived/review_flags): no text changes. Resumable."""
    import time

    from paleo.llm import LLM, LLMOutputError
    from paleo.narrative.review import is_reviewed, page_pairs, review_page, save_flags
    from paleo.narrative.sources import taxon_key

    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    if not skip_eval and not _review_eval(llm)["passes"]:
        typer.echo("The reviewer does not meet the bar: no other page is reviewed.")
        return
    derived = get_paths().data / "derived"
    deadline = _deadline(until, dt.datetime.now())
    keys = [taxon_key(g) for g in genus_queue()]
    rest = sorted(p.name.removesuffix(".en.json") for p in (derived / "texts").glob("*.en.json"))
    keys += [k for k in rest if k not in set(keys)]
    done = 0
    for key in keys:
        if deadline and dt.datetime.now() >= deadline:
            typer.echo(f"Deadline {until} reached")
            break
        pairs = page_pairs(derived, key)
        if not pairs or is_reviewed(derived, key, pairs):
            continue
        taxon = json.loads((derived / "texts" / f"{key}.en.json").read_text("utf-8"))["taxon"]
        start = time.monotonic()
        try:
            flags = review_page(llm, taxon, pairs)
        except LLMOutputError as exc:
            typer.echo(f"{taxon}: skipped ({exc})")
            continue
        save_flags(derived, key, taxon, llm, pairs, flags)
        done += 1
        typer.echo(f"{taxon}: {len(flags)} flags, {time.monotonic() - start:.0f} s [{done}]")
    typer.echo(f"Reviewed {done} pages; {llm.label}: {llm.stats}")


def _review_keys(derived) -> list[str]:  # derived: Path
    """Every page with a verified English text, best known genera first."""
    from paleo.narrative.sources import taxon_key

    keys = [taxon_key(g) for g in genus_queue()]
    seen = set(keys)
    rest = sorted(p.name.removesuffix(".en.json") for p in (derived / "texts").glob("*.en.json"))
    return keys + [k for k in rest if k not in seen]


StopFile = Annotated[
    Path | None,
    typer.Option(help="Finish the current page and stop when this file exists."),
]


@review_app.command("pages")
def review_pages(
    until: Annotated[str | None, typer.Option(help="Start no new page after HH:MM.")] = None,
    limit: Limit = None,
    stop_file: StopFile = None,
) -> None:
    """Review every page as a whole with gpt-oss 20B (contradictions, repetitions,
    missing context, claims about something else): data/derived/review_pages. Repeated
    claims are left out at once (no model); the rest wait for `paleo review rewrite`.
    Resumable: pages already reviewed with this prompt and text are skipped."""
    import time

    from paleo.llm import LLM, PROVIDERS, LLMOutputError, Provider
    from paleo.narrative import review as rv

    derived = get_paths().data / "derived"
    provider = Provider("ollama", PROVIDERS["ollama"].base_url,
                        extra_body={"reasoning_effort": "low"})  # fmt: skip
    llm = LLM(provider, rv.PAGE_MODEL, timeout=1200)
    deadline = _deadline(until, dt.datetime.now())
    done = dropped = flagged = 0
    for key in _review_keys(derived):
        if deadline and dt.datetime.now() >= deadline:
            typer.echo(f"Deadline {until} reached")
            break
        if stop_file and stop_file.exists():
            typer.echo(f"Stop requested ({stop_file})")
            break
        if limit is not None and done >= limit:
            break
        pairs = rv.page_pairs(derived, key)
        if not pairs or not rv.needs_review(derived, key, pairs):
            continue
        previous = rv.page_record(derived, key)
        start = time.monotonic()
        try:
            problems = rv.review_whole_page(llm, key, pairs)
        except LLMOutputError as exc:
            typer.echo(f"{key}: skipped ({exc})")
            continue
        n = rv.drop_repetitions(derived, key, problems)
        rest = [p for p in problems if p["kind"] in rv.REWRITE_KINDS]
        pairs_now = rv.page_pairs(derived, key) or pairs
        rv.save_page_record(derived, key, {
            "taxon_key": key, "generator": llm.label,
            "prompt_version": rv.prompt("review_page")[1], "text_hash": rv._text_hash(pairs_now),
            "reviewed_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "problems": problems, "repetitions_dropped": n,
            "notes": rv.review_notes(pairs, rest), "rewrite": "pending" if rest else "none",
            **rv.next_round(previous),
        })  # fmt: skip
        done += 1
        dropped += n
        flagged += bool(rest)
        typer.echo(f"{key}: {len(problems)} problems, {n} repeated sentences left out, "
                   f"{time.monotonic() - start:.0f} s [{done}]")  # fmt: skip
    typer.echo(f"Reviewed {done} pages: {flagged} to rewrite, {dropped} repeated sentences "
               f"left out; {llm.label}: {llm.stats}")  # fmt: skip


@review_app.command("rewrite")
def review_rewrite(
    provider: Provider = "ollama",
    model: Model = None,
    until: Annotated[str | None, typer.Option(help="Start no new page after HH:MM.")] = None,
    limit: Limit = None,
    stop_file: StopFile = None,
    whole_page: Annotated[
        bool,
        typer.Option(
            help="Write the whole page again (nights 8-9), not only the flagged sentences."
        ),
    ] = False,
) -> None:
    """Write again the sentences `paleo review pages` flagged (contradictions, missing
    context), best known first; the rest of each page stays. A fix replaces the page
    only if it passes every check in both languages; otherwise the current text stays.
    Pages whose whole-page rewrite failed get one try this way. Resumable."""
    import time

    from paleo import ranges
    from paleo.llm import LLM, LLMOutputError, QuotaExhausted
    from paleo.narrative import review as rv
    from paleo.narrative.sources import catalog_index, chunks_for, genus_chunks_for

    paths = get_paths()
    derived = paths.data / "derived"
    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    names = _scientific_names() | {
        w for name in catalog_index(paths.raw) for w in name.split() if w[:1].isupper()
    }
    rpath = ranges.ranges_path(derived)
    rows = json.loads(rpath.read_text(encoding="utf-8")) if rpath.exists() else []
    ages = {r["taxon_name"]: (r["max_ma"], r["min_ma"]) for r in rows}
    roots = {
        "interim_root": paths.interim,
        "raw_root": paths.raw,
        "cache_root": paths.data / "cache",
    }
    deadline = _deadline(until, dt.datetime.now())
    done = 0
    outcomes: dict[str, int] = {}
    for key in _review_keys(derived):
        if deadline and dt.datetime.now() >= deadline:
            typer.echo(f"Deadline {until} reached")
            break
        if stop_file and stop_file.exists():
            typer.echo(f"Stop requested ({stop_file})")
            break
        if limit is not None and done >= limit:
            break
        record = rv.page_record(derived, key)
        if not record:
            continue
        state = record.get("rewrite")
        retry = (not whole_page and record.get("rewrite_mode") != "sentences"
                 and state not in ("pending", "none", "replaced"))  # fmt: skip
        if state != "pending" and not retry:
            continue
        taxon = json.loads((derived / "texts" / f"{key}.en.json").read_text("utf-8"))["taxon"]
        start = time.monotonic()
        try:
            try:
                chunks = genus_chunks_for(taxon, **roots)
            except LookupError:  # a new species, not a genus
                chunks = chunks_for(taxon, **roots)
            if whole_page:
                outcome = rv.rewrite_page(llm, key, chunks, record["notes"],
                                          derived_root=derived, scientific_names=names,
                                          ages=ages)  # fmt: skip
            else:
                total = len(rv.page_pairs(derived, key) or [])
                outcome = rv.fix_sentences(llm, key, chunks, rv.flagged_now(record, total),
                                           derived_root=derived, scientific_names=names,
                                           ages=ages)  # fmt: skip
        except QuotaExhausted as exc:
            typer.echo(f"Quota exhausted ({exc})")
            break
        except (LLMOutputError, LookupError, OSError) as exc:
            outcome = f"skipped ({type(exc).__name__})"
        record["rewrite"] = outcome
        record["rewrite_mode"] = "whole page" if whole_page else "sentences"
        if outcome == "replaced":  # the new text counts as reviewed: no second round
            record["text_hash"] = rv._text_hash(rv.page_pairs(derived, key))
        record["rewritten_at"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        rv.save_page_record(derived, key, record)
        done += 1
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        typer.echo(f"{taxon}: {outcome}, {time.monotonic() - start:.0f} s [{done}]")
    typer.echo(f"Rewrote {done} pages: {outcomes}; {llm.label}: {llm.stats}")


@sizes_app.command("extract")
def sizes_extract(
    provider: Provider = "groq",
    model: Model = None,
    limit: Annotated[
        int | None, typer.Option(help="Ask the model about at most this many sentences.")
    ] = None,
    llm: Annotated[bool, typer.Option(help="Ask the model about the doubtful sentences.")] = True,
) -> None:
    """Adult body lengths from the verified facts (data/derived/sizes): a rule reads the
    clear sentences, the model labels the doubtful ones."""
    from collections import Counter

    from paleo import sizes
    from paleo.llm import LLM, QuotaExhausted

    paths = get_paths()
    derived = paths.data / "derived"
    facts_dir = derived / "facts"
    cands = sizes.scan(facts_dir)
    if llm:
        names = {}
        for f in facts_dir.glob("*.json"):
            names[f.stem] = json.loads(f.read_text(encoding="utf-8")).get("taxon", f.stem)
        client = LLM(provider, model or DEFAULT_MODELS[provider])
        try:
            asked, missing = sizes.label_doubtful(client, cands, derived, names, limit=limit)
            typer.echo(f"Asked about {asked} sentences ({missing} left out by the model)")
        except QuotaExhausted as exc:
            typer.echo(f"Quota exhausted ({exc}); the rest are labelled on the next run.")
        typer.echo(f"{client.label}: {client.stats}")
    sizes.resolve(cands, derived)
    rows = sizes.taxon_sizes(cands, facts_dir)
    sizes.save_json(sizes.sizes_path(derived), rows)
    by = Counter(c.status for c in cands)
    typer.echo(
        f"{len(cands)} sentences with a length: {by['accepted']} accepted, "
        f"{by['rejected']} rejected, {by['doubtful']} still doubtful; {len(rows)} taxa with a size"
    )


@sizes_app.command("silhouettes")
def sizes_silhouettes() -> None:
    """Download and clean the silhouettes the size comparator draws (after dbt build):
    PhyloPic's image host sends no CORS headers to browsers, so the site serves copies."""
    import duckdb
    import httpx

    from paleo import sizes
    from paleo.config import USER_AGENT

    paths = get_paths()
    con = duckdb.connect(str(paths.warehouse), read_only=True)
    try:
        rows = con.execute(
            "select silhouette_uuid, silhouette_url from main.fct_taxon_size "
            "where in_comparator union "
            "select phylopic_uuid, 'https://images.phylopic.org/images/' || phylopic_uuid "
            "|| '/vector.svg' from main.reference_objects where phylopic_uuid is not null"
        ).fetchall()
    finally:
        con.close()
    with httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as c:
        counts = sizes.fetch_silhouettes(c, dict(rows), paths.data / "derived")
    typer.echo(", ".join(f"{v} {k}" for k, v in counts.items()))


@news_app.command("dedup")
def news_dedup(
    provider: Provider = "ollama",
    model: Model = None,
    method: Annotated[
        str,
        typer.Option(
            help="llm (asks the provider about each candidate "
            "pair), tfidf or embeddings (similarity with --threshold)."
        ),
    ] = "llm",
    threshold: Annotated[float | None, typer.Option(help="Similarity to join two.")] = None,
) -> None:
    """Group the articles that tell the same story (data/derived/news/groups.json)."""
    from paleo.llm import LLM, QuotaExhausted
    from paleo.news import dedup

    paths = get_paths()
    if method == "llm":
        llm = LLM(provider, model or DEFAULT_MODELS[provider])
        try:
            r = dedup.group_news_llm(llm, raw_root=paths.raw, derived_root=paths.data / "derived")
        except QuotaExhausted as exc:
            typer.echo(f"Quota exhausted ({exc}); the groups are completed on the next run.")
            return
    else:
        r = dedup.group_news(
            raw_root=paths.raw, derived_root=paths.data / "derived",
            similarity=dedup.METHODS[method], method=method,
            threshold=dedup.THRESHOLD if threshold is None else threshold,
        )  # fmt: skip
    typer.echo(
        f"News groups ({method}): {r['articles']} articles, {r['links']} same-story links, "
        f"{r['groups']} groups, {r['grouped']} articles in a group of 2 or more"
    )


def _atlas_names() -> set[str]:
    """Every word of the scientific names with a page (they are not glossary terms)."""
    import duckdb

    con = duckdb.connect(str(get_paths().data / "warehouse.duckdb"), read_only=True)
    names = {n for (n,) in con.sql("select taxon_name from main.dim_taxon").fetchall()}
    return {word for name in names for word in name.split()} | _scientific_names()


@glossary_app.command("count")
def glossary_count() -> None:
    """Recount the curated seed against the verified pages (forms seen, pages, batch)."""
    from paleo.glossary import terms

    seed = project_root() / "dbt" / "seeds" / "glossary_terms.csv"
    rows = terms.count_seed(seed, get_paths().data / "derived" / "texts")
    terms.write_seed(rows, seed)
    typer.echo(f"{len(rows)} terms in at least {terms.MIN_PAGES} pages → {seed}")


@glossary_app.command("terms")
def glossary_terms(
    provider: Provider = "ollama",
    model: Model = None,
    spanish_provider: Annotated[
        str | None, typer.Option(help="Provider of the Spanish forms step [default: --provider].")
    ] = None,
) -> None:
    """Pick the technical terms of the verified pages (dbt/seeds/glossary_terms.csv)."""
    from paleo.glossary import terms
    from paleo.llm import LLM

    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    spanish = LLM(spanish_provider, DEFAULT_MODELS[spanish_provider]) if spanish_provider else None
    rows = terms.build_terms(
        llm, get_paths().data / "derived" / "texts", _atlas_names(), spanish_llm=spanish
    )
    seed = project_root() / "dbt" / "seeds" / "glossary_terms.csv"
    terms.write_seed(rows, seed)
    first = sum(1 for r in rows if r["batch"] == 1)
    typer.echo(f"{len(rows)} terms ({first} in the first batch) → {seed}")
    typer.echo(f"{llm.label}: {llm.stats}")


JUDGE_MODEL = "qwen/qwen3.8-27b"  # another family than the writer (gpt-oss)


@glossary_app.command("write")
def glossary_write(
    provider: Provider = "ollama",
    model: Model = None,
    judge_provider: Annotated[
        str | None,
        typer.Option(
            help="Provider of the judge "
            "[default: --provider]; groq uses another model family than the writer."
        ),
    ] = None,
) -> None:
    """One checked definition per term and language (data/derived/glossary)."""
    from paleo.glossary.write import write_definitions
    from paleo.ingest.glossary import load_terms
    from paleo.llm import LLM, QuotaExhausted

    paths = get_paths()
    writer = LLM(provider, model or DEFAULT_MODELS[provider])
    judge_by = judge_provider or provider
    judge = LLM(judge_by, JUDGE_MODEL if judge_by == "groq" else DEFAULT_MODELS[judge_by])
    try:
        r = write_definitions(
            writer, judge, load_terms(), derived_root=paths.data / "derived", raw_root=paths.raw
        )
    except QuotaExhausted as exc:
        typer.echo(f"Quota exhausted ({exc}); run again tomorrow, finished calls are cached.")
        return
    typer.echo(
        f"{r.terms} terms: {r.up_to_date} up to date, {r.no_source} without a source; "
        f"verified EN {r.verified['en']} / ES {r.verified['es']}, "
        f"rejected EN {r.rejected['en']} / ES {r.rejected['es']}"
    )
    typer.echo(f"{writer.label}: {writer.stats} · {judge.label}: {judge.stats}")


Until = Annotated[
    str | None, typer.Option(help="Start no new taxon after this local time (HH:MM).")
]


def _deadline(until: str | None, now: dt.datetime) -> dt.datetime | None:
    """The next ``until`` (HH:MM) after ``now``: 07:45 at 23:00 means tomorrow morning."""
    if not until:
        return None
    hour, minute = (int(x) for x in until.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return target if target > now else target + dt.timedelta(days=1)


def genus_queue(only: list[str] | None = None) -> list[str]:
    """Genera with a stored article, longest EN article first (a proxy for the best
    known), leaving out those that already have a page as a new taxon."""
    from paleo.ingest.genus_articles import text_store
    from paleo.narrative.sources import taxon_key

    paths = get_paths()
    new = {taxon_key(n) for n in _new_taxa(None)}
    store = text_store("en", paths.data / "cache")
    sizes = {}
    for genus in store.stored_keys():
        payload = (store.latest(genus) or {}).get("payload", {})
        if payload.get("found") and taxon_key(genus) not in new:
            sizes[genus] = len(payload.get("wikitext") or "")
    if only:
        wanted = {o.lower() for o in only}
        sizes = {g: n for g, n in sizes.items() if g.lower() in wanted}
    return sorted(sizes, key=lambda g: (-sizes[g], g))


@app.command("recheck-facts")
def recheck_facts() -> None:
    """No model: check the stored facts again with the species-name rule (a fact must
    not rename the species of its quote) and move those that fail to ``rejected``.
    Lists the pages whose texts cited them: those need writing again."""
    from paleo.narrative.facts import recheck_species
    from paleo.narrative.sources import chunks_for, genus_chunks_for
    from paleo.narrative.write import facts_hash

    paths = get_paths()
    roots = {"interim_root": paths.interim, "raw_root": paths.raw,
             "cache_root": paths.data / "cache"}  # fmt: skip

    def chunks_of(taxon: str) -> list:
        try:
            return genus_chunks_for(taxon, **roots)
        except LookupError:
            return chunks_for(taxon, **roots)

    derived = paths.data / "derived"
    before = {p.stem: facts_hash(json.loads(p.read_text("utf-8"))["facts"])
              for p in (derived / "facts").glob("*.json")}  # fmt: skip
    moved = recheck_species(derived, paths.data / "cache", chunks_of)
    for m in moved:
        typer.echo(f"{m['taxon_key']} {m['fact_id']}: {m['reason']}\n  {m['statement']}")

    def changed(key: str) -> bool:
        doc = json.loads((derived / "facts" / f"{key}.json").read_text("utf-8"))
        return facts_hash(doc["facts"]) != before[key]

    stale = sorted({m["taxon_key"] for m in moved if changed(m["taxon_key"])})
    typer.echo(f"{len(moved)} facts rejected; pages to write again: {', '.join(stale) or 'none'}")


@app.command()
def narrate(
    scope: Annotated[str, typer.Option(help="Which pages: genera.")] = "genera",
    provider: Provider = "ollama",
    model: Model = None,
    only: Only = None,
    limit: Limit = None,
    until: Until = None,
    force: Force = False,
    retry_failed: Annotated[
        bool, typer.Option(help="Write again the pages whose last text failed its checks.")
    ] = False,
    resalvage: Annotated[
        bool,
        typer.Option(
            help="No model: check again the failed Spanish adaptations with today's checks "
            "and save those that pass, or pass leaving out a few sentences."
        ),
    ] = False,
    recheck_es: Annotated[
        bool,
        typer.Option(
            help="No model: apply the fixed Spanish replacements and today's alignment "
            "checks to the verified Spanish texts; failed sentences are left out."
        ),
    ] = False,
    es_missing: Annotated[
        bool,
        typer.Option(
            help="Only the Spanish adaptation of genera whose verified English text has "
            "no verified Spanish one (English rescued with --resalvage, failed Spanish)."
        ),
    ] = False,
) -> None:
    """Facts, EN text and ES adaptation, one genus page at a time (Phase 3 batches on
    the local GPU). Resumable: pages whose sources, facts and prompts did not change
    are skipped and do not count towards --limit."""
    import time

    from paleo.llm import LLM, QuotaExhausted
    from paleo.narrative.sources import catalog_index, chunks_for, genus_chunks_for, taxon_key
    from paleo.narrative.write import is_up_to_date

    if scope != "genera":
        raise typer.BadParameter("only --scope genera for now (new taxa: `paleo facts/write`)")
    paths = get_paths()
    deadline = _deadline(until, dt.datetime.now())
    names = _scientific_names() | {
        word for name in catalog_index(paths.raw) for word in name.split() if word[:1].isupper()
    }
    if resalvage or recheck_es:
        from paleo.narrative.write import recheck_es as recheck
        from paleo.narrative.write import resalvage_en, resalvage_es

        def sources_of(lang: str):
            def get(taxon: str) -> list[str]:
                roots = {"interim_root": paths.interim, "raw_root": paths.raw,
                         "cache_root": paths.data / "cache"}  # fmt: skip
                try:
                    chunks = genus_chunks_for(taxon, **roots)
                except LookupError:  # a new species (Phase 1 page), not a genus
                    chunks = chunks_for(taxon, **roots)
                return [c.text for c in chunks if c.lang == lang and c.public_quote]

            return get

        derived = paths.data / "derived"
        runs = (
            [("en", lambda: resalvage_en(derived, sources_of("en"))),
             ("es", lambda: resalvage_es(derived, sources_of("es"), names))]
            if resalvage else []
        ) + ([("recheck es", lambda: recheck(derived, sources_of("es"), names))]
             if recheck_es else [])  # fmt: skip
        for label, run in runs:
            for kind, keys in run().items():
                shown = f" ({', '.join(keys)})" if keys and len(keys) <= 80 else ""
                typer.echo(f"{label} {kind}: {len(keys)}{shown}")
        return
    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    queue = genus_queue(only)
    done = skipped = 0
    statuses: dict[str, int] = {}
    typer.echo(f"{len(queue)} genera with an article; deadline {deadline or 'none'}")
    for genus in queue:
        if limit is not None and done >= limit:
            break
        if deadline and dt.datetime.now() >= deadline:
            typer.echo(f"Deadline {until} reached; the rest stay pending.")
            break
        derived = paths.data / "derived"
        if es_missing and (
            not (derived / "texts" / f"{taxon_key(genus)}.en.json").exists()
            or (derived / "texts" / f"{taxon_key(genus)}.es.json").exists()
        ):
            skipped += 1  # checked before loading the sources: most genera are done
            continue
        chunks = genus_chunks_for(
            genus, interim_root=paths.interim, raw_root=paths.raw, cache_root=paths.data / "cache"
        )
        facts_path = derived / "facts" / f"{taxon_key(genus)}.json"
        if es_missing:
            from paleo.narrative.write import adapt_es_page

            done += 1
            start = time.monotonic()
            try:
                res = adapt_es_page(
                    llm, facts_path, chunks, derived_root=derived, scientific_names=names
                )
                state = res.status.get("es", "skipped") if res else "skipped"
            except QuotaExhausted as exc:
                typer.echo(f"Quota exhausted ({exc}); the rest stay pending.")
                break
            except Exception as exc:
                typer.echo(f"{genus}: skipped ({type(exc).__name__}: {str(exc)[:200]})")
                state = "skipped"
            statuses[f"es:{state}"] = statuses.get(f"es:{state}", 0) + 1
            typer.echo(f"{genus}: es {state}, {time.monotonic() - start:.0f} s [{done}]")
            continue
        fresh_facts = _facts_unchanged(genus, chunks)
        failed = retry_failed and any(
            (paths.data / "derived" / "texts_review" / f"{taxon_key(genus)}.{lang}.json").exists()
            for lang in ("en", "es")
        )
        if (
            not force
            and not failed
            and fresh_facts
            and is_up_to_date(facts_path, paths.data / "derived")
        ):
            skipped += 1
            continue
        done += 1
        start = time.monotonic()
        try:
            if force or not fresh_facts:
                typer.echo(f"{genus}: {_extract_one(llm, genus, chunks)}")
            status = _write_one(llm, genus, chunks, names)
            for lang, state in status.items():
                statuses[f"{lang}:{state}"] = statuses.get(f"{lang}:{state}", 0) + 1
        except QuotaExhausted as exc:
            typer.echo(f"Quota exhausted ({exc}); the rest stay pending.")
            break
        except Exception as exc:  # a night batch: one bad genus never stops the others
            typer.echo(f"{genus}: skipped ({type(exc).__name__}: {str(exc)[:200]})")
            statuses["skipped"] = statuses.get("skipped", 0) + 1
        typer.echo(f"{genus}: {time.monotonic() - start:.0f} s [{done}]", err=False)
    typer.echo(f"Done: {done} processed, {skipped} up to date, {statuses}")
    typer.echo(f"{llm.label}: {llm.stats}")
    if done:
        _recheck_texts()


@eval_app.command("validate-gold")
def validate_gold() -> None:
    """Check that every gold page passes the same checks as generated pages."""
    from paleo.narrative import gold
    from paleo.narrative.sources import chunks_for

    paths = get_paths()
    names = _scientific_names()
    failed = 0
    for path in sorted((project_root() / gold.GOLD_DIR).glob("*.json")):
        doc = gold.load(path)
        chunks = chunks_for(
            doc["taxon"],
            interim_root=paths.interim,
            raw_root=paths.raw,
            cache_root=paths.data / "cache",
        )
        problems = gold.validate(doc, chunks, names)
        words = {
            lang: sum(len(t.split()) for t, _ in gold.sentences(doc, lang)) for lang in ("en", "es")
        }
        status = "OK" if not problems else f"{len(problems)} problems"
        typer.echo(f"{doc['taxon']}: {len(doc['facts'])} facts, {words} words — {status}")
        for problem in problems:
            typer.echo(f"   {problem}")
        failed += bool(problems)
    raise typer.Exit(1 if failed else 0)


@eval_app.command("run")
def eval_run(
    provider: Provider = "ollama",
    model: Model = None,
    label: Annotated[str | None, typer.Option(help="Name of the run [default: model].")] = None,
    only: Only = None,
) -> None:
    """Run the narrative pipeline on the gold set with one model and write a report."""
    import re

    from paleo.llm import LLM
    from paleo.narrative import evaluate
    from paleo.narrative.sources import chunks_for

    paths = get_paths()
    llm = LLM(provider, model or DEFAULT_MODELS[provider])
    label = label or re.sub(r"[^A-Za-z0-9.-]+", "-", llm.label).strip("-")
    names = _scientific_names()
    embed = evaluate.Embedder()
    results = []
    for doc in evaluate.load_gold(project_root()):
        if only and doc["taxon"] not in only:
            continue
        chunks = chunks_for(
            doc["taxon"],
            interim_root=paths.interim,
            raw_root=paths.raw,
            cache_root=paths.data / "cache",
        )
        r = evaluate.evaluate_taxon(
            llm,
            doc,
            chunks,
            run_dir=paths.data / "eval_runs" / label,
            cache_root=paths.data / "cache",
            scientific_names=names,
            embed=embed,
        )
        typer.echo(
            f"{r.taxon}: {r.status} en={r.en} es={r.es} "
            f"fact_recall={r.fact_recall} text_recall={r.text_recall}"
        )
        results.append(r)
        if r.status == "pending_quota":
            typer.echo("Quota exhausted: rerun tomorrow; finished calls are cached.")
    summary = evaluate.summarize(results, llm)
    report = evaluate.write_report(summary, project_root() / "eval" / "reports", label)
    typer.echo(f"Report: {report}")


@eval_app.command("news")
def eval_news(
    provider: Annotated[
        list[str] | None,
        typer.Option(
            help="Also classify the labelled articles "
            "with this provider (ollama uses the local GPU). Repeatable."
        ),
    ] = None,
    embeddings: Annotated[
        bool, typer.Option(help="Also measure grouping with embeddings (local Ollama, GPU).")
    ] = False,
) -> None:
    """Metrics of the news pipeline against eval/news/labels.csv and pairs.csv."""
    import duckdb

    from paleo.llm import LLM
    from paleo.news import classify, dedup
    from paleo.news import evaluate as ev

    paths, root = get_paths(), project_root()
    gold = ev.load_labels(root / "eval" / "news" / "labels.csv")
    pairs = ev.load_pairs(root / "eval" / "news" / "pairs.csv")
    articles = classify.stored_articles(paths.raw)
    keys = [k for k in gold if k in articles]
    texts = [classify.model_input(articles[k]) for k in keys]
    truth = [gold[k]["category"] for k in keys]

    def scored(pred: list[str | None]) -> dict:
        by = {lang: [i for i, k in enumerate(keys) if articles[k]["lang"] == lang]
              for lang in ("en", "es")}  # fmt: skip
        return {"all": ev.scores(truth, pred), **{
            lang: ev.scores([truth[i] for i in idx], [pred[i] for i in idx])
            for lang, idx in by.items()}}  # fmt: skip

    category = {}  # nothing to score until the headlines are labelled
    if keys:
        category["TF-IDF + logistic regression (CV)"] = scored(
            ev.baseline_predictions(texts, [classify.to_class(t) for t in truth])
        )
    llm_names: dict[str, dict[str, list[str]]] = {}
    production = classify.load_labels(classify.labels_path(paths.data / "derived"))
    runs = [("production", production)]
    for name in provider or []:
        llm = LLM(name, DEFAULT_MODELS[name])
        run_dir = paths.data / "eval_runs" / f"news-{name}"
        classify.classify_news(llm, raw_root=paths.raw, derived_root=run_dir, keys=set(keys))
        runs.append((llm.label, classify.load_labels(classify.labels_path(run_dir))))
        category[llm.label] = scored([runs[-1][1].get(k, {}).get("category") for k in keys])
        category[llm.label]["cost"] = f"{llm.stats.calls} calls, {llm.stats.seconds:.0f} s"
    generator = next(iter({r["generator"] for r in production.values()}), "production")
    if keys:
        category[f"{generator} (production)"] = scored([production.get(k, {}).get("category")
                                                    for k in keys])  # fmt: skip
    for label, rows in runs:
        llm_names[f"LLM names only ({label})"] = {k: rows.get(k, {}).get("taxa", []) for k in keys}

    con = duckdb.connect(str(paths.warehouse), read_only=True)
    linked: dict[str, list[str]] = {}
    for key, name in con.sql("select n.news_key, t.taxon_name from main.int_news_taxa n "
                             "join main.dim_taxon t using (taxon_key)").fetchall():  # fmt: skip
        linked.setdefault(key, []).append(name)
    gold_taxa = {k: gold[k]["taxa"] for k in keys}
    taxa = {"Pages linked (text + checked LLM names)": ev.taxa_scores(gold_taxa, linked)}
    taxa |= {name: ev.taxa_scores(gold_taxa, pred) for name, pred in llm_names.items()}

    grouping = {}
    pair_keys = sorted({k for a, b, _ in pairs for k in (a, b) if k in articles})
    methods = {"TF-IDF of characters": dedup.tfidf_similarity}
    if embeddings:
        methods["Qwen3-Embedding 0.6B (local)"] = dedup.embedding_similarity
    for name, fn in methods.items():
        if not pairs:
            break
        index = {k: i for i, k in enumerate(pair_keys)}
        matrix = fn([classify.model_input(articles[k]) for k in pair_keys])
        sims = [matrix[index[a], index[b]] for a, b, _ in pairs]
        grouping[name] = ev.grouping_scores(sims, [same for _, _, same in pairs])

    if pairs:
        judge = LLM("groq", DEFAULT_MODELS["groq"])
        answers = dedup.judge_pairs(
            judge,
            articles,
            [(a, b) for a, b, _ in pairs],
            paths.data / "eval_runs" / "news-pairs-groq" / "pairs.json",
        )
        grouping[f"{judge.label} as judge"] = ev.judged_scores(answers, pairs)

    # How independent the labels are from what the labeller was shown (the production
    # proposal): agreement on the category and how many proposed taxa were edited.
    shown = {k: production.get(k, {}) for k in keys}
    caveats = {
        "category_as_proposed": sum(shown[k].get("category") == gold[k]["category"]
                                    for k in keys),
        "taxa_edited": sum(sorted(gold[k]["taxa"]) != sorted(shown[k].get("taxa", []))
                           for k in keys),
        "with_taxa": sum(bool(gold[k]["taxa"]) for k in keys),
    }  # fmt: skip

    # Blind sample (labels made without the proposal): the LLM without anchoring, the
    # person against their first labels and, if typed, the taxa (independent then).
    blind_gold = ev.load_labels(root / "eval" / "news" / "blind_labels.csv")
    blind: dict = {}
    bkeys = [k for k in blind_gold if k in articles]
    if bkeys:
        sure = [k for k in bkeys if blind_gold[k].get("unsure") != "yes"]
        for name, ks in (("all", bkeys), ("not doubtful", sure)):
            truth_b = [blind_gold[k]["category"] for k in ks]
            blind[name] = ev.scores(truth_b, [production.get(k, {}).get("category") for k in ks])
        blind["self_agreement"] = sum(
            classify.to_class(blind_gold[k]["category"]) == classify.to_class(gold[k]["category"])
            for k in bkeys
            if k in gold
        ) / len(bkeys)
        blind["doubtful"] = len(bkeys) - len(sure)
        # only names the system can see (in the headline or summary): the person read
        # some in the article itself, which is not stored (licences)
        blind_taxa = {
            k: [t for t in blind_gold[k]["taxa"]
                if t.split()[0].lower() in classify.model_input(articles[k]).lower()]
            for k in bkeys
        }  # fmt: skip
        blind["taxa_typed"] = sum(len(blind_gold[k]["taxa"]) for k in bkeys)
        blind["taxa_visible"] = sum(len(v) for v in blind_taxa.values())
        if any(blind_taxa.values()):
            blind["taxa"] = {
                "Pages linked (text + checked LLM names)": ev.taxa_scores(blind_taxa, linked),
                "LLM names only": ev.taxa_scores(
                    blind_taxa, {k: production.get(k, {}).get("taxa", []) for k in bkeys}),
            }  # fmt: skip

    support = dict(sorted(Counter(map(classify.to_class, truth)).items()))
    summary = {
        "blind": blind,
        "caveats": caveats,
        "evaluated_at": dt.date.today().isoformat(), "labelled": len(keys),
        "by_lang": {lang: sum(articles[k]["lang"] == lang for k in keys) for lang in ("en", "es")},
        "pairs": len(pairs), "support": support,
        "category": category, "taxa": taxa, "grouping": grouping,
    }  # fmt: skip
    out = root / "eval" / "reports" / f"{dt.date.today().isoformat()}-news"
    out.with_suffix(".json").write_text(json.dumps(summary, indent=1, default=str) + "\n")
    out.with_suffix(".md").write_text(ev.report_markdown(summary), encoding="utf-8")
    typer.echo(f"Report: {out.with_suffix('.md')}")


@app.command()
def site(
    base: Annotated[
        str, typer.Option(envvar="PALEO_SITE_BASE", help="URL prefix, e.g. /paleo-atlas.")
    ] = "",
    out: Annotated[str | None, typer.Option(help="Output folder [default: site/_build].")] = None,
    check: Annotated[
        bool, typer.Option("--check", help="Only check the built site (links, hreflang…).")
    ] = False,
) -> None:
    """Render the static website (ES + EN) from the warehouse, or check it."""
    from pathlib import Path

    from paleo.site.build import build_site, write_report

    paths = get_paths()
    out_dir = Path(out) if out else project_root() / "site" / "_build"
    if check:
        from paleo.site.check import check_site

        result = check_site(out_dir, base=base)
        for problem in result.problems[:50]:
            typer.echo(f"  {problem}")
        typer.echo(f"Checked {result.pages} pages: {len(result.problems)} problems")
        raise typer.Exit(0 if result.passed else 1)
    report = build_site(paths.warehouse, out_dir, base=base)
    write_report(report, paths.data / "site_report.json")
    typer.echo(
        f"Site: {report['pages']} pages, {report['taxa']} taxa, "
        f"{report['verified_texts']} verified texts → {out_dir}"
    )
    if report["untranslated_terms"]:
        typer.echo(f"Untranslated terms: {', '.join(report['untranslated_terms'])}")


@app.command()
def build() -> None:
    """Run ``dbt build`` (models + tests) on the current raw and interim data."""
    dbt_dir = project_root() / "dbt"
    env = {**os.environ, "PALEO_DATA_DIR": str(get_paths().data)}
    cmd = ["dbt", "build", "--project-dir", str(dbt_dir), "--profiles-dir", str(dbt_dir)]
    raise typer.Exit(subprocess.run(cmd, env=env, check=False).returncode)


@report_app.command("start")
def report_start(
    trigger: Annotated[str, typer.Option(help="schedule, backup, manual or local.")] = "local",
    changed: Annotated[bool, typer.Option(help="Change detection found something new.")] = True,
) -> None:
    """Record that a run started and what change detection found (data/runs/)."""
    from paleo import report

    run = report.start_run(get_paths().data, trigger=trigger, changed=changed)
    typer.echo(f"Run started {run['started_at']} ({trigger}, changed={changed})")


@report_app.command("finish")
def report_finish(
    jobs: Annotated[
        str | None, typer.Option(help="GitHub API dump of this run's jobs (step durations).")
    ] = None,
) -> None:
    """Complete the current run record and print the report as Markdown."""
    from pathlib import Path

    from paleo import report

    paths = get_paths()
    run = report.finish_run(
        paths.data,
        warehouse=paths.warehouse,
        run_results=project_root() / "dbt" / "target" / "run_results.json",
        jobs=Path(jobs) if jobs else None,
    )
    typer.echo(report.markdown(run))


@report_app.command("ran-today")
def report_ran_today() -> None:
    """Exit 0 if a run already finished without failures today, 1 otherwise."""
    from paleo import report

    raise typer.Exit(0 if report.ran_today(get_paths().data) else 1)


@parse_app.command("wikipedia")
def parse_wikipedia(
    year: Year = None,
    force: Annotated[
        bool, typer.Option(help="Re-parse revisions that were already parsed.")
    ] = False,
) -> None:
    """Parse every stored revision into new_taxa.jsonl and research.jsonl.

    Revisions that already have interim output are skipped unless ``--force``
    (e.g. after improving the parser).
    """
    paths = get_paths()
    current = [page.title(_year(year)) for page in enabled_pages()]
    titles = (
        current
        if year is not None
        else list(dict.fromkeys([*wiki_ingest.stored_titles(paths.raw), *current]))
    )
    found = False
    for title in titles:
        revids = wiki_ingest.stored_revids(title, paths.raw)
        if not revids:
            typer.echo(f"{title}: nothing stored yet (run `paleo ingest wikipedia`)", err=True)
            continue
        found = True
        skipped = 0
        for revid in revids:
            done = wiki_parse.interim_dir(title, revid, paths.interim) / "parse_report.json"
            if done.exists() and not force:
                skipped += 1
                continue
            raw = wiki_ingest.load_raw(wiki_ingest.page_dir(title, paths.raw) / f"{revid}.json")
            parsed = wiki_parse.parse_page(
                raw["title"], raw["revid"], raw["wikitext"], raw.get("timestamp")
            )
            out = wiki_parse.write_interim(parsed, paths.interim)
            typer.echo(
                f"{raw['title']} @ {revid}: {len(parsed.new_taxa)} new taxa, "
                f"{len(parsed.research)} research items, "
                f"{parsed.warning_count()} warnings → {out}"
            )
        if skipped:
            typer.echo(f"{title}: {skipped} revision(s) already parsed (use --force to redo)")
    if year is None:
        _parse_past(paths, force)
    if not found:
        raise typer.Exit(1)


def _parse_past(paths: Paths, force: bool) -> None:
    """Parse the latest stored revision of each past yearly page (history only)."""
    done = parsed_now = 0
    for title in wiki_ingest.past_titles(enabled_pages(), _year(None)):
        if wiki_ingest.stored_revids(title, paths.raw, wiki_ingest.CURRENT):
            continue
        revids = wiki_ingest.stored_revids(title, paths.raw, wiki_ingest.PAST)
        if not revids:
            continue
        revid = revids[-1]
        out = wiki_parse.interim_dir(title, revid, paths.interim, wiki_ingest.PAST)
        if (out / "parse_report.json").exists() and not force:
            done += 1
            continue
        raw = wiki_ingest.load_raw(
            wiki_ingest.page_dir(title, paths.raw, wiki_ingest.PAST) / f"{revid}.json"
        )
        parsed = wiki_parse.parse_page(
            raw["title"], raw["revid"], raw["wikitext"], raw.get("timestamp")
        )
        wiki_parse.write_interim(parsed, paths.interim, wiki_ingest.PAST)
        parsed_now += 1
        typer.echo(
            f"{raw['title']} @ {revid}: {len(parsed.new_taxa)} new taxa, "
            f"{len(parsed.research)} research items, {parsed.warning_count()} warnings"
        )
    if done or parsed_now:
        typer.echo(f"Past yearly pages: {parsed_now} parsed, {done} already parsed")


@gbif_app.command("extract")
def gbif_extract(
    key: Annotated[
        str | None, typer.Option(help="Resume an already requested download instead.")
    ] = None,
) -> None:
    """Request the monthly GBIF download, wait for it (minutes to hours) and fetch it
    to the local cache; its record (key, DOI, filter) goes to the raw store."""
    from paleo.ingest import gbif

    with make_client() as client:
        try:
            rec, path = gbif.extract(client, raw_root=get_paths().raw, key=key)
        except gbif.GbifError as exc:
            typer.echo(f"GBIF: {exc}", err=True)
            raise typer.Exit(1) from exc
    typer.echo(
        f"GBIF download {rec['key']}: {rec['total_records']} records, DOI {rec['doi']} -> {path}"
    )


@gbif_app.command("reconcile")
def gbif_reconcile(
    key: Annotated[
        str | None, typer.Argument(help="GBIF download key [default: the latest download].")
    ] = None,
    engine: Annotated[str, typer.Option(help="duckdb or spark.")] = "duckdb",
) -> None:
    """Reconcile the download with the PBDB genera and write the aggregated extract
    (genus_specimens, institutions, countries, unmatched) to the raw store."""
    from paleo.gbif_job.run import latest_download, reconcile

    key = key or latest_download()
    if key is None:
        typer.echo("No GBIF download yet: run `paleo gbif extract` first.", err=True)
        raise typer.Exit(1)
    counts, seconds = reconcile(key, engine)
    typer.echo(f"GBIF {key} with {engine} in {seconds:.1f} s: {counts}")
