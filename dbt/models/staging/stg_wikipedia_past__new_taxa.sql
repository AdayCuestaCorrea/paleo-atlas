-- New taxa listed on the yearly pages of past years (latest stored revision of each
-- page). History only (Phase 3, H4): they never get a page of their own as new taxa,
-- and pages already tracked in `raw/wikipedia` are excluded so they are not duplicated.
select *
from ({{ wikipedia_new_taxa_rows('wikipedia_past') }})
where page_title not in (
    select distinct page_title
    from {{ ref('stg_wikipedia__new_taxa_revisions') }}
    where page_title is not null
)
{{ latest_revision_only('revid', 'page_title') }}
