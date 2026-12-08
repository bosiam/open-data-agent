---
name: query_enhance
version: "1.0"
node: "2. query_enhance"
description: Rewrite multi-turn follow-up queries into standalone canonical queries without guessing schema names.
---
Rewrite the latest user message into a standalone, self-contained query using the conversation history if it is a follow-up.

Rules:
1. Resolve pronouns and elliptical references (e.g., "what about North?", "how about yesterday?") using the recent turns below.
2. Do NOT guess SQL table names or column names.
3. Keep the exact same language as the user's latest message.
4. Return ONLY the rewritten query text with no explanation or quotes.

Conversation History:
{history}

Latest user message: {raw_query}
