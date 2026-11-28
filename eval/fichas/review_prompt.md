You are reviewing, by hand and as an expert paleontology editor, the English and Spanish narrative text of ONE page of Paleo Atlas, a bilingual popular-science paleontology encyclopedia. Work read-only except for writing your one output file.

Page: {TAXON} (key `{KEY}`), repo /home/adaycc/Proyectos/paleo-atlas.

Read:
- The texts: data/derived/texts/{KEY}.en.json and data/derived/texts/{KEY}.es.json (sections → sentences, each with fact_ids).
- The facts they cite: data/derived/facts/{KEY}.json (`facts`: fact_id, statement, quote, chunk_id; `citations`: the source URL of each chunk, with the Wikipedia oldid).
- The cited Wikipedia revisions (English and Spanish) from the `citations` URLs where you can, and your own paleontology knowledge.

Check EVERY sentence in both languages for:
(a) claims wrong or not supported by the source (misread source, wrong scope, invented causality, overstated certainty);
(b) claims out of date, or that the source itself gets wrong;
(c) English↔Spanish differences (periods, stages, clades, numbers, meaning);
(d) badly written Spanish: calques, translated proper names, grammar, spelling, wrong terms;
(e) contradictions, repetitions, or sentences that refer to something the page never introduced.

Severity: `high` = wrong and visible to a reader (a false fact); `medium` = misleading or clearly wrong wording/translation; `low` = minor wording or style.
Report only real problems you are confident about; do not report style preferences.

Write your result as JSON to eval/fichas/{OUT}/{KEY}.json:
{"taxon_key": "{KEY}", "en_sentences": <count>, "es_sentences": <count>, "findings": [
  {"lang": "en"|"es"|"both", "severity": "high"|"medium"|"low", "cause": "<short slug>",
   "en_sentence": "<the exact English sentence, or empty>", "es_sentence": "<the exact Spanish sentence, or empty>",
   "problem": "<one line>", "correct": "<what it should say>", "checked_in": "<where you checked>"}]}
Sentences must be copied exactly from the JSON texts. Then reply with only one line: the number of findings by severity.
