-- ...and after {{ var('pbdb_lag_weeks') }} weeks a missing taxon is worth
-- investigating (wrong name, synonym, or a taxon PBDB will not add). Decision A7.
-- Kept at warn severity so external PBDB lag surfaces in the report and status
-- page without blocking the daily build and GitHub Pages deploy.
-- `as_of` pins "today" for CI runs on fixtures; production runs use now().
{{ config(severity = 'warn') }}
{% set as_of = var('as_of', none) %}
select taxon_key, first_seen_on_wikipedia
from {{ ref('dim_taxon') }}
where page_type = 'new'
  and not pbdb_has_taxon
  and first_seen_on_wikipedia < {{ "timestamptz '" ~ as_of ~ "'" if as_of else 'now()' }} - to_weeks({{ var('pbdb_lag_weeks') }})
