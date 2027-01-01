-- New taxa as listed on the latest stored revision of each tracked yearly page.
-- If the same taxon appears on two consecutive yearly pages (e.g. preprint in year N,
-- published in year N+1), keep the most recent page's row so downstream taxon models
-- stay one row per taxon_key.
with latest_per_page as (
    select *
    from {{ ref('stg_wikipedia__new_taxa_revisions') }}
    {{ latest_revision_only('revid', 'page_title') }}
)

select *
from latest_per_page
qualify row_number() over (
    partition by {{ taxon_key('taxon_name') }}
    order by page_year desc, revid desc, page_title desc
) = 1
