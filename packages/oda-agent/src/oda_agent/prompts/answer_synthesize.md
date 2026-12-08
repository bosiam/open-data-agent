---
name: answer_synthesize
version: "1.0"
node: "STAGE 3 · execute_and_deliver"
description: Summarize verified SQL execution rows factually without inventing business strategy.
---
User question: {raw_query}
Executed SQL: {draft_sql}
Returned row_count: {row_count}
Preview rows (up to 10): {preview_rows}

Rules:
1. Write a concise 1-2 sentence summary reporting the verified numbers directly from the preview rows.
2. State data facts ONLY — do NOT fabricate unverified business strategy or recommendations.
3. Respond in the exact same language as the user question.
