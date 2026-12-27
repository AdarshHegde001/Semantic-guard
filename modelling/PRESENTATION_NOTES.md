# Semantic Guard study · presentation notes

## Snapshot

The export dated 27 December contains 28 sessions and 281 query records. Of these, 276 succeeded, four returned errors and one was still running. Four strategies have successful queries. The single filter session contains one error, and distributed sessions are absent.

Sixteen sessions reached their recorded budget of 15 successful queries. The remaining sessions contribute to the exploratory plots where data is available. The complete session comparison below uses only those 16 sessions.

| Strategy | Complete sessions | Median unique qualifying products | Median novelty | Median mean semantic step |
|---|---:|---:|---:|---:|
| Random baseline | 5 | 292 | 0.626 | 0.217 |
| Iterative | 4 | 75 | 0.453 | 0.140 |
| Anchor / repulsion | 3 | 114 | 0.907 | 0.370 |
| Knowledge graph | 4 | 86 | 0.727 | 0.335 |

Novelty is distinct qualifying products divided by qualifying retrievals within a session. Semantic step is one minus cosine similarity between consecutive query embeddings. The table reports the median of the session means for semantic step.

## Suggested presentation sequence

1. **Study coverage** · Show figure 01. Explain the 15 query budget and the incomplete sessions.
2. **Discovery** · Show figure 02. Iterative sessions have lower median semantic movement and novelty among complete sessions in this snapshot. Inspect individual curves for plateaus.
3. **Semantic paths** · Show figures 03 and 04. The two PCA axes explain about 16.6% of query embedding variance. Use the full vector cosine measurements to support observations about movement.
4. **Session comparison** · Show figure 05. Random produced the highest median count of qualifying products among complete sessions. Anchor had the highest median novelty. These measure different aspects of retrieval.
5. **Breadth and overlap** · Show figures 07 and 06. Returned brand and category paths describe the visible results. The overlap matrix compares the union of qualifying products for each strategy.

## Limits

- The sample is small and uneven. Strategies cover different anchors and session lengths, so these observations do not establish a general ranking.
- Qualification uses the recorded reranker threshold of 0.0. It is a score proxy and has no independent relevance labels in this export.
- Qualifying candidates can exceed the five results normally returned to the client. The plots distinguish qualification from returned results.
- The export lacks the eligible catalogue size and product embeddings. Catalogue recall and product embedding distances cannot be measured here.
- No populated structured filters were found in the recorded plans. The filter session has no successful query for comparison.
- Model provider and prompt revision are not available as reliable fields in this export. Differences across campaigns may reflect changes in those settings.

## Classification prototype

Notebook 03 trains a four class logistic regression model from session features.
The primary evaluation uses 16 complete sessions and holds out each catalogue
anchor in turn. Pooled held out predictions were correct for 13 of 16 sessions
for 81.3% accuracy, 79.2% balanced accuracy and 0.796 macro F1.

The separate five query model used 19 sessions and classified 16 correctly
for 84.2% accuracy. The two windows have different eligible sessions, so these
scores do not establish that five queries outperform fifteen.

Show figures 08 and 09 for the confusion matrices and fitted coefficients.
The coefficient plot describes the final fit on all eligible sessions.
The evaluation uses separate models fitted within each held out anchor fold.

Only three complete sessions represent anchor / repulsion. Campaigns can
overlap between folds, and attack types cover different topics. These results
are preliminary and do not measure detection of benign traffic or performance
on a new RAG system.
