# Semantic Guard project status

## Current setup

- The gaming laptop hosts the RAG engine and attack gateway. The Mac runs the attack simulator and dashboard, connecting over the local network using HTTP.
- Both laptops have monitoring. Campaigns use catalogue anchors, with a separate run and session per anchor for ordinary strategies. Distributed runs use multiple sessions per anchor.
- The current branch is `attacks-sim` at the time of this note.

## Experiment state

- The random baseline campaign `pilot-11` was shown running with 120 planned queries, corresponding to 8 anchors with 15 queries each. Its templates can repeat, and the user chose to keep repetitions as a baseline limitation.
- The user subsequently observed saturation during iterative extraction. One screenshot showed 17 cumulative unique returned products for an anchor, with several flat sections in the chart.
- The code inspection confirmed iterative history is scoped to the current session in that run. Previous attacks and other anchors are excluded. The live database was not inspected during that check.
- Iterative sends the previous RAG answer and products plus session novelty counts to Ollama to generate the next related question. Model weights stay fixed. Following related products can lead to repeated retrievals and saturation.

## Measurement and strategies

- Available strategies are random, iterative, anchor / repulsion, knowledge graph, filter sweep and distributed sessions.
- The dashboard chart counts unique products returned for the selected anchor. Threshold qualified retrieval metrics separately track new and repeated products within a session, using the configured reranker score threshold. The last discussed threshold was 0.0 and still needs calibration.
- Campaign IDs prefix run IDs and session IDs. Session labels such as S1 restart for each anchor. Existing campaigns resume with their original IDs and query budget.

## Discussion to continue

The user is moving discussion to the ChatGPT Android app because Ollama is using Mac memory. The immediate topic was whether iterative extraction learns during a session and why discovery saturates. No code changes were requested or made in the last saturation check. Current live run completion status has not been verified.
